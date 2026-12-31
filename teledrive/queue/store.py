"""Persistent SQLite queue, topic cache, logical folders, and display overrides."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..core.db import backup_database, db_tx, tighten_private_perms, verify_db_integrity
from ..core.models import QueueJob, utc_now_iso

STATE_SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS topic_cache (
    topic_id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS logical_folders (
    path TEXT PRIMARY KEY,
    topic_id INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS display_overrides (
    file_id TEXT PRIMARY KEY,
    virtual_dir TEXT NOT NULL,
    display_name TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transfer_queue (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    filename TEXT NOT NULL,
    virtual_dir TEXT NOT NULL,
    topic_id INTEGER NOT NULL,
    staging_path TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT,
    upload_marker TEXT,
    state TEXT NOT NULL,                -- queued|uploading|needs_verification|completed|failed|cancelled
    attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at REAL NOT NULL DEFAULT 0,
    last_error TEXT,
    remote_file_id TEXT,
    remote_message_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_queue_state ON transfer_queue(state, next_retry_at);
CREATE INDEX IF NOT EXISTS idx_queue_dir ON transfer_queue(virtual_dir, filename);
CREATE INDEX IF NOT EXISTS idx_queue_sha ON transfer_queue(sha256);

CREATE TABLE IF NOT EXISTS runtime_status (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _row_to_job(row: sqlite3.Row) -> QueueJob:
    return QueueJob(
        id=row["id"],
        kind=row["kind"],
        filename=row["filename"],
        virtual_dir=row["virtual_dir"],
        topic_id=row["topic_id"],
        staging_path=row["staging_path"],
        size_bytes=row["size_bytes"],
        sha256=row["sha256"],
        upload_marker=row["upload_marker"],
        state=row["state"],
        attempts=row["attempts"],
        next_retry_at=row["next_retry_at"],
        last_error=row["last_error"],
        remote_file_id=row["remote_file_id"],
        remote_message_id=row["remote_message_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class StateStore:
    """FD-safe WAL SQLite store for TeleDrive queue and local metadata."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        tighten_private_perms(self.db_path.parent, is_dir=True)
        verify_db_integrity(self.db_path)
        with db_tx(self.db_path) as conn:
            ver = conn.execute("PRAGMA user_version").fetchone()[0]
            if ver and ver < STATE_SCHEMA_VERSION:
                backup_database(self.db_path)
            conn.executescript(SCHEMA)
            conn.execute(f"PRAGMA user_version = {STATE_SCHEMA_VERSION}")
        tighten_private_perms(self.db_path, is_dir=False)

    # ---- Topic cache ----
    def replace_topics(self, topics: List[Dict[str, Any]]) -> None:
        now = utc_now_iso()
        with db_tx(self.db_path) as conn:
            conn.execute("DELETE FROM topic_cache")
            for t in topics:
                conn.execute(
                    "INSERT INTO topic_cache (topic_id, title, updated_at) VALUES (?, ?, ?)",
                    (int(t["id"]), str(t["title"]), now),
                )

    def get_topics(self) -> List[Dict[str, Any]]:
        with db_tx(self.db_path) as conn:
            rows = conn.execute(
                "SELECT topic_id, title, updated_at FROM topic_cache ORDER BY topic_id ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    # ---- Logical folders ----
    def add_logical_folder(self, rel_path: str, topic_id: int) -> None:
        with db_tx(self.db_path) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO logical_folders (path, topic_id, created_at) VALUES (?, ?, ?)",
                (rel_path.strip("/"), int(topic_id), utc_now_iso()),
            )

    def remove_logical_folder(self, rel_path: str) -> bool:
        with db_tx(self.db_path) as conn:
            cur = conn.execute("DELETE FROM logical_folders WHERE path = ?", (rel_path.strip("/"),))
            return cur.rowcount > 0

    def list_logical_folders(self) -> List[Dict[str, Any]]:
        with db_tx(self.db_path) as conn:
            rows = conn.execute(
                "SELECT path, topic_id, created_at FROM logical_folders ORDER BY path ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_logical_folder(self, rel_path: str) -> Optional[Dict[str, Any]]:
        with db_tx(self.db_path) as conn:
            row = conn.execute(
                "SELECT path, topic_id, created_at FROM logical_folders WHERE path = ?",
                (rel_path.strip("/"),),
            ).fetchone()
            return dict(row) if row else None

    # ---- Display overrides (catalogue-level rename / move) ----
    def set_display_override(self, file_id: str, virtual_dir: str, display_name: str) -> None:
        with db_tx(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO display_overrides (file_id, virtual_dir, display_name, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(file_id) DO UPDATE SET
                    virtual_dir = excluded.virtual_dir,
                    display_name = excluded.display_name,
                    updated_at = excluded.updated_at
                """,
                (file_id, virtual_dir.strip("/"), display_name, utc_now_iso()),
            )

    def get_display_overrides(self) -> Dict[str, Dict[str, str]]:
        with db_tx(self.db_path) as conn:
            rows = conn.execute(
                "SELECT file_id, virtual_dir, display_name, updated_at FROM display_overrides"
            ).fetchall()
            return {r["file_id"]: dict(r) for r in rows}

    # ---- Transfer queue ----
    def recover_interrupted_jobs(self) -> int:
        """Move jobs stuck in 'uploading' to 'needs_verification' (crash-safe duplicate guard!).

        On startup, the uploader verifies against Telegram whether the upload_marker
        already landed BEFORE ever re-sending bytes.
        """
        now = utc_now_iso()
        with db_tx(self.db_path) as conn:
            cur = conn.execute(
                """
                UPDATE transfer_queue
                SET state = 'needs_verification', next_retry_at = 0, updated_at = ?
                WHERE state = 'uploading'
                """,
                (now,),
            )
            return cur.rowcount

    def enqueue_job(
        self,
        job_id: str,
        kind: str,
        filename: str,
        virtual_dir: str,
        topic_id: int,
        staging_path: Optional[str],
        size_bytes: int,
        sha256: Optional[str] = None,
        upload_marker: Optional[str] = None,
    ) -> QueueJob:
        now = utc_now_iso()
        marker = upload_marker or (
            f"[teledrive:{job_id} | sha256:{sha256[:16]}]" if (sha256 and kind == "upload") else None
        )
        with db_tx(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO transfer_queue (
                    id, kind, filename, virtual_dir, topic_id, staging_path,
                    size_bytes, sha256, upload_marker, state, attempts, next_retry_at,
                    last_error, remote_file_id, remote_message_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', 0, 0, NULL, NULL, NULL, ?, ?)
                """,
                (
                    job_id, kind, filename, virtual_dir.strip("/"), int(topic_id),
                    staging_path, int(size_bytes), sha256, marker, now, now,
                ),
            )
            row = conn.execute("SELECT * FROM transfer_queue WHERE id = ?", (job_id,)).fetchone()
            return _row_to_job(row)

    def get_job(self, job_id: str) -> Optional[QueueJob]:
        with db_tx(self.db_path) as conn:
            row = conn.execute("SELECT * FROM transfer_queue WHERE id = ?", (job_id,)).fetchone()
            return _row_to_job(row) if row else None

    def next_ready_upload(self) -> Optional[QueueJob]:
        now_ts = time.time()
        with db_tx(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT * FROM transfer_queue
                WHERE kind = 'upload' AND state IN ('needs_verification', 'queued') AND next_retry_at <= ?
                ORDER BY CASE state WHEN 'needs_verification' THEN 0 ELSE 1 END, created_at ASC
                LIMIT 1
                """,
                (now_ts,),
            ).fetchone()
            return _row_to_job(row) if row else None

    def update_job(self, job_id: str, **fields: Any) -> None:
        allowed = {
            "filename", "virtual_dir", "topic_id", "staging_path", "size_bytes",
            "sha256", "upload_marker", "state", "attempts", "next_retry_at",
            "last_error", "remote_file_id", "remote_message_id",
        }
        clean = {k: v for k, v in fields.items() if k in allowed}
        if not clean:
            return
        clean["updated_at"] = utc_now_iso()
        sets = ", ".join(f"{k} = ?" for k in clean)
        params = list(clean.values()) + [job_id]
        with db_tx(self.db_path) as conn:
            conn.execute(f"UPDATE transfer_queue SET {sets} WHERE id = ?", params)

    def list_jobs(self, states: Optional[List[str]] = None, limit: int = 100) -> List[QueueJob]:
        with db_tx(self.db_path) as conn:
            if states:
                ph = ",".join("?" for _ in states)
                rows = conn.execute(
                    f"SELECT * FROM transfer_queue WHERE state IN ({ph}) ORDER BY updated_at DESC LIMIT ?",
                    (*states, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM transfer_queue ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [_row_to_job(r) for r in rows]

    def active_or_pending_uploads(self) -> List[QueueJob]:
        return self.list_jobs(states=["queued", "uploading", "needs_verification", "failed"], limit=500)

    def find_pending_upload(self, virtual_dir: str, filename: str) -> Optional[QueueJob]:
        with db_tx(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT * FROM transfer_queue
                WHERE kind = 'upload' AND virtual_dir = ? AND filename = ?
                  AND state IN ('queued', 'uploading', 'needs_verification', 'failed')
                ORDER BY updated_at DESC LIMIT 1
                """,
                (virtual_dir.strip("/"), filename),
            ).fetchone()
            return _row_to_job(row) if row else None

    def retry_failed(self, job_id: Optional[str] = None) -> int:
        now = utc_now_iso()
        with db_tx(self.db_path) as conn:
            if job_id:
                cur = conn.execute(
                    "UPDATE transfer_queue SET state = 'needs_verification', next_retry_at = 0, updated_at = ? "
                    "WHERE id = ? AND state = 'failed'",
                    (now, job_id),
                )
            else:
                cur = conn.execute(
                    "UPDATE transfer_queue SET state = 'needs_verification', next_retry_at = 0, updated_at = ? "
                    "WHERE state = 'failed'",
                    (now,),
                )
            return cur.rowcount

    def queue_counts(self) -> Dict[str, int]:
        counts = {"queued": 0, "uploading": 0, "needs_verification": 0, "completed": 0, "failed": 0}
        with db_tx(self.db_path) as conn:
            for row in conn.execute("SELECT state, COUNT(*) AS cnt FROM transfer_queue GROUP BY state"):
                counts[row["state"]] = row["cnt"]
        return counts

    # ---- Runtime status ----
    def set_status(self, key: str, value: Any) -> None:
        with db_tx(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO runtime_status (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, str(value), utc_now_iso()),
            )

    def get_all_status(self) -> Dict[str, Any]:
        with db_tx(self.db_path) as conn:
            rows = conn.execute("SELECT key, value, updated_at FROM runtime_status").fetchall()
            return {r["key"]: {"value": r["value"], "updated_at": r["updated_at"]} for r in rows}
