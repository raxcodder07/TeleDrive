"""FD-safe SQLite helper with WAL mode, integrity quick_check, and online backups."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator


class DatabaseCorruptionError(RuntimeError):
    """Raised when SQLite PRAGMA quick_check fails (never silently overwritten)."""


def open_tx_conn(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def db_tx(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open SQLite connection, commit/rollback, and ALWAYS close (prevents FD leaks)."""
    conn = open_tx_conn(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def verify_db_integrity(db_path: Path) -> None:
    if not db_path.exists():
        return
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(db_path, timeout=30.0)
        row = conn.execute("PRAGMA quick_check").fetchone()
        result = row[0] if row else "unknown"
    except sqlite3.DatabaseError as exc:
        raise DatabaseCorruptionError(
            f"SQLite database {db_path} cannot be opened ({exc}). "
            "Refusing to overwrite database. Restore from a .bak file or run `teledrive doctor`."
        ) from exc
    finally:
        if conn is not None:
            conn.close()
    if result != "ok":
        raise DatabaseCorruptionError(
            f"SQLite integrity check failed for {db_path}: {result}. "
            "Refusing to overwrite database. Restore from a .bak file or run `teledrive doctor`."
        )


def backup_database(db_path: Path, backup_dir: Path | None = None) -> Path:
    """Create a WAL-safe online backup using SQLite's native backup() API."""
    if not db_path.is_file():
        raise FileNotFoundError(f"Database does not exist: {db_path}")
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest_dir = backup_dir or db_path.parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    tighten_private_perms(dest_dir, is_dir=True)
    dest = dest_dir / f"{db_path.name}.{ts}.bak"
    src_conn = sqlite3.connect(db_path, timeout=30.0)
    dst_conn = sqlite3.connect(dest, timeout=30.0)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    try:
        os.chmod(dest, 0o600)
    except OSError:
        pass
    return dest


def tighten_private_perms(path: Path, is_dir: bool = False) -> None:
    """Apply 0700 (dir) or 0600 (file) safely without ever following symlinks."""
    try:
        st = os.lstat(path)
        if (st.st_mode & 0o170000) == 0o120000:  # S_ISLNK
            return
        os.chmod(path, 0o700 if is_dir else 0o600)
    except OSError:
        pass


def ensure_private_dir(target: Path, stop_at: Path | None = None) -> None:
    """Create target directory and enforce 0700 on target and its TeleDrive-owned parents.

    Stops at `stop_at` (inclusive) so unrelated parent dirs (e.g. ~/.config, ~/.cache, $HOME)
    are NEVER modified. Never follows symlinks.
    """
    target.mkdir(parents=True, exist_ok=True)
    if stop_at is None:
        tighten_private_perms(target, is_dir=True)
        return
    try:
        stop_resolved = stop_at.resolve()
        cur = target
        while True:
            tighten_private_perms(cur, is_dir=True)
            if cur.resolve() == stop_resolved or cur == cur.parent:
                break
            cur = cur.parent
    except OSError:
        tighten_private_perms(target, is_dir=True)
