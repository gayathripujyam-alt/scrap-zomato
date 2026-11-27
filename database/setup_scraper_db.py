import os
import psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT

HOST = os.getenv("PGHOST", "localhost")
PORT = int(os.getenv("PGPORT", "5432"))
USER = os.getenv("PGUSER", "postgres")
PASSWORD = os.getenv("PGPASSWORD", "postgres")
TARGET_DB = os.getenv("SCRAPER_DB_NAME", "scraper")


def ensure_scraper_database():
    conn = psycopg2.connect(host=HOST, port=PORT, user=USER, password=PASSWORD, dbname="postgres")
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (TARGET_DB,))
    if cur.fetchone() is None:
        cur.execute(f'CREATE DATABASE "{TARGET_DB}"')
        print(f"Created PostgreSQL database '{TARGET_DB}'.")
    else:
        print(f"PostgreSQL database '{TARGET_DB}' already exists.")
    cur.close()
    conn.close()


if __name__ == "__main__":
    ensure_scraper_database()
