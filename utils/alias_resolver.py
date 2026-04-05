from sqlglot import exp


def extract_alias_map(ast):
    alias_map = {}

    for table in ast.find_all(exp.Table):
        name = table.name
        alias = table.alias

        if alias:
            alias_map[alias] = name
        else:
            alias_map[name] = name

    return alias_map