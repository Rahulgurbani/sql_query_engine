from sqlalchemy import create_engine, text
from app.config import DATABASE_URL


def execute_query(sql):
    engine = create_engine(DATABASE_URL)

    with engine.connect() as conn:
        result = conn.execute(text(sql))
        return [dict(row._mapping) for row in result]