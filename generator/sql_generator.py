def generate_sql(ir):
    query = f"SELECT {', '.join(ir.select)}"
    query += f"\nFROM {ir.from_table}"

    for join in ir.joins:
        query += f"\n{join['type']} JOIN {join['right']} ON {join['condition']}"

    if ir.where:
        query += f"\nWHERE {' AND '.join(ir.where)}"

    if ir.order_by:
        query += f"\nORDER BY {', '.join(ir.order_by)}"

    return query + ";"