from sqlglot import exp

def extract_tables(ast, alias_map, valid_tables):
    tables = set()

    # FROM clause
    from_expr = ast.args.get("from")
    if from_expr and from_expr.this:
        tables.add(from_expr.this.name)

    # Column references
    for col in ast.find_all(exp.Column):
        if not col.table:
            continue

        table = col.table

        if table in alias_map:
            tables.add(alias_map[table])   # alias → real

        elif table in valid_tables:
            tables.add(table)             # real table

        else:
            print(f"❌ Invalid alias/table: {table} → ignored")

    return tables
    

def extract_table_alias_map(ast):
    table_map = {}

    for table in ast.find_all(exp.Table):
        name = table.name
        alias = table.alias

        if alias:
            table_map[alias] = name
        else:
            table_map[name] = name

    print("🧠 Alias Map:", table_map)

    return table_map