"""Compare search modes with synthetic data in an empty, dedicated test database."""
import json
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from app.database import connect
from app.retrieval import search


def main():
    dataset = json.loads(Path(__file__).with_name("cases.json").read_text(encoding="utf-8"))
    with connect() as connection:
        if connection.execute("SELECT 1 FROM memories LIMIT 1").fetchone():
            raise SystemExit("Use an empty dedicated evaluation database")
        keys_by_id = {}
        for memory in dataset["memories"]:
            memory_id = uuid4()
            keys_by_id[memory_id] = memory["key"]
            connection.execute(
                "INSERT INTO memories (id, kind, title, content) VALUES (%s, %s, %s, %s)",
                (memory_id, memory["kind"], memory["title"], memory["content"]),
            )

        # Warm the local model and build vectors before measuring steady-state queries.
        actual_mode, reason, _ = search(connection, "PostgreSQL", "semantic", None, 3)
        if actual_mode != "semantic":
            raise SystemExit(reason)
        for mode in ("lexical", "semantic", "hybrid"):
            cases = []
            for case in dataset["queries"]:
                started = perf_counter()
                _, _, rows = search(connection, case["query"], mode, None, 3)
                cases.append(
                    {
                        **case,
                        "results": [keys_by_id[row["id"]] for row in rows],
                        "scores": [round(row["similarity"], 3) if row["similarity"] is not None else None for row in rows],
                        "ms": round((perf_counter() - started) * 1000, 1),
                    }
                )
            print(json.dumps({"mode": mode, "cases": cases}, ensure_ascii=False))
        connection.rollback()


if __name__ == "__main__":
    main()
