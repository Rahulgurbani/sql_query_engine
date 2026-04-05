from sqlalchemy import create_engine, text
from app.config import DATABASE_URL


def load_table_stats():
    engine = create_engine(DATABASE_URL)
    stats = {}

    with engine.connect() as conn:
        tables = conn.execute(text(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='public'"
        ))

        for row in tables:
            table = row[0]
            count = conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar()
            stats[table] = count

    return stats