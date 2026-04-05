def get_cte_names(ast):
    cte_names = set()

    with_expr = ast.args.get("with")
    if not with_expr:
        return cte_names

    ctes = with_expr.args.get("expressions", [])

    for cte in ctes:
        alias = cte.args.get("alias")

        if not alias:
            continue

        alias_this = alias.args.get("this")

        if isinstance(alias_this, str):
            name = alias_this
        elif hasattr(alias_this, "name"):
            name = alias_this.name
        elif hasattr(alias_this, "this"):
            name = alias_this.this
        else:
            name = str(alias_this)

        if name:
            cte_names.add(name)

    return cte_names