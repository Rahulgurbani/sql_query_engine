import sqlglot
from sqlglot import exp
from schema.schema_loader import build_column_table_map
from engines.where_engine import resolve_columns_in_select
from utils.ast_util import extract_table_alias_map
from parser.sql_parser import parse_sql
from schema.schema_loader import load_schema
from schema.stats_loader import load_table_stats
from graph.join_graph import build_join_graph
from engines.join_inference import infer_joins, extract_tables_from_columns
from optimizer.join_elimination import eliminate_unused_joins
from optimizer.cost_optimizer import optimize_join_order
from optimizer.predicate_pushdown import predicate_pushdown, rewrite_outer_select
from executor.supabase_executor import execute_query
from engines.where_engine import apply_where
from utils.alias_resolver import extract_alias_map
from auto_alias_inference import infer_missing_aliases
from utils.cte_util import get_cte_names
from optimizer.predicate_pushdown import debug_subquery_alias_leak


# ──────────────────────────────────────────────
# 🔍 VALIDATION HELPERS
# ──────────────────────────────────────────────

def cleanup_subquery_columns(expr):
    for sub in expr.find_all(exp.Select):
        local_alias_map = extract_table_alias_map(sub)

        if len(local_alias_map) == 1:
            base_table = list(local_alias_map.values())[0]

            for col in sub.find_all(exp.Column):
                if col.table == base_table:
                    print(f"🧹 Cleaning → {col.sql()}")
                    col.set("table", None)

    return expr


def normalize_aliases(ast):
    print("🔁 Running SAFE alias normalization...")

    alias_map = extract_table_alias_map(ast)

    for col in ast.find_all(exp.Column):
        parent_select = col.find_ancestor(exp.Select)
        if parent_select != ast:
            continue

        table = col.table
        if not table:
            continue

        name = table if isinstance(table, str) else table.name

        # 🚫 DO NOT rewrite if already an alias
        if name in alias_map:
            continue

        for alias, real in alias_map.items():
            if real == name:
                print(f"🔁 Safe normalize → {alias}.{col.name}")
                col.set("table", exp.to_identifier(alias))
                break

    return ast


def debug_alias_scope(expr):
    print("\n🚨 DEBUG: TRUE Scope Detection")

    for col in expr.find_all(exp.Column):
        curr = col.parent
        inside_subquery = False
        scope_chain = []

        while curr:
            scope_chain.append(type(curr).__name__)

            if isinstance(curr, (exp.Subquery, exp.Select)) and curr.parent is not None:
                inside_subquery = True
                break

            curr = curr.parent

        print(
            f"Column: {col.sql()} | Table: {col.table} | "
            f"Inside Subquery: {inside_subquery} | "
            f"Scope Chain: {' → '.join(scope_chain[:5])}"
        )

    print("--------------------------------------------------\n")


def detect_unknown_aliases(ast, alias_map, cte_names):
    print("Checking for unknown aliases...")

    unknown = set()

    for col in ast.find_all(exp.Column):
        table = col.table

        if not table:
            continue

        name = table if isinstance(table, str) else table.name

        if name in cte_names:
            continue

        if name not in alias_map:
            unknown.add(name)

    if unknown:
        raise Exception(f"Unknown table/alias used: {unknown}")


def validate_manual_joins(ast, graph, alias_map, cte_names):
    print("Validating manual joins")

    required_tables = extract_tables_from_columns(ast, alias_map, set(graph.nodes), cte_names)
    existing_tables = set(alias_map.values())

    required_tables = [t for t in required_tables if t not in cte_names]

    print("Required tables:", required_tables)
    print("Existing tables:", existing_tables)

    missing = set(required_tables) - existing_tables

    if missing:
        raise Exception(f"Manual join incomplete. Missing tables: {missing}")


# ──────────────────────────────────────────────
# 🔧 APPLY MANUAL JOINS
# ──────────────────────────────────────────────

def apply_manual_joins(ast, joins_json, alias_map=None):
    print("Applying manual joins...")

    alias_map = alias_map or {}

    def uses_aliases(ast):
        for col in ast.find_all(exp.Column):
            if col.table:
                name = col.table if isinstance(col.table, str) else col.table.name
                if name in alias_map:
                    return True
        return False

    use_alias = uses_aliases(ast)

    def ensure_alias(table):
        if table in alias_map.values():
            return [k for k, v in alias_map.items() if v == table][0]

        alias = "".join([w[0] for w in table.split("_")])
        alias_map[alias] = table
        return alias

    for j in joins_json:
        left = j["left"]
        right = j["right"]
        condition = j["condition"]

        print(f"Manual join: {left} → {right}")

        if not use_alias:
            table_expr = exp.to_table(right)
        else:
            right_alias = ensure_alias(right)
            table_expr = exp.to_table(right).as_(right_alias)

            for a, t in alias_map.items():
                condition = condition.replace(f"{t}.", f"{a}.")

        join_expr = exp.Join(
            this=table_expr,
            on=sqlglot.parse_one(condition),
            kind=j.get("type", "INNER")
        )

        ast.append("joins", join_expr)

    print("Alias Map after manual:", alias_map)
    print("Manual joins applied")

    return ast, alias_map


# ──────────────────────────────────────────────
# 🔍 JOIN NECESSITY HELPERS
# ──────────────────────────────────────────────

def collect_referenced_tables(ast, schema, where_clause=None):
    
    column_map = build_column_table_map(schema)
    referenced = set()

    # ── Scan columns already in the AST (SELECT + inline WHERE) ──
    for col in ast.find_all(exp.Column):
        table_qualifier = col.table
        col_name = col.name

        if table_qualifier:
            name = table_qualifier if isinstance(table_qualifier, str) else table_qualifier.name
            referenced.add(name)
        elif col_name in column_map:
            for tbl in column_map[col_name]:
                referenced.add(tbl)

    # ── Also parse the raw WHERE string if passed separately ──
    if where_clause:
        try:
            where_ast = sqlglot.parse_one(where_clause)
            for col in where_ast.find_all(exp.Column):
                table_qualifier = col.table
                col_name = col.name

                if table_qualifier:
                    name = table_qualifier if isinstance(table_qualifier, str) else table_qualifier.name
                    referenced.add(name)
                elif col_name in column_map:
                    for tbl in column_map[col_name]:
                        referenced.add(tbl)
        except Exception as e:
            print(f"⚠️  Could not parse where_clause for table inference: {e}")

    return referenced


def filter_needed_joins(joins_json, referenced_tables, alias_map):
   
    real_to_alias = {v: k for k, v in alias_map.items()}

    # ── Step 1: find which joins directly serve a referenced table ──
    directly_needed = set()
    for j in joins_json:
        right_table = j["right"]
        right_alias = real_to_alias.get(right_table, right_table)

        if right_table in referenced_tables or right_alias in referenced_tables:
            directly_needed.add(right_table)

    # ── Step 2: walk the chain — a join is also needed if its right  ──
    # ── table is used as the LEFT side of another needed join        ──
    def is_needed(join, needed_rights):
        right = join["right"]
        left  = join["left"]

        # Directly referenced
        right_alias = real_to_alias.get(right, right)
        if right in referenced_tables or right_alias in referenced_tables:
            return True

        # Bridge: this join's right table feeds into another needed join
        if right in needed_rights or right_alias in needed_rights:
            return True

        return False

    # Iteratively expand needed set until stable (handles multi-hop chains)
    needed_rights = set(directly_needed)
    changed = True
    while changed:
        changed = False
        for j in joins_json:
            left = j["left"]
            if left in needed_rights and j["right"] not in needed_rights:
                needed_rights.add(j["right"])
                changed = True

    # Also walk backwards: if a join's right is needed, its left-side
    # predecessor join (if any) must also be kept
    changed = True
    while changed:
        changed = False
        for j in joins_json:
            right = j["right"]
            left  = j["left"]
            if right in needed_rights:
                # Find any join whose right == left (predecessor in chain)
                for prev in joins_json:
                    if prev["right"] == left and prev["right"] not in needed_rights:
                        needed_rights.add(prev["right"])
                        changed = True

    # ── Step 3: filter final list ──
    needed = []
    for j in joins_json:
        right       = j["right"]
        right_alias = real_to_alias.get(right, right)

        if right in needed_rights or right_alias in needed_rights:
            needed.append(j)
            print(f"✅ Join needed: {right} (referenced or bridge)")
        else:
            print(f"⏭️  Skipping join (not needed in chain): {right}")

    return needed


# ──────────────────────────────────────────────
# 🚀 MAIN PIPELINE
# ──────────────────────────────────────────────

def run_pipeline(input_data):
    print("\n==============================")
    print("RUNNING PIPELINE")
    print("==============================")

    ast = parse_sql(input_data["sql"])

    print("=====================================================================================")
    print("🧠 FULL AST:", ast.sql())
    print(ast.dump())

    schema   = load_schema()
    stats    = load_table_stats()
    graph    = build_join_graph(schema)
    cte_names = get_cte_names(ast)
    print("📌 CTE Tables:", cte_names)
    where_clause=input_data.get("where")
    joins = input_data.get("joins")

    # ──────────────────────────────────────────
    # 🔍 STEP 1 — Inspect SELECT + WHERE first
    #   Determine which tables are truly needed
    #   before touching joins at all.
    # ──────────────────────────────────────────
    print(f"where clause====={where_clause}")
    print("🔍 Collecting referenced tables from SELECT + WHERE...")
    referenced_tables = collect_referenced_tables(ast, schema,where_clause)
    print("📌 Referenced tables:", referenced_tables)

    from_expr  = ast.args.get("from") or ast.args.get("from_")
    base_table = from_expr.this.name if from_expr else None
    print("📌 Base table:", base_table)

    # Tables needed beyond the base FROM table (and outside CTEs)
    extra_tables_needed = {
        t for t in referenced_tables
        if t != base_table and t not in cte_names
    }
    print("📌 Extra tables needed (beyond base):", extra_tables_needed)

    # ──────────────────────────────────────────
    # 🔗 STEP 2 — Conditional join handling
    # ──────────────────────────────────────────
    if not extra_tables_needed:
        # SELECT + WHERE only touch the base table or CTEs — no join required
        print("⏭️  No joins needed — query is self-contained on base table")
        alias_map = extract_alias_map(ast)

    elif joins:
        # Manual joins provided: filter down to only what is referenced
        print("🟡 Using MANUAL JOIN override (filtered to needed tables only)")
        alias_map = extract_alias_map(ast)
        print("🧠 Initial Alias Map:", alias_map)

        needed_joins = filter_needed_joins(joins, referenced_tables, alias_map)

        if needed_joins:
            ast, alias_map = apply_manual_joins(ast, needed_joins, alias_map)
        else:
            print("⏭️  All manual joins filtered out — none are referenced in the query")

    else:
        # Auto-infer joins, but only for tables that are genuinely needed
        print("🤖 Using AUTO JOIN inference (for needed tables only)")
        ast, alias_map = infer_missing_aliases(ast, graph, schema)
        print("🧠 Alias Map AFTER inference:", alias_map)

        if base_table in cte_names:
            print("🚫 Skipping join inference (CTE base)")
        else:
            ast = infer_joins(ast, graph, alias_map)

    # ──────────────────────────────────────────
    # 🔥 WHERE CLAUSE
    # ──────────────────────────────────────────
    where_clause = input_data.get("where")

    if where_clause:
        print("🟣 Applying WHERE...")
        alias_map = extract_alias_map(ast)
        ast = apply_where(ast, where_clause, schema)
        if ast.args.get("where"):
            debug_alias_scope(ast.args["where"])
        if ast.args.get("where"):
            ast.set("where", cleanup_subquery_columns(ast.args["where"]))

    elif ast.args.get("where"):
        print("🟣 Resolving existing WHERE in SQL...")
        ast = apply_where(ast, None, schema)
        if ast.args.get("where"):
            debug_alias_scope(ast.args["where"])
        if ast.args.get("where"):
            ast.set("where", cleanup_subquery_columns(ast.args["where"]))

    # ──────────────────────────────────────────
    # 🔥 FORCE COLUMN RESOLUTION (CRITICAL FIX)
    # ──────────────────────────────────────────
    print("🔧 Resolving SELECT columns before optimization...")
    column_map = build_column_table_map(schema)
    resolve_columns_in_select(ast, column_map, root_ast=ast)

    # ──────────────────────────────────────────
    # 🔥 PREDICATE PUSHDOWN
    # ──────────────────────────────────────────
    print("🚀 Running Predicate Pushdown...")
    try:
        ast = predicate_pushdown(ast, schema)
        debug_subquery_alias_leak(ast, extract_table_alias_map(ast))
        debug_alias_scope(ast)
    except Exception as e:
        print("⚠️ Predicate pushdown failed:", str(e))

    # ──────────────────────────────────────────
    # 🔍 VALIDATION
    # ──────────────────────────────────────────
    ast       = normalize_aliases(ast)
    alias_map = extract_alias_map(ast)

    if joins:
        detect_unknown_aliases(ast, alias_map, cte_names)
        validate_manual_joins(ast, graph, alias_map, cte_names)

    # ──────────────────────────────────────────
    # 🧹 JOIN ELIMINATION
    # ──────────────────────────────────────────
    print("Running join elimination...")
    ast = eliminate_unused_joins(ast, schema)

    print("🔁 Rewriting outer SELECT aliases post-elimination...")
    alias_map = extract_table_alias_map(ast)
    ast = rewrite_outer_select(ast, alias_map)

    # ──────────────────────────────────────────
    # ⚡ COST OPTIMIZATION
    # ──────────────────────────────────────────
    print("Running cost-based optimization...")
    ast = optimize_join_order(ast, stats)

    # ──────────────────────────────────────────
    # 🔥 FINAL SQL
    # ──────────────────────────────────────────
    final_sql = ast.sql()
    print("\n--- FINAL SQL ---\n", final_sql)

    # ──────────────────────────────────────────
    # 🚀 EXECUTION
    # ──────────────────────────────────────────
    try:
        result = execute_query(final_sql)
    except Exception as e:
        print("Execution Error:", str(e))
        return {
            "optimized_sql": final_sql,
            "error": str(e),
            "result": []
        }

    return {
        "optimized_sql": final_sql,
        "result": result
    }