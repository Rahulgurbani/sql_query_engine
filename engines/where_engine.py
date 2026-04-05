import sqlglot
from sqlglot import exp
import re

from utils.ast_util import extract_table_alias_map
from utils.cte_util import get_cte_names
from schema.schema_loader import build_column_table_map


def get_base_info(select_node):
    from_expr = select_node.args.get("from") or select_node.args.get("from_")
    if not from_expr:
        return None, None

    base = from_expr.this
    return base.alias_or_name, getattr(base, "name", None)


# =========================================================
# 🔥 NEW: BUILD CTE COLUMN MAP
# =========================================================
def build_cte_column_map(root_ast):
    cte_map = {}

    if not root_ast.args.get("with"):
        return cte_map

    for cte in root_ast.args["with"].expressions:
        cte_name = cte.alias
        select = cte.this

        cols = set()
        for expr in select.expressions:
            if isinstance(expr, exp.Column):
                cols.add(expr.name)

        cte_map[cte_name] = cols

    print("📦 CTE Column Map:", cte_map)
    return cte_map


# =========================================================
# 🔥 SELECT RESOLUTION (UNCHANGED)
# =========================================================
def resolve_columns_in_select(select_node, column_map, parent_select=None, root_ast=None, external_alias_map=None):
    if isinstance(select_node, exp.Subquery):
        return select_node

    print(f"\n🔁 Resolving Scope: {select_node.sql()[:100]}...")

    if external_alias_map:
        local_alias_map = external_alias_map
    else:
        local_alias_map = extract_table_alias_map(select_node)

    cte_names = get_cte_names(root_ast) if root_ast else set()

    if isinstance(select_node, exp.Select):
        base_alias, base_table = get_base_info(select_node)
    else:
        base_alias, base_table = get_base_info(parent_select) if parent_select else (None, None)

    print("🧠 Alias Map:", local_alias_map)
    print("📌 CTE Names:", cte_names)
    print("🏠 Base Alias:", base_alias, "| Base Table:", base_table)

    for col in select_node.find_all(exp.Column):

        if col.find_ancestor(exp.Select) != select_node:
            continue

        column = col.name
        table = col.table

        print("\n🔍 Column:", column, "| table:", table)

        if table:
            if table not in local_alias_map:
                for alias, real in local_alias_map.items():
                    if real == table:
                        print(f"🔁 Normalize → {alias}.{column}")
                        col.set("table", exp.to_identifier(alias))
                        break
            continue

        if column not in column_map:
            continue

        candidates = column_map[column]
        print("📌 Candidates:", candidates)

        if len(candidates) == 1:
            real = list(candidates)[0]

            alias = next(
                (a for a, r in local_alias_map.items() if r == real and a != r),
                None
            )

            if alias:
                print(f"🔥 Unique → {alias}.{column}")
                col.set("table", exp.to_identifier(alias))
            else:
                print(f"🔥 Assign real table → {real}.{column}")
                col.set("table", exp.to_identifier(real))

            continue

        print("⚠️ Ambiguous column:", column)

        resolved = False

        if base_alias:
            base_table_name = local_alias_map.get(base_alias)

            if base_table_name in candidates:
                print(f"🔥 Base resolve → {base_alias}.{column}")
                col.set("table", exp.to_identifier(base_alias))
                resolved = True

        if not resolved:
            for alias, table_name in local_alias_map.items():
                if table_name in candidates:
                    print(f"🔥 Fallback → {alias}.{column}")
                    col.set("table", exp.to_identifier(alias))
                    resolved = True
                    break

        if not resolved:
            raise Exception(f"Ambiguous SELECT column: {column}")

    return select_node


# =========================================================
# 🔥 WHERE ENGINE (UPDATED)
# =========================================================
def apply_where(ast, where_clause, schema):

    print("\n================ APPLY WHERE =================")

    try:
        if ast.args.get("where"):
            where_expr = ast.args.get("where")
        else:
            if not where_clause:
                return ast

            print("🟣 Parsing WHERE:", where_clause)

            where_clause = where_clause.strip()

            if where_clause.lower().startswith("where"):
                where_clause = where_clause[5:].strip()

            parsed = sqlglot.parse_one(f"SELECT * FROM t WHERE {where_clause}")
            where_expr = parsed.args.get("where")

        column_map = build_column_table_map(schema)

        # Resolve SELECT
        resolve_columns_in_select(ast, column_map, root_ast=ast)

        # Resolve subqueries
        for subquery in where_expr.find_all(exp.Select):
            resolve_columns_in_select(subquery, column_map, root_ast=ast)

        # 🔥 NEW: CTE COLUMN MAP
        cte_column_map = build_cte_column_map(ast)

        alias_map = extract_table_alias_map(ast)
        base_alias, _ = get_base_info(ast)

        resolve_columns_in_where(
            where_expr,
            column_map,
            alias_map,
            base_alias,
            cte_column_map
        )

        ast.set("where", where_expr)

        print("✅ FINAL WHERE:", where_expr.sql())

    except Exception as e:
        print("❌ WHERE ERROR:", e)
        raise e

    print("=============================================\n")

    return ast


# =========================================================
# 🔥 FINAL WHERE RESOLVER (FIXED)
# =========================================================
def resolve_columns_in_where(where_expr, column_map, alias_map, base_alias, cte_column_map):
    print("\n🔧 Resolving WHERE separately...")

    joined_tables = set(alias_map.values())

    for col in where_expr.find_all(exp.Column):

        column = col.name
        table = col.table

        print(f"🔍 WHERE Column: {column} | table: {table}")

        if table:
            if table not in alias_map:
                for alias, real in alias_map.items():
                    if real == table:
                        print(f"🔁 Normalize WHERE → {alias}.{column}")
                        col.set("table", exp.to_identifier(alias))
                        break
            continue

        if column not in column_map:
            continue

        candidates = column_map[column]
        valid_candidates = candidates.intersection(joined_tables)

        print(f"📌 WHERE Candidates: {candidates}")
        print(f"🎯 Valid (joined): {valid_candidates}")

        # ==================================================
        # 🔥 STEP 1: CTE PRIORITY
        # ==================================================
        if base_alias:
            base_table = alias_map.get(base_alias)

            if base_table in cte_column_map:
                if column in cte_column_map[base_table]:
                    print(f"🔥 WHERE CTE resolve → {base_alias}.{column}")
                    col.set("table", exp.to_identifier(base_alias))
                    continue

        # ==================================================
        # 🔥 STEP 2: BASE TABLE PRIORITY
        # ==================================================
        if base_alias:
            base_table = alias_map.get(base_alias)

            if base_table in valid_candidates:
                print(f"🔥 WHERE base resolve → {base_alias}.{column}")
                col.set("table", exp.to_identifier(base_alias))
                continue

        # ==================================================
        # 🔥 STEP 3: JOIN RESOLUTION
        # ==================================================
        if len(valid_candidates) == 1:
            real = list(valid_candidates)[0]
            alias = next((a for a, r in alias_map.items() if r == real), real)

            print(f"🔥 WHERE JOIN resolve → {alias}.{column}")
            col.set("table", exp.to_identifier(alias))
            continue

        # ==================================================
        # ❌ AMBIGUOUS
        # ==================================================
        if len(valid_candidates) > 1:
            raise Exception(f"Ambiguous WHERE column: {column}")

        # ==================================================
        # ⚠️ LAST SAFE CASE
        # ==================================================
        if len(candidates) == 1:
            real = list(candidates)[0]
            alias = next((a for a, r in alias_map.items() if r == real), real)

            print(f"🔥 WHERE fallback resolve → {alias}.{column}")
            col.set("table", exp.to_identifier(alias))
            continue

        raise Exception(f"Cannot resolve WHERE column: {column}")