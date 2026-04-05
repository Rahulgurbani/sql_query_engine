from sqlalchemy import create_engine, inspect
import os


# ---------------------------------------
# 🔹 Build column → table map (FIXED)
# ---------------------------------------
def build_column_table_map(schema):
    column_map = {}

    tables = schema.get("tables", {})

    for table, columns in tables.items():
        for col in columns:
            col_name = col["name"]  # ✅ correct extraction

            column_map.setdefault(col_name, set()).add(table)

    print("📊 Column → Table Map:", column_map)  # 🔍 debug

    return column_map


# ---------------------------------------
# 🔹 Load schema from DB
# ---------------------------------------
def load_schema():
    engine = create_engine(os.getenv("DATABASE_URL"))
    inspector = inspect(engine)

    schema = {
        "tables": {},
        "foreign_keys": {}
    }

    for table in inspector.get_table_names():

        # ✅ Store full column metadata (unchanged)
        columns = inspector.get_columns(table)
        schema["tables"][table] = columns

        # ✅ Extract foreign keys
        fks = inspector.get_foreign_keys(table)
        if fks:
            schema["foreign_keys"][table] = fks

    # ---------------------------------------
    # 🔍 Debug logs
    # ---------------------------------------
    print("📊 Loaded Tables:", list(schema["tables"].keys()))
    print("🔗 Foreign Keys:", schema["foreign_keys"])

    # Optional: preview column map
    # build_column_table_map(schema)

    return schema