"""SQLite file catalog (FD-safe, WAL mode, integrity-checked, schema-versioned)."""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .db import backup_database, db_tx, tighten_private_perms, verify_db_integrity
from .models import FileRecord, utc_now_iso

CATALOG_SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    extension TEXT NOT NULL,
    folder TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    uploaded_at TEXT NOT NULL,
    backend TEXT NOT NULL,
    remote_chat TEXT NOT NULL,
    remote_topic_id INTEGER,
    remote_message_id INTEGER,
    remote_available INTEGER NOT NULL DEFAULT 1,
    local_source_path TEXT,
    cache_path TEXT,
    downloaded_path TEXT,
    caption TEXT,
    last_accessed_at TEXT,
    verified_at TEXT,
    notes TEXT
);

CREATE INDEX IF NOT EXISTS idx_files_folder ON files(folder);
CREATE INDEX IF NOT EXISTS idx_files_sha256 ON files(sha256);
CREATE INDEX IF NOT EXISTS idx_files_filename ON files(filename);
CREATE INDEX IF NOT EXISTS idx_files_remote ON files(remote_chat, remote_topic_id, remote_message_id);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    action TEXT NOT NULL,
    file_id TEXT,
    status TEXT NOT NULL,
    details TEXT
);
"""


def _row_to_record(row: sqlite3.Row) -> FileRecord:
    return FileRecord(
        id=row["id"],
        filename=row["filename"],
        extension=row["extension"],
        folder=row["folder"],
        size_bytes=row["size_bytes"],
        sha256=row["sha256"],
        uploaded_at=row["uploaded_at"],
        backend=row["backend"],
        remote_chat=row["remote_chat"],
        remote_topic_id=row["remote_topic_id"],
        remote_message_id=row["remote_message_id"],
        remote_available=bool(row["remote_available"]),
        local_source_path=row["local_source_path"],
        cache_path=row["cache_path"],
        downloaded_path=row["downloaded_path"],
        caption=row["caption"],
        last_accessed_at=row["last_accessed_at"],
        verified_at=row["verified_at"],
        notes=row["notes"],
    )


class Catalog:
    """Persistent SQLite file catalog using guaranteed-close transactions."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        tighten_private_perms(self.db_path.parent, is_dir=True)
        verify_db_integrity(self.db_path)
        self._init_schema()
        tighten_private_perms(self.db_path, is_dir=False)

    def _init_schema(self) -> None:
        with db_tx(self.db_path) as conn:
            ver = conn.execute("PRAGMA user_version").fetchone()[0]
            if ver and ver < CATALOG_SCHEMA_VERSION:
                backup_database(self.db_path)
            conn.executescript(SCHEMA)
            conn.execute(f"PRAGMA user_version = {CATALOG_SCHEMA_VERSION}")

    @staticmethod
    def new_id() -> str:
        return uuid.uuid4().hex[:12]

    def add_file(self, rec: FileRecord) -> FileRecord:
        with db_tx(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO files (
                    id, filename, extension, folder, size_bytes, sha256,
                    uploaded_at, backend, remote_chat, remote_topic_id,
                    remote_message_id, remote_available, local_source_path,
                    cache_path, downloaded_path, caption, last_accessed_at,
                    verified_at, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.id, rec.filename, rec.extension, rec.folder, rec.size_bytes,
                    rec.sha256, rec.uploaded_at, rec.backend, rec.remote_chat,
                    rec.remote_topic_id, rec.remote_message_id,
                    1 if rec.remote_available else 0, rec.local_source_path,
                    rec.cache_path, rec.downloaded_path, rec.caption,
                    rec.last_accessed_at, rec.verified_at, rec.notes,
                ),
            )
            conn.execute(
                "INSERT INTO events (timestamp, action, file_id, status, details) VALUES (?, ?, ?, ?, ?)",
                (utc_now_iso(), "register", rec.id, "ok", f"{rec.folder}/{rec.filename} ({rec.size_bytes} B)"),
            )
        return rec

    def log_event(self, action: str, status: str, file_id: Optional[str] = None, details: str = "") -> None:
        with db_tx(self.db_path) as conn:
            conn.execute(
                "INSERT INTO events (timestamp, action, file_id, status, details) VALUES (?, ?, ?, ?, ?)",
                (utc_now_iso(), action, file_id, status, details),
            )

    def get_file(self, file_id: str) -> Optional[FileRecord]:
        with db_tx(self.db_path) as conn:
            row = conn.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
            if row:
                return _row_to_record(row)
            rows = conn.execute("SELECT * FROM files WHERE id LIKE ?", (f"{file_id}%",)).fetchall()
            if len(rows) == 1:
                return _row_to_record(rows[0])
            return None

    def find_by_remote(self, remote_chat: str, remote_message_id: int) -> Optional[FileRecord]:
        with db_tx(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM files WHERE remote_chat = ? AND remote_message_id = ?",
                (remote_chat, remote_message_id),
            ).fetchone()
            return _row_to_record(row) if row else None

    def find_by_sha256(self, digest: str, remote_chat: Optional[str] = None) -> List[FileRecord]:
        if not digest:
            return []
        with db_tx(self.db_path) as conn:
            if remote_chat:
                rows = conn.execute(
                    "SELECT * FROM files WHERE sha256 = ? AND remote_chat = ? ORDER BY uploaded_at DESC",
                    (digest, remote_chat),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM files WHERE sha256 = ? ORDER BY uploaded_at DESC",
                    (digest,),
                ).fetchall()
            return [_row_to_record(r) for r in rows]

    def list_files(self, folder: Optional[str] = None) -> List[FileRecord]:
        with db_tx(self.db_path) as conn:
            if folder:
                rows = conn.execute(
                    "SELECT * FROM files WHERE folder = ? ORDER BY uploaded_at DESC",
                    (folder,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM files ORDER BY uploaded_at DESC").fetchall()
            return [_row_to_record(r) for r in rows]

    def search(self, query: str, folder: Optional[str] = None) -> List[FileRecord]:
        like = f"%{query}%"
        with db_tx(self.db_path) as conn:
            if folder:
                rows = conn.execute(
                    """
                    SELECT * FROM files
                    WHERE folder = ? AND (
                        filename LIKE ? OR caption LIKE ? OR sha256 LIKE ? OR id LIKE ? OR notes LIKE ?
                    )
                    ORDER BY uploaded_at DESC
                    """,
                    (folder, like, like, like, like, like),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM files
                    WHERE filename LIKE ? OR folder LIKE ? OR caption LIKE ? OR sha256 LIKE ? OR id LIKE ? OR notes LIKE ?
                    ORDER BY uploaded_at DESC
                    """,
                    (like, like, like, like, like, like),
                ).fetchall()
            return [_row_to_record(r) for r in rows]

    def update_fields(self, file_id: str, **fields: Any) -> None:
        allowed = {
            "filename", "folder", "size_bytes", "sha256", "remote_chat",
            "remote_topic_id", "remote_message_id", "remote_available",
            "local_source_path", "cache_path", "downloaded_path", "caption",
            "last_accessed_at", "verified_at", "notes",
        }
        clean = {
            k: (1 if (k == "remote_available" and v) else (0 if k == "remote_available" else v))
            for k, v in fields.items()
            if k in allowed
        }
        if not clean:
            return
        assignments = ", ".join(f"{k} = ?" for k in clean)
        params = list(clean.values()) + [file_id]
        with db_tx(self.db_path) as conn:
            conn.execute(f"UPDATE files SET {assignments} WHERE id = ?", params)

    def recent_events(self, limit: int = 20) -> List[Dict[str, Any]]:
        with db_tx(self.db_path) as conn:
            rows = conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def export_json(self, output_path: Path) -> Path:
        records = [r.to_dict() for r in self.list_files()]
        payload = {
            "schema_version": CATALOG_SCHEMA_VERSION,
            "exported_at": utc_now_iso(),
            "count": len(records),
            "files": records,
        }
        output_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = output_path.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
        tighten_private_perms(tmp, is_dir=False)
        os.replace(tmp, output_path)
        return output_path
