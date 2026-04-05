from app.main import run_pipeline

input_data = {
    "sql": "SELECT employees.name, departments.budget FROM employees",

    # ✅ Correct join based on your schema
    "joins": [
        {
            "type": "INNER",
            "left": "employees",
            "right": "departments",
            "condition": "employees.department_id = departments.department_id"
        }
    ],

    "where": {
        "conditions": [
            {"column": "employees.salary", "operator": ">", "value": 50000}
        ]
    }
}

output = run_pipeline(input_data)

print("Optimized SQL:\n", output["optimized_sql"])
print("\nResult:\n", output["result"])