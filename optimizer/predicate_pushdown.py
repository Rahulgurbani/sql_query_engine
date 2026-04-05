from sqlglot import exp
from utils.ast_util import extract_table_alias_map
from schema.schema_loader import build_column_table_map

IMMUTABLE_FUNC_NAMES = {"UPPER", "LOWER", "LENGTH", "TRIM", "ABS", "ROUND", "COALESCE", "CAST"}
VOLATILE_FUNC_NAMES = {"RANDOM", "RAND", "NOW", "CURRENT_TIMESTAMP", "UUID"}

# ─────────────────────────────────────────────
# DEBUG
# ─────────────────────────────────────────────

def debug_subquery_alias_leak(expr, alias_map):
    print("\n🔍 DEBUG: Checking subquery alias leakage...")
    leaks_found = False
    for sub in expr.find_all(exp.Subquery):
        local_alias_map = extract_table_alias_map(sub)
        print("   ➤ Subquery local aliases:", local_alias_map)
        for col in sub.find_all(exp.Column):
            table = get_name(col.table)
            if not table:
                continue
            if table not in local_alias_map:
                print(f"   ❌ LEAK DETECTED → {table}.{col.name}")
                leaks_found = True
    if not leaks_found:
        print("   ✅ No alias leakage detected")
    print("--------------------------------------------------\n")

# ─────────────────────────────────────────────

def is_immutable_function(node):
    return isinstance(node, exp.Func) and node.name.upper() in IMMUTABLE_FUNC_NAMES

def is_volatile_function(node):
    return isinstance(node, exp.Func) and node.name.upper() in VOLATILE_FUNC_NAMES

def get_name(obj):
    if obj is None: return None
    if isinstance(obj, str): return obj
    return obj.name if hasattr(obj, 'name') and obj.name else str(obj)

# ─────────────────────────────────────────────

def flatten_and(expr):
    if isinstance(expr, exp.And):
        return flatten_and(expr.left) + flatten_and(expr.right)
    return [expr]

def normalise_predicates(where_expr):
    return flatten_and(where_expr)

def build_scope_context(select_node):
    return {
        "has_group_by": bool(select_node.args.get("group")),
        "has_limit": bool(select_node.args.get("limit")),
        "has_distinct": bool(select_node.args.get("distinct")),
    }

def get_predicate_tables(predicate, alias_map, column_map):
    tables = set()
    for col in predicate.find_all(exp.Column):
        table_part = get_name(col.table)
        if table_part:
            tables.add(alias_map.get(table_part, table_part))
        elif col.name in column_map:
            tables.update(column_map[col.name])
    return tables

# ─────────────────────────────────────────────
# SAFETY
# ─────────────────────────────────────────────

def contains_subquery(predicate):
    return (
        any(isinstance(n, exp.Subquery) for n in predicate.find_all(exp.Subquery)) or
        any(isinstance(n, exp.Select) for n in predicate.find_all(exp.Select))
    )

def sanitize_subquery_aliases(predicate, alias_map):
    for sub in predicate.find_all(exp.Subquery):
        local_alias_map = extract_table_alias_map(sub)
        for col in sub.find_all(exp.Column):
            table = get_name(col.table)
            if not table:
                continue
            if table in local_alias_map:
                continue
            col.set("table", None)
    return predicate

def is_inside_subquery(node):
    curr = node.parent
    while curr:
        if isinstance(curr, (exp.Subquery, exp.Select)):
            if curr.parent is not None:
                return True
        curr = curr.parent
    return False

# ─────────────────────────────────────────────
# ONLY TOP LEVEL TABLES
# ─────────────────────────────────────────────

def is_top_level_table(node):
    parent = node.parent
    if not isinstance(parent, (exp.From, exp.Join)):
        return False
    curr = node
    while curr:
        if isinstance(curr, exp.Subquery):
            return False
        curr = curr.parent
    return True

# ─────────────────────────────────────────────
# NEW: Strip table qualifiers from a CTE's SELECT list
# after its base table has been wrapped in a subquery.
# ─────────────────────────────────────────────

def strip_cte_select_qualifiers(ast, real_table_name):
    """
    After predicate pushdown wraps `real_table_name` in a subquery inside a CTE,
    the CTE's SELECT list columns like `employees.id` become invalid because
    `employees` now refers to the subquery alias, not the original table.

    Fix: unqualify those columns (remove the table prefix) so they resolve
    correctly against the subquery alias.
    """
    with_clause = ast.args.get("with")
    if not with_clause:
        return

    for cte in with_clause.find_all(exp.CTE):
        cte_select = cte.this  # the SELECT inside the CTE
        if not isinstance(cte_select, exp.Select):
            continue

        # Check if this CTE's FROM references the real_table_name (now a subquery)
        from_clause = cte_select.args.get("from")
        if not from_clause:
            continue

        # The FROM is now a Subquery node after pushdown — check its alias
        from_node = from_clause.this
        from_alias = None
        if isinstance(from_node, exp.Subquery):
            alias_node = from_node.args.get("alias")
            if alias_node:
                from_alias = get_name(alias_node.this)

        # If the subquery alias matches real_table_name, strip qualifiers
        # from the CTE SELECT expressions
        if from_alias == real_table_name:
            for sel_expr in cte_select.expressions:
                for col in sel_expr.find_all(exp.Column):
                    table_part = get_name(col.table)
                    if table_part == real_table_name:
                        col.set("table", None)

# ─────────────────────────────────────────────
# GLOBAL WHERE REWRITE
# ─────────────────────────────────────────────

def rewrite_global_where(expr, alias_map, cte_names=None):
    cte_names = cte_names or set()

    # reverse map: physical_table → alias
    reverse_map = {}
    for alias, real in alias_map.items():
        if real not in reverse_map:
            reverse_map[real] = alias

    # find outer base alias (e.g. 'e' → emp_cte)
    outer_base_alias = None
    for alias, real in alias_map.items():
        if real in cte_names:
            outer_base_alias = alias
            break

    def _is_in_subquery(col, root_select):
        curr = col.parent
        while curr:
            if isinstance(curr, exp.Select) and curr is not root_select:
                return True, curr
            curr = curr.parent
        return False, None

    for col in expr.find_all(exp.Column):
        in_sub, sub_select = _is_in_subquery(col, expr)
        t = get_name(col.table)

        if in_sub:
            if not t:
                # re-qualify unqualified columns inside subquery against subquery's base table
                if sub_select:
                    sub_from = sub_select.args.get("from")
                    if sub_from:
                        base = sub_from.this
                        if isinstance(base, exp.Table):
                            col.set("table", exp.to_identifier(base.name))
            else:
                # rewrite leaked outer alias inside subquery
                local_aliases = extract_table_alias_map(sub_select)
                if t not in local_aliases:
                    for alias, real in alias_map.items():
                        if real == t:
                            col.set("table", exp.to_identifier(alias))
                            break
        else:
            if not t:
                # unqualified outer column → use CTE base alias
                if outer_base_alias:
                    col.set("table", exp.to_identifier(outer_base_alias))
            else:
                # qualified with physical table name → rewrite to alias
                if t in reverse_map and reverse_map[t] != t:
                    col.set("table", exp.to_identifier(reverse_map[t]))

    return expr

def rewrite_outer_select(ast, alias_map):
    """
    After join elimination, the outer SELECT list may reference physical table
    names (e.g. employees.name) that are no longer directly in the outer FROM.
    
    Strategy:
    - Collect aliases that are DIRECTLY in the outer FROM + JOINs (not via CTE internals)
    - For any SELECT column whose table qualifier is NOT one of those direct aliases,
      strip the qualifier entirely (it's either resolvable unqualified, or via a CTE)
    - Special case: if the qualifier maps to a CTE alias, rewrite to that CTE alias
    """
    # Step 1: collect aliases actually present in outer FROM + JOINs
    direct_aliases = set()

    from_clause = ast.args.get("from")
    if from_clause:
        tbl = from_clause.this
        if isinstance(tbl, exp.Subquery):
            alias_node = tbl.args.get("alias")
            if alias_node:
                direct_aliases.add(get_name(alias_node.this))
        elif isinstance(tbl, exp.Table):
            direct_aliases.add(tbl.alias or tbl.name)

    for join in (ast.args.get("joins") or []):
        tbl = join.this
        if isinstance(tbl, exp.Subquery):
            alias_node = tbl.args.get("alias")
            if alias_node:
                direct_aliases.add(get_name(alias_node.this))
        elif isinstance(tbl, exp.Table):
            direct_aliases.add(tbl.alias or tbl.name)

    # Step 2: build map from physical_table → cte_alias
    # e.g. employees → e  (because e → emp_cte → employees)
    # We need CTE definitions for this
    cte_physical_to_alias = {}
    with_clause = ast.args.get("with")
    if with_clause:
        for cte in with_clause.find_all(exp.CTE):
            cte_alias = get_name(cte.args.get("alias").this)
            cte_select = cte.this
            if isinstance(cte_select, exp.Select):
                from_node = cte_select.args.get("from")
                if from_node:
                    base = from_node.this
                    # base is either a Table or a Subquery (after pushdown)
                    if isinstance(base, exp.Subquery):
                        inner_from = base.this.args.get("from")
                        if inner_from and isinstance(inner_from.this, exp.Table):
                            physical = inner_from.this.name
                            cte_physical_to_alias[physical] = cte_alias
                    elif isinstance(base, exp.Table):
                        cte_physical_to_alias[base.name] = cte_alias

    # Step 3: find the outer CTE alias that is in direct_aliases
    # e.g. 'e' is in direct_aliases and maps to emp_cte
    # Build: physical_table → outer_alias for use in SELECT rewrite
    physical_to_outer_alias = {}
    for alias, real in alias_map.items():
        if alias in direct_aliases:
            # real is the CTE name (emp_cte), find what physical table it wraps
            for phys, cte_a in cte_physical_to_alias.items():
                if cte_a == alias:
                    physical_to_outer_alias[phys] = alias

    # Step 4: rewrite outer SELECT expressions only
    for sel_expr in ast.expressions:
        for col in sel_expr.find_all(exp.Column):
            t = get_name(col.table)
            if not t:
                continue

            if t in direct_aliases:
                # Already correct — uses a surviving alias
                continue

            if t in physical_to_outer_alias:
                # Rewrite physical table name to the CTE alias
                # e.g. employees.name → e.name
                col.set("table", exp.to_identifier(physical_to_outer_alias[t]))
            else:
                # Table qualifier is stale/invalid — strip it
                # The column is either unambiguous or will be resolved by the DB
                col.set("table", None)

    return ast
# ─────────────────────────────────────────────
# PUSHDOWN REWRITE
# ─────────────────────────────────────────────

def rewrite_predicate_for_subquery(predicate, target_alias, real_table_name):
    if contains_subquery(predicate):
        return predicate.copy()

    new_pred = predicate.copy()

    for col in new_pred.find_all(exp.Column):
        if is_inside_subquery(col):
            continue
        col.set("table", exp.to_identifier(real_table_name))

    return new_pred

# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────

def predicate_pushdown(ast, schema):
    where = ast.args.get("where")
    if not where:
        return ast

    alias_map = extract_table_alias_map(ast)
    column_map = build_column_table_map(schema)
    scope_context = build_scope_context(ast)
    cte_names = {
        get_name(cte.args.get("alias").this)
        for cte in ast.find_all(exp.CTE)
    }

    predicates = normalise_predicates(where.this)

    pushable = {}
    global_preds = []

    for pred in predicates:
        tables = get_predicate_tables(pred, alias_map, column_map)
        volatile = any(is_volatile_function(n) for n in pred.walk())

        if contains_subquery(pred):
            global_preds.append(pred.copy())
            continue

        if len(tables) == 1 and not volatile and not scope_context["has_group_by"]:
            table = list(tables)[0]
            pushable.setdefault(table, []).append(pred)
        else:
            global_preds.append(pred)

    for node in ast.find_all(exp.Table):
        if not is_top_level_table(node):
            continue

        alias = node.alias_or_name
        real_table = alias_map.get(alias, node.name)

        if real_table in pushable:
            preds = pushable[real_table]

            condition = preds[0]
            for p in preds[1:]:
                condition = exp.and_(condition, p)

            pushed = rewrite_predicate_for_subquery(condition, alias, real_table)
            print("🧪 AFTER REWRITE:", pushed.sql())
            pushed = sanitize_subquery_aliases(pushed, alias_map)
            print("🧪 AFTER SANITIZE:", pushed)

            clean_table = exp.Table(this=exp.to_identifier(real_table))

            new_subquery = (
                exp.select("*")
                .from_(clean_table)
                .where(pushed)
                .subquery(alias)
            )

            node.replace(new_subquery)

            # ✅ FIX 1: Strip CTE SELECT qualifiers immediately after wrapping
            strip_cte_select_qualifiers(ast, real_table)

    if global_preds:
        final = []
        for gp in global_preds:
            rewritten = gp.copy()
            rewritten = sanitize_subquery_aliases(rewritten, alias_map)
            rewritten = rewrite_global_where(rewritten, alias_map,cte_names)
            final.append(rewritten)

        cond = final[0]
        for p in final[1:]:
            cond = exp.and_(cond, p)

        ast.set("where", exp.Where(this=cond))
    else:
        ast.set("where", None)

    # ✅ NOTE: rewrite_outer_select intentionally NOT called here.
    # It must run after eliminate_unused_joins() in main.py.

    return ast