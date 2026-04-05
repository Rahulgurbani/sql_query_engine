import streamlit as st
import json
from app.main import run_pipeline

st.set_page_config(page_title="SQL Query Engine", layout="wide")

st.title(" Intelligent SQL Query Engine (AST Based)")
st.markdown("Supports: Joins • Subqueries • CTEs • Aliases • Optimization")

# -------------------------------
# SQL INPUT
# -------------------------------

st.subheader(" SQL Query")

sql_input = st.text_area(
    "Enter SQL Query",
    value="""SELECT employees.name, departments.department_name
FROM employees""",
    height=150
)

# -------------------------------
# WHERE INPUT (FIXED)
# -------------------------------

st.subheader(" WHERE Conditions")

where_mode = st.radio(
    "Choose WHERE Input Mode",
    ["Raw SQL", "JSON"]
)

where_input = None

if where_mode == "Raw SQL":
    where_text = st.text_area(
        "Enter WHERE clause (without 'WHERE')",
        value="employees.salary > (SELECT AVG(salary) FROM employees)",
        height=100
    )

    # FIX: send STRING, not list
    if where_text.strip():
        where_input = where_text.strip()

else:
    where_json_text = st.text_area(
        "Enter WHERE JSON",
        value=json.dumps({
            "conditions": [
                {"column": "employees.salary", "operator": ">", "value": 50000}
            ]
        }, indent=2),
        height=150
    )

    try:
        where_json = json.loads(where_json_text)

        # Convert JSON → SQL string (simple version)
        conditions = where_json.get("conditions", [])

        clauses = []
        for cond in conditions:
            col = cond["column"]
            op = cond["operator"]
            val = cond["value"]

            if isinstance(val, str):
                val = f"'{val}'"

            clauses.append(f"{col} {op} {val}")

        where_input = " AND ".join(clauses)

    except Exception as e:
        st.warning("Invalid JSON format for WHERE")
        where_input = None

# -------------------------------
# JOIN INPUT
# -------------------------------

st.subheader("🔗 JOIN Override (Optional)")

use_join_override = st.checkbox("Provide custom JOIN conditions")

join_input = None

if use_join_override:
    join_text = st.text_area(
        "Enter JOIN JSON",
        value=json.dumps([
            {
                "type": "INNER",
                "left": "employees",
                "right": "departments",
                "condition": "employees.department_id = departments.department_id"
            }
        ], indent=2),
        height=150
    )

    try:
        join_input = json.loads(join_text)
    except:
        st.warning("Invalid JOIN JSON")

# -------------------------------
# EXECUTION
# -------------------------------

if st.button("⚡ Run Query"):

    try:
        input_data = {
            "sql": sql_input,
            "where": where_input,   # ✅ FIXED
            "joins": join_input
        }

        st.write("🔍 Debug Input:", input_data)  # optional debug

        output = run_pipeline(input_data)
        
        # -------------------------------
        # OUTPUT
        # -------------------------------

        st.subheader("✅ Optimized SQL")
        st.code(output["optimized_sql"], language="sql")

        st.subheader("📊 Query Result")

        if output["result"]:
            st.dataframe(output["result"])
        else:
            st.info("No results found.")

    except Exception as e:
        st.error(f" Error: {str(e)}")