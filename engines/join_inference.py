import networkx as nx
import sqlglot
from sqlglot import exp
import re

from utils.cte_util import get_cte_names


# ---------------------------------------
# 🔹 SAFE name extractor
# ---------------------------------------
def get_name(obj):
    if obj is None:
        return None

    if isinstance(obj, str):
        return obj

    if hasattr(obj, "name") and obj.name:
        return obj.name

    if hasattr(obj, "this"):
        return get_name(obj.this)

    return None


# ---------------------------------------
# 🔹 Process subqueries recursively
# ---------------------------------------
def process_subqueries(ast, graph, alias_map):
    for sub in ast.find_all(exp.Subquery):
        sub_ast = sub.this
        if isinstance(sub_ast, exp.Select):
            print("🔍 Processing subquery...")
            infer_joins(sub_ast, graph, alias_map)


# ---------------------------------------
# 🔹 Rewrite join condition using aliases
# ---------------------------------------
def rewrite_join_condition(condition_sql, alias_map):
    for alias, real in alias_map.items():
        condition_sql = re.sub(rf"\b{real}\.", f"{alias}.", condition_sql)
    return condition_sql


# ---------------------------------------
# 🔹 Extract tables from columns (CTE SAFE)
# ---------------------------------------
def extract_tables_from_columns(ast, alias_map, valid_tables, cte_names):
    tables = set()

    for col in ast.find_all(exp.Column):
        table = get_name(col.table)

        if not table:
            continue

        real_table = alias_map.get(table, table)

        # 🔥 Skip CTE completely
        if real_table in cte_names:
            continue

        if real_table in valid_tables:
            tables.add(real_table)

    return list(tables)


# ---------------------------------------
# 🔹 Generate alias safely
# ---------------------------------------
def generate_alias(table, alias_map):
    base = "".join([w[0] for w in table.split("_")])

    alias = base
    i = 1
    while alias in alias_map:
        alias = f"{base}{i}"
        i += 1

    return alias


# ---------------------------------------
# 🔹 Get alias for table
# ---------------------------------------
def get_alias_for_table(table, alias_map):
    for a, t in alias_map.items():
        if t == table:
            return a
    return None


# ---------------------------------------
# 🔹 Detect existing joins
# ---------------------------------------
def get_existing_joins(ast):
    existing = set()

    for join in ast.args.get("joins", []):
        table = join.this
        if isinstance(table, exp.Table):
            name = table.name
            alias = table.alias_or_name
            existing.add((name, alias))

    return existing


# ---------------------------------------
# 🔥 MAIN JOIN INFERENCE (FINAL FIXED)
# ---------------------------------------
def infer_joins(ast, graph, alias_map):
    print("🔥 infer_joins CALLED")
    print("🧠 Alias Map:", alias_map)

    # ---------------------------------------
    # STEP 0: Handle subqueries
    # ---------------------------------------
    process_subqueries(ast, graph, alias_map)

    valid_tables = set(graph.nodes)

    # ---------------------------------------
    # STEP 1: Detect CTE
    # ---------------------------------------
    cte_names = get_cte_names(ast)
    print("📌 CTE Tables:", cte_names)

    # ---------------------------------------
    # STEP 2: FROM clause
    # ---------------------------------------
    from_expr = ast.args.get("from") or ast.args.get("from_")

    if not from_expr:
        print("❌ No FROM clause")
        return ast

    base_table_expr = from_expr.this
    base_alias = get_name(base_table_expr.alias) or get_name(base_table_expr)
    base = alias_map.get(base_alias, base_alias)

    print("📌 Base table:", base)

    # 🔥 CRITICAL FIX: SKIP if base is CTE
    if base in cte_names:
        print("🚫 Base is CTE → skipping join inference")
        return ast

    # ---------------------------------------
    # STEP 3: Extract tables
    # ---------------------------------------
    tables = extract_tables_from_columns(ast, alias_map, valid_tables, cte_names)
    print("🧠 Extracted Tables:", tables)

    if len(tables) <= 1:
        return ast

    # ---------------------------------------
    # STEP 4: Existing joins
    # ---------------------------------------
    existing_joins = get_existing_joins(ast)
    print("📌 Existing joins:", existing_joins)

    added_edges = set()
    joins = list(ast.args.get("joins", []))

    # ---------------------------------------
    # STEP 5: JOIN INFERENCE
    # ---------------------------------------
    for target in tables:

        if target == base:
            continue

        # 🔥 Skip if target is CTE
        if target in cte_names:
            continue

        try:
            path = nx.shortest_path(graph, base, target)
            print(f"🛣️ Path: {path}")

            for i in range(len(path) - 1):
                left = path[i]
                right = path[i + 1]

                # skip CTE edges
                if left in cte_names or right in cte_names:
                    continue

                edge_key = tuple(sorted([left, right]))
                if edge_key in added_edges:
                    continue

                # ---------------------------------------
                # Alias handling
                # ---------------------------------------
                left_alias = get_alias_for_table(left, alias_map)
                if not left_alias:
                    left_alias = generate_alias(left, alias_map)
                    alias_map[left_alias] = left

                right_alias = get_alias_for_table(right, alias_map)
                if not right_alias:
                    right_alias = generate_alias(right, alias_map)
                    alias_map[right_alias] = right

                # skip duplicates
                if (right, right_alias) in existing_joins:
                    print(f"⚠️ Skipping duplicate join: {right}")
                    continue

                # ---------------------------------------
                # Join condition
                # ---------------------------------------
                edge = graph.get_edge_data(left, right) or graph.get_edge_data(right, left)

                if not edge or "condition" not in edge:
                    print(f"❌ Missing condition {left}->{right}")
                    continue

                condition_sql = rewrite_join_condition(edge["condition"], alias_map)

                print(f"🔗 JOIN {left} → {right}")
                print(f"   ON {condition_sql}")

                join_expr = exp.Join(
                    this=exp.to_table(right).as_(right_alias),
                    on=sqlglot.parse_one(condition_sql),
                    kind="INNER"
                )

                joins.append(join_expr)
                added_edges.add(edge_key)

        except Exception as e:
            print(f"❌ Path error ({base}->{target}):", e)

    # ---------------------------------------
    # FINAL APPLY
    # ---------------------------------------
    ast.set("joins", joins)

    print("🔥 FINAL SQL:", ast.sql())
    print("✅ Joins applied")

    return ast