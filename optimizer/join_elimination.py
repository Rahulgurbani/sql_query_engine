from sqlglot import exp
from utils.ast_util import extract_table_alias_map
from utils.cte_util import get_cte_names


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


def resolve_real_table(alias, alias_map):
    real = alias_map.get(alias, alias)
    visited = set()
    while real in alias_map and real not in visited:
        visited.add(real)
        next_real = alias_map.get(real)
        if not next_real or next_real == real:
            break
        real = next_real
    return real


# --------------------------------------------------
# 🔥 FIXED: STRONG USED TABLE EXTRACTION
# --------------------------------------------------
def extract_used_tables(ast):
    used = set()

    # 🔥 SCAN ENTIRE AST (GLOBAL FIX)
    for col in ast.find_all(exp.Column):
        table = get_name(col.table)
        if table:
            used.add(table)

    print("📌 GLOBAL USED TABLES:", used)
    return used

def get_constraints(schema):
    pks = {}
    for table, columns in schema.get("tables", {}).items():
        pk_cols = set()
        for col in columns:
            if col.get("primary_key") or col.get("primaryKey") or col.get("is_primary"):
                pk_cols.add(col["name"])
        if not pk_cols:
            for col in columns:
                if col["name"].endswith("_id") or col["name"] == "id":
                    pk_cols.add(col["name"])
        if pk_cols:
            pks[table] = pk_cols

    fks = []
    for table, fk_list in schema.get("foreign_keys", {}).items():
        for fk in fk_list:
            fks.append({
                "from_table": table,
                "from_cols": fk["constrained_columns"],
                "to_table": fk["referred_table"],
                "to_cols": fk["referred_columns"],
            })

    return pks, fks


def split_on_clause_cols(on_expr, alias):
    this_side = []
    other_side = []
    for col in on_expr.find_all(exp.Column):
        if get_name(col.table) == alias:
            this_side.append(col.name)
        else:
            other_side.append(col.name)
    return this_side, other_side


def are_columns_unique(real_table, join_cols, pks, fks):
    join_set = set(join_cols)
    if not join_set:
        return False

    pk_cols = pks.get(real_table, set())

    if join_set.issubset(pk_cols):
        for fk in fks:
            if fk["to_table"] == real_table:
                if join_set.issubset(set(fk["to_cols"])):
                    print(f"      [unique] {real_table}.{join_set}")
                    return True

    return False


# --------------------------------------------------
# 🔥 FIXED JOIN ELIMINATION
# --------------------------------------------------
def _elimination_pass(ast, schema, alias_map, cte_names, pks, fks):

    used_tables = extract_used_tables(ast)

    filtered_joins = []
    removed = 0

    for j in ast.args.get("joins", []):
        table_node = j.this
        alias = get_name(table_node.alias) or get_name(table_node.this)
        real_table = resolve_real_table(alias, alias_map)
        join_type = (j.side or "INNER").upper()
        on_expr = j.args.get("on")

        print(f"\n🔍 Checking join: {alias} ({real_table}) [{join_type}]")

        # 🚫 CTE
        if real_table in cte_names:
            filtered_joins.append(j)
            continue

        # 🔥 CRITICAL FIX: ONLY CHECK ALIAS
        if alias in used_tables:
            print("   ✅ Used → KEEP")
            filtered_joins.append(j)
            continue

        # 🚫 Unsafe join types
        if join_type not in ("INNER", "LEFT"):
            filtered_joins.append(j)
            continue

        can_remove = False

        # LEFT JOIN
        if join_type == "LEFT":
            print("   🟢 LEFT unused → remove")
            can_remove = True

        # INNER JOIN
        if join_type == "INNER" and on_expr and not can_remove:
            this_cols, _ = split_on_clause_cols(on_expr, alias)

            if are_columns_unique(real_table, this_cols, pks, fks):
                print("   🔗 FK unique → remove")
                can_remove = True

        if can_remove:
            print(f"   🔥 Eliminated: {alias}")
            removed += 1
        else:
            filtered_joins.append(j)

    ast.set("joins", filtered_joins)
    return ast, removed


def eliminate_unused_joins(ast, schema):
    print("\n=== Join Elimination (FINAL FIXED) ===")

    alias_map = extract_table_alias_map(ast)
    cte_names = get_cte_names(ast)
    pks, fks = get_constraints(schema)

    pass_num = 0
    while True:
        pass_num += 1
        print(f"\n--- Pass {pass_num} ---")
        ast, removed = _elimination_pass(ast, schema, alias_map, cte_names, pks, fks)
        print(f"   Removed {removed}")

        if removed == 0:
            break

    print("\n=== DONE ===\n")
    return ast