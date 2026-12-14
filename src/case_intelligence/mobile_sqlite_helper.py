"""Deserialize an untrusted SQLite mobile export inside a bounded child process."""
from __future__ import annotations

from contextlib import closing
import json
import re
import resource
import sqlite3
import sys

_MAX_INPUT = 16 * 1024**2
_MAX_OUTPUT = 32 * 1024**2
_COLUMNS = (
    "id", "kind", "timestamp", "sender", "participants", "body", "deleted",
    "edited", "unsent", "attachment", "latitude", "longitude",
)


def extract_sqlite_events(raw: bytes) -> dict:
    """Deserialize only a self-contained database. No input is interpreted as a path or query."""
    if (len(raw) < 100 or len(raw) > _MAX_INPUT or raw[:16] != b"SQLite format 3\x00"
            or raw[18:20] != b"\1\1"
            or (int.from_bytes(raw[16:18], "big") if raw[16:18] != b"\0\1" else 65536)
            * int.from_bytes(raw[28:32], "big") != len(raw)):
        raise ValueError("Incomplete SQLite snapshot or unresolved journal")
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(raw)
        db.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        db.setconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)
        db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
        db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_VIEW, False)
        for limit, cap in (
            (sqlite3.SQLITE_LIMIT_LENGTH, 512_000),
            (sqlite3.SQLITE_LIMIT_SQL_LENGTH, 65536),
            (sqlite3.SQLITE_LIMIT_COLUMN, 64),
            (sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 32),
            (sqlite3.SQLITE_LIMIT_ATTACHED, 0),
        ):
            db.setlimit(limit, cap)
        steps = 0

        def interrupted():
            nonlocal steps
            steps += 1
            return steps > 10_000

        db.set_progress_handler(interrupted, 1000)
        db.execute("PRAGMA query_only=ON").close()
        db.execute("PRAGMA temp_store=MEMORY").close()
        with closing(db.execute("SELECT type,name,sql FROM sqlite_schema LIMIT 257")) as schema:
            definitions = list(schema)
        if len(definitions) > 256 or any(
            kind not in {"table", "index"} or re.search(r"(?i)\bVIRTUAL\b", sql or "")
            for kind, _, sql in definitions
        ):
            raise ValueError("Unsupported database objects")
        with closing(db.execute("PRAGMA table_xinfo('events')")) as cols:
            columns = tuple(str(item[1]).casefold() for item in cols if not item[6])
        if not set(_COLUMNS) <= set(columns) or set(columns) & {"rowid", "oid", "_rowid_"}:
            raise ValueError("No unambiguous export table")
        with closing(db.execute("PRAGMA quick_check(1)")) as check:
            if check.fetchone() != ("ok",):
                raise ValueError("Inconsistent SQLite snapshot")
        db.set_authorizer(lambda action, name, *_: sqlite3.SQLITE_OK if (
            action == sqlite3.SQLITE_SELECT or action == sqlite3.SQLITE_READ and name == "events"
        ) else sqlite3.SQLITE_DENY)
        rows = []
        chars = 0
        with closing(db.execute("SELECT rowid,* FROM events NOT INDEXED ORDER BY rowid LIMIT 25001")) as cursor:
            for record in cursor:
                values = []
                for item in record[1:]:
                    if item is None:
                        text = ""
                    elif type(item) in (int, float):
                        text = str(item)
                    elif isinstance(item, str):
                        text = item
                    else:
                        raise ValueError("Unsupported mobile SQLite column type")
                    if len(text) > 100_000:
                        raise ValueError("Oversized mobile SQLite value")
                    chars += len(text)
                    if chars > _MAX_OUTPUT:
                        raise ValueError("Oversized mobile SQLite export")
                    values.append(text)
                rows.append([int(record[0]), values])
        return {"columns": list(columns), "rows": rows}


def main() -> int:
    for key, cap in (
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_CPU, 15),
        (resource.RLIMIT_AS, 512 * 1024**2),
        (resource.RLIMIT_FSIZE, _MAX_OUTPUT),
        (resource.RLIMIT_NOFILE, 32),
    ):
        limits = resource.getrlimit(key)
        bound = min(n for n in (*limits, cap) if n != resource.RLIM_INFINITY)
        resource.setrlimit(key, (bound, bound))
    try:
        raw = sys.stdin.buffer.read(_MAX_INPUT + 1)
        result = extract_sqlite_events(raw)
        output = json.dumps(result, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        if len(output) > _MAX_OUTPUT:
            return 2
        sys.stdout.buffer.write(output)
        return 0
    except Exception:
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
