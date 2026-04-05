from sqlglot import exp
from utils.ast_util import extract_table_alias_map
from schema.schema_loader import build_column_table_map
from utils.cte_util import get_cte_names

# ---------------------------------------
# 🔹 Helper: safe name extractor
# ---------------------------------------
def get_name(obj):
    if obj is None:
        return None

    if isinstance(obj, str):
        return obj

    if hasattr(obj, "name"):
        return obj.name

    if hasattr(obj, "this"):
        return get_name(obj.this)

    return str(obj)

# ---------------------------------------
# 🔹 Extract CTE names
# ---------------------------------------



# ---------------------------------------
# 🔹 Detect if query FROM is CTE
# ---------------------------------------
def is_from_cte(ast, cte_names):
    from_expr = ast.args.get("from") or ast.args.get("from_")

    if not from_expr:
        return False

    table_expr = getattr(from_expr, "this", None)
    if not table_expr:
        return False

    table_name = get_name(table_expr.this)
    return table_name in cte_names


# ---------------------------------------
# 🔹 Handle subqueries recursively
# ---------------------------------------
def process_subqueries(ast, graph, schema):
    for sub in ast.find_all(exp.Subquery):
        sub_ast = sub.this
        print("🔍 Processing subquery for alias inference...")
        infer_missing_aliases(sub_ast, graph, schema)


# ---------------------------------------
# 🔥 MAIN FUNCTION
# ---------------------------------------
def infer_missing_aliases(ast, graph, schema):
    print("🤖 Running SCHEMA-AWARE ALIAS INFERENCE...")

    # -------------------------------
    # 🔥 STEP 0: process subqueries first
    # -------------------------------
    process_subqueries(ast, graph, schema)

    # -------------------------------
    # 1. Existing alias map
    # -------------------------------
    alias_map = extract_table_alias_map(ast)
    reverse_alias = {v: k for k, v in alias_map.items()}

    print("🧠 Initial Alias Map:", alias_map)

    # -------------------------------
    # 2. CTE detection
    # -------------------------------
    cte_names = get_cte_names(ast)
    print("📌 CTE Tables:", cte_names)

    from_is_cte = is_from_cte(ast, cte_names)

    # -------------------------------
    # 3. Column → table map
    # -------------------------------
    column_map = build_column_table_map(schema)

    inferred_aliases = {}

    # -------------------------------
    # 4. Scan ALL columns
    # -------------------------------
    for col in ast.find_all(exp.Column):

        table = get_name(col.table)
        column = col.name

        # ---------------------------------------
        # 🔥 FIX 1: Skip CTE references
        # ---------------------------------------
        if table in cte_names:
            continue

        # ---------------------------------------
        # 🔥 FIX 2: Skip subquery-only columns
        # ---------------------------------------
        parent = col.parent
        while parent:
            if isinstance(parent, exp.Subquery):
                break
            parent = parent.parent

        # ---------------------------------------
        # already resolved
        # ---------------------------------------
        if table and table in alias_map:
            continue

        candidate_tables = column_map.get(column, set())

        # ---------------------------------------
        # ✅ CASE 1: Single table match
        # ---------------------------------------
        if len(candidate_tables) == 1:
            real_table = list(candidate_tables)[0]

            # 🔹 Missing alias
            if table and table not in alias_map:
                print(f"✨ Mapping alias: {table} → {real_table}")
                inferred_aliases[table] = real_table
                alias_map[table] = real_table

            # 🔹 No table specified
            elif not table:

                # ---------------------------------------
                # 🔥 FIX 3: DO NOT assign if FROM is CTE
                # ---------------------------------------
                if from_is_cte:
                    continue

                # ---------------------------------------
                # 🔥 FIX 4: only assign if safe
                # ---------------------------------------
                alias = reverse_alias.get(real_table, real_table)

                print(f"✨ Assigning table: {column} → {alias}")
                col.set("table", exp.to_identifier(alias))

        # ---------------------------------------
        # ⚠️ CASE 2: Ambiguous
        # ---------------------------------------
        elif len(candidate_tables) > 1:
            print(f"⚠️ Ambiguous column '{column}' → {candidate_tables}")

        # ---------------------------------------
        # ❌ CASE 3: Not found
        # ---------------------------------------
        else:
            print(f"❌ Column '{column}' not found in schema")

    # -------------------------------
    # 5. Register inferred aliases
    # -------------------------------
    for alias, real_table in inferred_aliases.items():
        print(f"🧠 Registering inferred alias: {alias} → {real_table}")
        alias_map[alias] = real_table

    # -------------------------------
    # 6. FINAL alias map
    # -------------------------------
    print("🧠 Final Alias Map:", alias_map)

    return ast, alias_map