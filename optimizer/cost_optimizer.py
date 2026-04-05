def optimize_join_order(ast, stats):
    from_expr = ast.args.get("from")
    joins = from_expr.args.get("joins", [])

    joins.sort(
        key=lambda j: stats.get(j.this.name, 1000000)
    )

    from_expr.set("joins", joins)

    return ast