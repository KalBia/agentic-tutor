"""Durable session state of the Nadzorca (Report B, 9.1 and 10.2).

Only the Nadzorca reads and changes the state of its session. The file is separate from
BWB, which belongs to a subject and has the Reviewer as its only writer.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

FILE_NAME = "_sessions.sqlite"
"""Name in the data directory. The file of a subject never starts with an underscore."""

logger = logging.getLogger(__name__)


class SessionStore:
    """The last snapshot of every session, as text.

    The snapshots are kept in memory as well, and a restarted actor gets that copy. A failed
    write to the file must neither end the session nor bring back an older snapshot later: a
    session closed in between would be open again.
    """

    def __init__(self, path: Path | str = ":memory:") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._snapshots: dict[str, str] = {}
        # Writes happen on the event loop: a locked file must not stop all the agents for long.
        self._conn = sqlite3.connect(str(path), timeout=0.2, check_same_thread=False)
        with self._conn:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS sessions (session_id TEXT PRIMARY KEY, snapshot TEXT NOT NULL, "
                "updated_at TEXT NOT NULL DEFAULT (datetime('now')))"
            )

    def save(self, session_id: str, snapshot: str) -> None:
        self._snapshots[session_id] = snapshot
        try:
            with self._conn:
                self._conn.execute(
                    "INSERT INTO sessions(session_id, snapshot) VALUES (?, ?) ON CONFLICT(session_id) "
                    "DO UPDATE SET snapshot = excluded.snapshot, updated_at = datetime('now')",
                    (session_id, snapshot),
                )
        except sqlite3.Error as error:
            logger.warning("Session %s could not be saved: %s", session_id, type(error).__name__)

    def load(self, session_id: str) -> str | None:
        if session_id in self._snapshots:
            return self._snapshots[session_id]
        row = self._conn.execute(
            "SELECT snapshot FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        return row[0] if row else None

    def discard(self, session_id: str) -> None:
        """Forget a session, so that a new one may use its id."""
        self._snapshots.pop(session_id, None)
        with self._conn:
            self._conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))

    def close(self) -> None:
        self._conn.close()
