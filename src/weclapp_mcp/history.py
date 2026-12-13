"""What was done through this server and by whom. Field names, filter names, ids and errors are kept, never values or tokens."""

import json
import sqlite3
import threading
import time
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS log(
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, user TEXT NOT NULL, tool TEXT NOT NULL, kind TEXT NOT NULL, entity TEXT,
  record_id TEXT, dry_run INTEGER NOT NULL, status TEXT NOT NULL, error TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS log_entity ON log(entity, id);
"""


class History:
    def __init__(self, path: str = ":memory:", clock=time.time, keep: int = 100_000):
        self._now, self._keep = clock, keep
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)

    def record(
        self,
        user: str,
        tool: str,
        entity: str | None = None,
        record_id: str | None = None,
        kind: str = "write",
        dry_run: bool = False,
        status: str = "ok",
        error: str | None = None,
        detail: dict | None = None,
    ) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO log(ts, user, tool, kind, entity, record_id, dry_run, status, error, detail) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    self._now(),
                    user,
                    tool,
                    kind,
                    entity and entity[:60],
                    record_id,
                    int(dry_run),
                    status,
                    error and error[:300],
                    json.dumps(detail, ensure_ascii=False) if detail else None,
                ),
            )
            self._db.execute("DELETE FROM log WHERE id <= (SELECT MAX(id) FROM log) - ?", (self._keep,))

    def query(
        self,
        limit: int = 50,
        entity: str | None = None,
        record_id: str | None = None,
        user: str | None = None,
        include_reads: bool = False,
        include_dry_runs: bool = False,
        only_errors: bool = False,
        before_id: int | None = None,
    ) -> list[dict]:
        """Newest first. By default: every error and every real change; reads and dry runs only when asked for."""
        shown = ["status = 'error'"]
        if not only_errors:
            shown.append("(kind = 'write' AND dry_run = 0)")
            if include_reads:
                shown.append("kind = 'read'")
            if include_dry_runs:
                shown.append("(kind = 'write' AND dry_run = 1)")
        where: list[str] = [f"({' OR '.join(shown)})"]
        args: list[Any] = []
        for column, value in (("entity", entity), ("record_id", record_id), ("user", user)):
            if value is not None:
                where.append(f"{column} = ?")
                args.append(value)
        if before_id is not None:
            where.append("id < ?")
            args.append(before_id)
        with self._lock:
            rows = self._db.execute(f"SELECT * FROM log WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"]) if r["detail"] else None} for r in rows]
