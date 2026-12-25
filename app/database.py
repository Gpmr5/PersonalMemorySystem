import argparse
import os
from importlib.resources import files

import psycopg
from psycopg.rows import dict_row


def connect():
    return psycopg.connect(
        os.environ["MEMORY_DATABASE_URL"],
        connect_timeout=5,
        row_factory=dict_row,
    )


def initialize(*, enable_vector: bool = False):
    schema = files("app").joinpath("schema.sql").read_text(encoding="utf-8")
    with connect() as connection:
        connection.execute(schema)
        if enable_vector:
            installed = connection.execute(
                "SELECT 1 FROM pg_extension WHERE extname = 'vector'"
            ).fetchone()
            if installed is None:
                raise RuntimeError("Enable the vector extension in this database first")
            vector_schema = files("app").joinpath("vector_schema.sql").read_text(encoding="utf-8")
            connection.execute(vector_schema)


def purge_expired_sessions() -> int:
    with connect() as connection:
        result = connection.execute("DELETE FROM memory_sessions WHERE expires_at <= now()")
        return result.rowcount


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Initialize or maintain the memory database")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--enable-vector", action="store_true", help="Create the vector table")
    actions.add_argument("--purge-expired", action="store_true", help="Delete expired sessions and turns")
    args = parser.parse_args()
    if args.purge_expired:
        print(f"Deleted expired sessions: {purge_expired_sessions()}")
    else:
        try:
            initialize(enable_vector=args.enable_vector)
        except RuntimeError as error:
            parser.exit(1, f"{error}\n")
