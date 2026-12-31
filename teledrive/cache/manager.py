"""Configurable LRU cache manager (0600 perms, hardlinks, sole-copy & open-fd protection)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from ..core.catalog import Catalog
from ..core.db import tighten_private_perms
from ..core.models import FileRecord, utc_now_iso
from ..core.paths import human_bytes, sha256_file


class CacheManager:
    def __init__(self, cache_dir: Path, max_bytes: int, catalog: Catalog) -> None:
        self.cache_dir = cache_dir
        self.max_bytes = max_bytes
        self.catalog = catalog
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tighten_private_perms(self.cache_dir, is_dir=True)

    def _entry_path(self, rec: FileRecord) -> Path:
        safe_ext = rec.extension if rec.extension.startswith(".") else (f".{rec.extension}" if rec.extension else "")
        return self.cache_dir / f"{rec.id}{safe_ext}"

    def store(self, rec: FileRecord, source_path: Path) -> Path:
        dest = self._entry_path(rec)
        if dest.exists():
            if rec.sha256 and sha256_file(dest) == rec.sha256:
                self.catalog.update_fields(rec.id, cache_path=str(dest), last_accessed_at=utc_now_iso())
                return dest
            dest.unlink()
        try:
            os.link(source_path, dest)
        except OSError:
            tmp = dest.with_suffix(dest.suffix + ".tmp")
            shutil.copy2(source_path, tmp)
            os.replace(tmp, dest)
        tighten_private_perms(dest, is_dir=False)
        self.catalog.update_fields(rec.id, cache_path=str(dest), last_accessed_at=utc_now_iso())
        return dest

    def get_valid(self, rec: FileRecord, verify: bool = False) -> Optional[Path]:
        """Return valid cache path; if corrupt and remote copy exists, safely quarantine/remove."""
        if not rec.cache_path:
            return None
        p = Path(rec.cache_path)
        if not p.is_file():
            self.catalog.update_fields(rec.id, cache_path=None)
            return None
        if verify and rec.sha256:
            actual = sha256_file(p)
            if actual != rec.sha256:
                if self.can_evict(rec):
                    p.unlink(missing_ok=True)
                    self.catalog.update_fields(rec.id, cache_path=None)
                    self.catalog.log_event(
                        "cache_corrupt_evict", "warning", rec.id,
                        f"expected={rec.sha256} actual={actual}",
                    )
                return None
        self.catalog.update_fields(rec.id, last_accessed_at=utc_now_iso())
        return p

    def inspect(self) -> Dict[str, Any]:
        files: List[Dict[str, Any]] = []
        total_bytes = 0
        tracked_paths: Set[Path] = set()
        for rec in self.catalog.list_files():
            if not rec.cache_path:
                continue
            p = Path(rec.cache_path)
            if p.is_file():
                sz = p.stat().st_size
                total_bytes += sz
                tracked_paths.add(p.resolve())
                files.append({
                    "id": rec.id, "filename": rec.filename, "folder": rec.folder,
                    "path": str(p), "size_bytes": sz, "size_human": human_bytes(sz),
                    "remote_available": rec.remote_available, "last_accessed_at": rec.last_accessed_at,
                })
        orphans: List[Dict[str, Any]] = []
        orphan_bytes = 0
        for p in sorted(self.cache_dir.iterdir()):
            if not p.is_file():
                continue
            if p.resolve() not in tracked_paths:
                sz = p.stat().st_size
                orphan_bytes += sz
                orphans.append({"path": str(p), "size_bytes": sz, "size_human": human_bytes(sz)})
        return {
            "cache_dir": str(self.cache_dir),
            "max_bytes": self.max_bytes,
            "max_human": human_bytes(self.max_bytes),
            "used_bytes": total_bytes + orphan_bytes,
            "used_human": human_bytes(total_bytes + orphan_bytes),
            "tracked_count": len(files),
            "orphan_count": len(orphans),
            "over_limit": (total_bytes + orphan_bytes) > self.max_bytes,
            "entries": files,
            "orphans": orphans,
        }

    def can_evict(self, rec: FileRecord) -> bool:
        """Never evict the only remaining copy of a file."""
        if rec.remote_available and rec.remote_message_id is not None:
            return True
        if rec.downloaded_path and Path(rec.downloaded_path).is_file():
            if rec.cache_path and Path(rec.downloaded_path).resolve() != Path(rec.cache_path).resolve():
                return True
        if rec.local_source_path and Path(rec.local_source_path).is_file():
            if rec.cache_path and Path(rec.local_source_path).resolve() != Path(rec.cache_path).resolve():
                return True
        return False

    def evict_file(self, file_id: str, dry_run: bool = False, pinned_ids: Optional[Set[str]] = None) -> Dict[str, Any]:
        rec = self.catalog.get_file(file_id)
        if not rec:
            raise KeyError(f"File not found in catalog: {file_id}")
        if pinned_ids and rec.id in pinned_ids:
            raise RuntimeError(f"Refusing to evict currently open file {rec.id} ({rec.filename}).")
        if not rec.cache_path:
            return {"id": rec.id, "evicted": False, "reason": "not cached"}
        p = Path(rec.cache_path)
        if not p.exists():
            if not dry_run:
                self.catalog.update_fields(rec.id, cache_path=None)
            return {"id": rec.id, "evicted": False, "reason": "cache file already absent"}
        if not self.can_evict(rec):
            raise RuntimeError(
                f"Refusing to delete cached file {rec.id} ({rec.filename}): sole remaining copy."
            )
        sz = p.stat().st_size
        if not dry_run:
            p.unlink()
            self.catalog.update_fields(rec.id, cache_path=None)
            self.catalog.log_event("cache_evict", "ok", rec.id, f"freed {sz} B")
        return {"id": rec.id, "filename": rec.filename, "evicted": True, "freed_bytes": sz, "dry_run": dry_run}

    def clean(
        self,
        target_bytes: Optional[int] = None,
        dry_run: bool = True,
        pinned_ids: Optional[Set[str]] = None,
    ) -> Dict[str, Any]:
        limit = self.max_bytes if target_bytes is None else max(0, target_bytes)
        info = self.inspect()
        current = int(info["used_bytes"])
        planned: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []
        freed = 0
        pinned = pinned_ids or set()

        if current <= limit:
            return {
                "dry_run": dry_run, "current_bytes": current, "target_bytes": limit,
                "freed_bytes": 0, "evicted": [], "skipped_sole_copy": [], "skipped_open": [],
            }

        skipped_open: List[Dict[str, Any]] = []
        candidates = sorted(
            [r for r in self.catalog.list_files() if r.cache_path and Path(r.cache_path).is_file()],
            key=lambda r: r.last_accessed_at or r.uploaded_at or "",
        )
        for rec in candidates:
            if current - freed <= limit:
                break
            if rec.id in pinned:
                skipped_open.append({"id": rec.id, "filename": rec.filename, "reason": "open reader"})
                continue
            if not self.can_evict(rec):
                skipped.append({"id": rec.id, "filename": rec.filename, "reason": "sole remaining copy"})
                continue
            p = Path(rec.cache_path)  # type: ignore[arg-type]
            sz = p.stat().st_size
            if not dry_run:
                p.unlink()
                self.catalog.update_fields(rec.id, cache_path=None)
                self.catalog.log_event("cache_clean", "ok", rec.id, f"freed {sz} B")
            freed += sz
            planned.append({"id": rec.id, "filename": rec.filename, "freed_bytes": sz})

        return {
            "dry_run": dry_run, "current_bytes": current, "target_bytes": limit,
            "freed_bytes": freed, "remaining_bytes": current - freed,
            "evicted": planned, "skipped_sole_copy": skipped, "skipped_open": skipped_open,
        }
