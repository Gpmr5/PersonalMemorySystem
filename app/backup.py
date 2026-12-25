"""Back up, validate, restore and export the PersonalMemorySystem database."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import BadZipFile, ZipFile

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo


TABLES = {
    "memories": ("id",),
    "memory_sessions": ("id",),
    "memory_turns": ("session_id", "id"),
    "memory_proposals": ("id",),
}
VECTOR_TABLE = "memory_embeddings"


@contextmanager
def new_file(destination: Path):
    destination = destination.expanduser().absolute()
    if os.path.lexists(destination):
        raise FileExistsError(f"Output already exists: {destination}")
    with NamedTemporaryFile(dir=destination.parent, prefix=".memory-", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        yield temporary
        with temporary.open("rb") as handle:
            os.fsync(handle.fileno())
        os.link(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def run_pg(tool: str, args: list[str], dsn: str | None = None):
    env = os.environ.copy()
    with TemporaryDirectory(prefix="jarvis-pg-") as directory:
        if dsn is not None:
            options = conninfo_to_dict(dsn)
            if any("\r" in value or "\n" in value or value != value.strip() for value in options.values()):
                raise ValueError("Connection options must be single-line values without edge whitespace")
            if "service" in options:
                raise ValueError("Use direct PostgreSQL connection settings for archive operations")
            # Keep the DSN and credentials out of the process argument list.
            service = Path(directory) / "pg_service.conf"
            service.write_text("[jarvis_archive]\n" + "".join(f"{key}={value}\n" for key, value in options.items()))
            service.chmod(0o600)
            env["PGSERVICEFILE"] = str(service)
            args = ["--dbname=service=jarvis_archive", "--no-password", *args]
        subprocess.run([tool, *args], env=env, check=True, stdout=subprocess.DEVNULL)


def file_hash(path: Path) -> str:
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


@contextmanager
def read_snapshot(dsn: str):
    with psycopg.connect(dsn, connect_timeout=5) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        connection.execute("SET LOCAL TIME ZONE 'UTC'")
        connection.execute("SET LOCAL DateStyle TO 'ISO, YMD'")
        connection.execute("SET LOCAL extra_float_digits TO 3")
        yield connection


def rows_as_json(connection, table: str, ordering: tuple[str, ...]):
    order = sql.SQL(", ").join(map(sql.Identifier, ordering))
    statement = sql.SQL("SELECT row_to_json(row)::text FROM public.{} AS row ORDER BY {}").format(
        sql.Identifier(table), order
    )
    with connection.cursor(name="archive_rows") as cursor:
        cursor.execute(statement)
        for (value,) in cursor:
            yield value


def table_fingerprints(connection):
    tables = TABLES.copy()
    if connection.execute("SELECT to_regclass('public.memory_embeddings')").fetchone()[0]:
        tables[VECTOR_TABLE] = ("memory_id",)
    result = {}
    for table, ordering in tables.items():
        digest = sha256()
        count = 0
        for row in rows_as_json(connection, table, ordering):
            digest.update((row + "\n").encode("utf-8"))
            count += 1
        result[table] = {"rows": count, "sha256": digest.hexdigest()}
    return result


def backup(dsn: str, destination: Path):
    with new_file(destination) as output, TemporaryDirectory(prefix="jarvis-dump-") as directory:
        dump = Path(directory) / "database.dump"
        with read_snapshot(dsn) as connection:
            snapshot = connection.execute("SELECT pg_export_snapshot()").fetchone()[0]
            tables = table_fingerprints(connection)
            run_pg("pg_dump", ["--format=custom", f"--snapshot={snapshot}", f"--file={dump}"], dsn)

        manifest = {
            "format": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "archive_sha256": file_hash(dump),
            "tables": tables,
        }
        with ZipFile(output, "w") as bundle:
            bundle.write(dump, "database.dump")
            bundle.writestr("manifest.json", json.dumps(manifest, indent=2) + "\n")
    return manifest


@contextmanager
def checked_archive(source: Path):
    with TemporaryDirectory(prefix="jarvis-restore-") as directory:
        dump = Path(directory) / "database.dump"
        with ZipFile(source.expanduser()) as bundle:
            if sorted(bundle.namelist()) != ["database.dump", "manifest.json"]:
                raise ValueError("Unexpected files in the backup bundle")
            if bundle.getinfo("manifest.json").file_size > 16_384:
                raise ValueError("Backup manifest is too large")
            manifest = json.loads(bundle.read("manifest.json"))
            if (
                not isinstance(manifest, dict) or manifest.get("format") != 1
                or not isinstance(manifest.get("tables"), dict)
                or set(manifest["tables"]) not in (set(TABLES), {*TABLES, VECTOR_TABLE})
            ):
                raise ValueError("Unrecognized PersonalMemorySystem backup manifest")
            with bundle.open("database.dump") as member, dump.open("wb") as output:
                shutil.copyfileobj(member, output)
        if file_hash(dump) != manifest.get("archive_sha256"):
            raise ValueError("Backup checksum does not match")
        run_pg("pg_restore", ["--list", str(dump)])
        yield dump, manifest


def restore(source: Path, admin_dsn: str, name: str, owner: str | None = None):
    if not name or len(name.encode("utf-8")) > 63 or "\x00" in name:
        raise ValueError("Enter a new database name between 1 and 63 UTF-8 bytes")
    with checked_archive(source) as (dump, manifest):
        statement = sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name))
        if owner is not None:
            statement += sql.SQL(" OWNER {}").format(sql.Identifier(owner))
        # CREATE DATABASE itself rejects an existing name, including concurrent attempts.
        with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as connection:
            connection.execute(statement)
        target = make_conninfo(admin_dsn, dbname=name)
        try:
            run_pg("pg_restore", ["--single-transaction", "--exit-on-error", str(dump)], target)
            with read_snapshot(target) as connection:
                actual = table_fingerprints(connection)
            if actual != manifest["tables"]:
                raise ValueError("Restored rows do not match the backup manifest")
        except (OSError, ValueError, psycopg.Error, subprocess.CalledProcessError) as error:
            raise ValueError(f"Restore could not be validated. New database {name!r} was left for inspection: {error}") from error
    return actual


def export_memories(dsn: str, destination: Path) -> int:
    with new_file(destination) as output, read_snapshot(dsn) as connection, output.open("w", encoding="utf-8") as file:
        file.write('{"format":1,"memories":[\n')
        count = 0
        for row in rows_as_json(connection, "memories", ("id",)):
            if count:
                file.write(",\n")
            file.write(row)
            count += 1
        file.write("\n]}\n")
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("create").add_argument("destination", type=Path)
    commands.add_parser("verify").add_argument("source", type=Path)
    restore_command = commands.add_parser("restore")
    restore_command.add_argument("source", type=Path)
    restore_command.add_argument("--to", required=True, help="Name of a database that does not exist")
    restore_command.add_argument("--owner", help="An existing PostgreSQL role to own the new database")
    commands.add_parser("export").add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "create":
            result = backup(os.environ["MEMORY_DATABASE_URL"], args.destination)["tables"]
        elif args.command == "verify":
            with checked_archive(args.source) as (_, manifest):
                result = manifest
        elif args.command == "restore":
            result = restore(args.source, os.environ["MEMORY_RESTORE_ADMIN_URL"], args.to, args.owner)
        else:
            result = {"exported_memories": export_memories(os.environ["MEMORY_DATABASE_URL"], args.destination)}
    except (KeyError, OSError, ValueError, BadZipFile, psycopg.Error, subprocess.CalledProcessError) as error:
        parser.exit(2, f"Memory archive operation failed: {error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
