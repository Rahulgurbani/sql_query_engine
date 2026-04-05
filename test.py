import os
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

# Load environment variables
load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

def test_connection():
    if not DATABASE_URL:
        raise ValueError("❌ DATABASE_URL not found in .env")

    try:
        print("🔄 Connecting to database...")

        # Create engine
        engine = create_engine(DATABASE_URL)

        # Connect and execute test query
        with engine.connect() as connection:
            result = connection.execute(text("SELECT 1 as test"))

            for row in result:
                print("✅ Connection successful!")
                print("Result:", dict(row._mapping))

    except SQLAlchemyError as e:
        print("❌ Database connection failed!")
        print("Error:", str(e))

    except Exception as e:
        print("❌ Unexpected error!")
        print("Error:", str(e))


if __name__ == "__main__":
    test_connection()