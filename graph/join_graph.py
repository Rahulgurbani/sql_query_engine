import networkx as nx


def build_join_graph(schema):
    G = nx.Graph()

    for table, fks in schema["foreign_keys"].items():
        for fk in fks:
            ref_table = fk["referred_table"]

            if not ref_table:
                continue

            local_col = fk["constrained_columns"][0]
            ref_col = fk["referred_columns"][0]

            condition = f"{table}.{local_col} = {ref_table}.{ref_col}"

            G.add_edge(
                table,
                ref_table,
                condition=condition
            )

    print("🌐 GRAPH NODES:", list(G.nodes))
    print("🌐 GRAPH EDGES:", list(G.edges(data=True)))

    return G