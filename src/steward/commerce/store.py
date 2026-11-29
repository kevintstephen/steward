"""Saved state for services that must outlast a session: the spending ledger and the policy.

A `StateStore` keeps one JSON document per service name. `SqliteStore` writes them to a
SQLite file, so a restarted assistant picks up the same budgets, spending and rule history.
`MemoryStore` is the same thing in memory, for tests. Episodes in the sandbox use neither:
their state lives on the world and is graded from the snapshot.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Protocol


class StateStore(Protocol):
    def get(self, name: str) -> dict[str, Any] | None: ...

    def put(self, name: str, state: dict[str, Any]) -> None: ...


class MemoryStore:
    def __init__(self) -> None:
        self.docs: dict[str, str] = {}

    def get(self, name: str) -> dict[str, Any] | None:
        raw = self.docs.get(name)
        return None if raw is None else json.loads(raw)

    def put(self, name: str, state: dict[str, Any]) -> None:
        self.docs[name] = json.dumps(state)


class SqliteStore:
    """One row per service name. Each `put` is its own transaction."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._run("CREATE TABLE IF NOT EXISTS state (name TEXT PRIMARY KEY, doc TEXT NOT NULL)")

    def _run(self, sql: str, params: tuple[Any, ...] = ()) -> tuple[Any, ...] | None:
        db = sqlite3.connect(self.path)
        try:
            with db:  # commits, or rolls back on error
                return db.execute(sql, params).fetchone()
        finally:
            db.close()

    def get(self, name: str) -> dict[str, Any] | None:
        row = self._run("SELECT doc FROM state WHERE name = ?", (name,))
        return None if row is None else json.loads(row[0])

    def put(self, name: str, state: dict[str, Any]) -> None:
        self._run(
            "INSERT INTO state (name, doc) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET doc = excluded.doc",
            (name, json.dumps(state)),
        )
