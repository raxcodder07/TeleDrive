"""Decoupled TeleDriveService orchestrator (zero FUSE dependency)."""

from __future__ import annotations

import os
import shutil
import socket
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..backends.base import StorageBackend
from ..backends.telegram_tdln import TelegramTdlnBackend
from ..config.settings import TeleDriveConfig
from ..core.models import QueueJob, VirtualEntry, utc_now_iso
from ..core.paths import sanitize_filename, sanitize_topic_dirname, sha256_file
from ..notifications.desktop import Notifier
from ..queue.store import StateStore
from ..sync.worker import TransferWorkers


def _parse_iso_ts(raw: Optional[str]) -> float:
    if not raw:
        return time.time()
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return time.time()


class TeleDriveService:
    """High-level virtual cloud drive engine usable by FUSE, CLI, or other Python tools."""

    def __init__(self, config: TeleDriveConfig, backend: Optional[StorageBackend] = None) -> None:
        self.config = config
        self.config.ensure_dirs()
        self.notifier = Notifier(enabled=self.config.notifications_enabled)
        self.state = StateStore(self.config.state_db)
        self.backend: Any = backend if backend is not None else TelegramTdlnBackend(config)
        self.logger = self.backend.logger

        self._lock = threading.RLock()
        self._open_file_refs: Dict[str, int] = {}
        self._active_downloads: Dict[str, str] = {}
        self._topic_refresh_ts = 0.0
        self._topics_mem: List[Dict[str, Any]] = []
        self._dir_cache_ts = 0.0
        self._dir_cache_snapshot: Optional[Tuple[List[Any], List[Dict[str, Any]], Dict[str, Dict[str, str]], List[QueueJob]]] = None
        self._last_online: Optional[bool] = None

        if not self.state.get_topics() and self.config.topic_map:
            seeded = [{"id": int(tid), "title": name} for name, tid in sorted(self.config.topic_map.items(), key=lambda x: x[1])]
            self.state.replace_topics(seeded)

        self.workers = TransferWorkers(
            config=self.config,
            backend=self.backend,
            state=self.state,
            notifier=self.notifier,
            logger=self.logger,
            is_online=self.is_online,
            discover_topics=self.discover_topics,
            on_change=self.invalidate_dir_cache,
            enforce_cache_limit=self.enforce_cache_limit,
        )

    def invalidate_dir_cache(self) -> None:
        with self._lock:
            self._dir_cache_snapshot = None
            self._dir_cache_ts = 0.0

    def _get_snapshot(self) -> Tuple[List[Any], List[Dict[str, Any]], Dict[str, Dict[str, str]], List[QueueJob]]:
        now = time.monotonic()
        with self._lock:
            if self._dir_cache_snapshot is not None and (now - self._dir_cache_ts) < 1.0:
                return self._dir_cache_snapshot
        files = self.backend.list_files()
        logical = self.state.list_logical_folders()
        overrides = self.state.get_display_overrides()
        pending = self.state.active_or_pending_uploads()
        snap = (files, logical, overrides, pending)
        with self._lock:
            self._dir_cache_snapshot = snap
            self._dir_cache_ts = now
        return snap

    def is_online(self) -> bool:
        try:
            with socket.create_connection(
                (self.config.connectivity_host, self.config.connectivity_port),
                timeout=self.config.connectivity_timeout_seconds,
            ):
                online = True
        except OSError:
            online = False
        if self._last_online is not None and self._last_online != online:
            if online:
                self.notifier.send("TeleDrive Online", "Connection restored. Resuming pending transfers.")
                self.workers.wake_uploader()
            else:
                self.notifier.send("TeleDrive Offline", "Using local cache. New uploads will be queued.")
        self._last_online = online
        self.state.set_status("online", "true" if online else "false")
        return online

    def discover_topics(self, force: bool = False) -> List[Dict[str, Any]]:
        now = time.time()
        with self._lock:
            if self._topics_mem and not force and (now - self._topic_refresh_ts) < self.config.topic_refresh_ttl_seconds:
                return list(self._topics_mem)
        cached = self.state.get_topics()
        if cached and not force and (now - self._topic_refresh_ts) < self.config.topic_refresh_ttl_seconds:
            with self._lock:
                self._topics_mem = list(cached)
            return cached
        if not self.is_online():
            self._topic_refresh_ts = now - self.config.topic_refresh_ttl_seconds + 15.0
            with self._lock:
                self._topics_mem = list(cached)
            return cached

        target_chat = str(self.config.target_chat or "")
        if not target_chat:
            return cached
        try:
            chats = self.backend.list_chats(max_count=200)
            matched = next((ch for ch in chats if str(ch.get("target")) == target_chat), None)
            if matched and isinstance(matched.get("topics"), list) and matched["topics"]:
                topics = [
                    {"id": int(t["id"]), "title": sanitize_topic_dirname(str(t.get("title") or f"Topic_{t['id']}"), int(t["id"]))}
                    for t in matched["topics"]
                    if isinstance(t, dict) and isinstance(t.get("id"), int)
                ]
                topics.sort(key=lambda x: x["id"])
                self.state.replace_topics(topics)
                self._topic_refresh_ts = now
                fresh = self.state.get_topics()
                with self._lock:
                    self._topics_mem = list(fresh)
                return fresh
        except Exception as exc:
            self.logger.warning("Topic discovery failed (using cached topics): %s", exc)
        return cached

    def topic_title_to_id(self) -> Dict[str, int]:
        return {t["title"]: int(t["topic_id"]) for t in self.discover_topics()}

    def resolve_topic_for_dir(self, virtual_dir: str) -> int:
        clean = virtual_dir.strip("/")
        if not clean:
            return int(self.config.default_topic_id)
        top = clean.split("/", 1)[0]
        tmap = self.topic_title_to_id()
        if top in tmap:
            return tmap[top]
        for title, tid in tmap.items():
            if title.lower() == top.lower():
                return tid
        lf = self.state.get_logical_folder(clean) or self.state.get_logical_folder(top)
        if lf:
            return int(lf["topic_id"])
        return int(self.config.default_topic_id)

    def _record_virtual_location(
        self, rec: Any, overrides: Dict[str, Dict[str, str]], id_to_title: Dict[int, str]
    ) -> Tuple[str, str]:
        ov = overrides.get(rec.id)
        if ov:
            return ov["virtual_dir"].strip("/"), sanitize_filename(ov["display_name"])
        vdir = id_to_title.get(rec.remote_topic_id or -1) or rec.folder.strip("/") or "General"
        return vdir, sanitize_filename(rec.filename)

    def list_dir(self, virtual_path: str) -> List[VirtualEntry]:
        clean = virtual_path.strip("/")
        topics = self.discover_topics()
        id_to_title = {int(t["topic_id"]): t["title"] for t in topics}
        title_to_id = {t["title"]: int(t["topic_id"]) for t in topics}
        all_files, logical, overrides, pending_jobs = self._get_snapshot()
        logical_set = {lf["path"] for lf in logical}
        entries: Dict[str, VirtualEntry] = {}

        if clean == "":
            for t in topics:
                entries[t["title"]] = VirtualEntry(
                    name=t["title"], virtual_dir="", is_dir=True, size_bytes=0,
                    mtime=_parse_iso_ts(t.get("updated_at")), source="topic", topic_id=int(t["topic_id"]),
                )
            for lf in logical:
                if "/" not in lf["path"] and lf["path"] not in entries:
                    entries[lf["path"]] = VirtualEntry(
                        name=lf["path"], virtual_dir="", is_dir=True, size_bytes=0,
                        mtime=_parse_iso_ts(lf.get("created_at")), source="logical_folder", topic_id=int(lf["topic_id"]),
                    )
            return sorted(entries.values(), key=lambda e: e.name.lower())

        top = clean.split("/", 1)[0]
        if not ((top in title_to_id and "/" not in clean) or (clean in logical_set)):
            raise FileNotFoundError(f"Directory not found: /{clean}")

        prefix = f"{clean}/"
        for lf in logical:
            p = lf["path"]
            if p.startswith(prefix):
                child = p[len(prefix):].split("/", 1)[0]
                if child and child not in entries:
                    entries[child] = VirtualEntry(
                        name=child, virtual_dir=clean, is_dir=True, size_bytes=0,
                        mtime=_parse_iso_ts(lf.get("created_at")), source="logical_folder", topic_id=int(lf["topic_id"]),
                    )

        for rec in all_files:
            vdir, dname = self._record_virtual_location(rec, overrides, id_to_title)
            if vdir != clean:
                continue
            display = dname
            if display in entries:
                p = Path(dname)
                display = f"{p.stem}.{rec.id[:6]}{p.suffix}"
            cached_ok = bool(rec.cache_path and Path(rec.cache_path).is_file())
            entries[display] = VirtualEntry(
                name=display, virtual_dir=clean, is_dir=False, size_bytes=int(rec.size_bytes),
                mtime=_parse_iso_ts(rec.uploaded_at), source="cached" if cached_ok else "remote",
                file_id=rec.id, topic_id=rec.remote_topic_id,
                local_path=rec.cache_path if cached_ok else None, remote_message_id=rec.remote_message_id,
            )

        for job in pending_jobs:
            if job.virtual_dir != clean:
                continue
            if job.staging_path and Path(job.staging_path).is_file():
                sz = Path(job.staging_path).stat().st_size
                mt = Path(job.staging_path).stat().st_mtime
            else:
                sz = job.size_bytes
                mt = _parse_iso_ts(job.updated_at)
            entries[job.filename] = VirtualEntry(
                name=job.filename, virtual_dir=clean, is_dir=False, size_bytes=sz,
                mtime=mt, source=job.state, job_id=job.id, topic_id=job.topic_id, local_path=job.staging_path,
            )

        return sorted(entries.values(), key=lambda e: (not e.is_dir, e.name.lower()))

    def lookup(self, virtual_path: str) -> Optional[VirtualEntry]:
        clean = virtual_path.strip("/")
        if clean == "":
            return VirtualEntry(name="", virtual_dir="", is_dir=True, size_bytes=0, mtime=time.time(), source="topic")
        parent = "/".join(clean.split("/")[:-1])
        name = clean.split("/")[-1]
        try:
            for e in self.list_dir(parent):
                if e.name == name:
                    return e
        except FileNotFoundError:
            return None
        return None

    def create_folder(self, virtual_path: str) -> None:
        clean = virtual_path.strip("/")
        if not clean:
            raise FileExistsError("Root exists")
        parts = [sanitize_filename(p, fallback="") for p in clean.split("/") if p]
        if any(not p for p in parts):
            raise ValueError("Invalid folder name")
        safe_clean = "/".join(parts)
        if self.lookup(safe_clean):
            raise FileExistsError(f"Already exists: /{safe_clean}")
        topic_id = self.resolve_topic_for_dir(safe_clean)
        self.state.add_logical_folder(safe_clean, topic_id)
        self.invalidate_dir_cache()

    def remove_folder(self, virtual_path: str) -> None:
        clean = virtual_path.strip("/")
        if clean in self.topic_title_to_id():
            raise PermissionError("Refusing to remove Telegram topic directory.")
        if not self.state.get_logical_folder(clean):
            raise FileNotFoundError(f"Folder not found: /{clean}")
        if self.list_dir(clean):
            raise OSError(39, f"Directory not empty: /{clean}")
        self.state.remove_logical_folder(clean)
        self.invalidate_dir_cache()

    def allocate_staging_path(self, job_id: Optional[str] = None) -> Tuple[str, Path]:
        jid = job_id or uuid.uuid4().hex[:12]
        self.config.staging_path.mkdir(parents=True, exist_ok=True)
        return jid, self.config.staging_path / f"{jid}.part"

    def enqueue_upload(self, job_id: str, staging_path: Path, virtual_dir: str, filename: str) -> QueueJob:
        if not staging_path.is_file():
            raise FileNotFoundError(f"Staging file missing: {staging_path}")
        size = staging_path.stat().st_size
        if size == 0:
            raise ValueError("Refusing to upload 0-byte file.")
        safe_name = sanitize_filename(filename)
        digest = sha256_file(staging_path)
        topic_id = self.resolve_topic_for_dir(virtual_dir)
        job = self.state.enqueue_job(
            job_id=job_id, kind="upload", filename=safe_name, virtual_dir=virtual_dir,
            topic_id=topic_id, staging_path=str(staging_path), size_bytes=size, sha256=digest,
        )
        self.invalidate_dir_cache()
        self.workers.wake_uploader()
        return job

    def start_worker(self) -> None:
        self.workers.start()

    def stop_worker(self, timeout: float = 5.0) -> None:
        self.workers.stop(timeout=timeout)

    def process_one_now(self) -> bool:
        job = self.state.next_ready_upload()
        if not job:
            return False
        self.workers.process_upload_job(job)
        return True

    def refresh_remote(self, limit: int = 30, force_topics: bool = True) -> Dict[str, Any]:
        return self.workers.refresh_remote(limit=limit, force_topics=force_topics)

    def acquire_reader(self, file_id: str) -> None:
        with self._lock:
            self._open_file_refs[file_id] = self._open_file_refs.get(file_id, 0) + 1

    def release_reader(self, file_id: str) -> None:
        with self._lock:
            cur = self._open_file_refs.get(file_id, 0)
            if cur <= 1:
                self._open_file_refs.pop(file_id, None)
            else:
                self._open_file_refs[file_id] = cur - 1

    def pinned_reader_ids(self) -> set[str]:
        with self._lock:
            return set(self._open_file_refs.keys())

    def ensure_local_copy(self, file_id: str) -> Path:
        rec = self.backend.metadata(file_id)
        if not rec:
            raise FileNotFoundError(f"Unknown file_id: {file_id}")
        verify_cache = self.config.verify_cache_on_open and rec.size_bytes <= self.config.verify_cache_max_bytes
        cached = self.backend.cache.get_valid(rec, verify=verify_cache)
        if cached:
            return cached
        if not self.is_online():
            raise ConnectionError(f"Offline: '{rec.filename}' is not cached locally.")
        self._active_downloads[file_id] = rec.filename
        self.state.set_status("active_downloads", str(len(self._active_downloads)))
        try:
            res = self.backend.download(rec.id, use_cache=True, verify=True)
            refreshed = self.backend.metadata(rec.id)
            if refreshed and refreshed.cache_path and Path(refreshed.cache_path).is_file():
                self.enforce_cache_limit()
                return Path(refreshed.cache_path)
            return Path(res["path"])
        finally:
            self._active_downloads.pop(file_id, None)
            self.state.set_status("active_downloads", str(len(self._active_downloads)))

    def enforce_cache_limit(self) -> None:
        self.backend.cache.clean(
            target_bytes=self.config.cache_max_bytes,
            dry_run=False,
            pinned_ids=self.pinned_reader_ids(),
        )

    def rename_entry(self, old_path: str, new_path: str) -> None:
        old_clean = old_path.strip("/")
        new_clean = new_path.strip("/")
        new_dir = "/".join(new_clean.split("/")[:-1])
        new_name = sanitize_filename(new_clean.split("/")[-1])
        entry = self.lookup(old_clean)
        if not entry:
            raise FileNotFoundError(f"Not found: /{old_clean}")
        if entry.is_dir:
            raise PermissionError("Renaming directories is not supported.")
        if entry.job_id:
            if entry.source == "uploading":
                raise OSError(26, "Cannot rename file while upload is actively in progress.")
            self.state.update_job(entry.job_id, virtual_dir=new_dir, filename=new_name)
            self.invalidate_dir_cache()
            return
        if entry.file_id:
            self.state.set_display_override(entry.file_id, new_dir, new_name)
            self.invalidate_dir_cache()
            return
        raise PermissionError("Cannot rename entry.")

    def cleanup_stale_temp(self) -> Dict[str, Any]:
        """Remove abandoned download staging dirs older than stale_temp_ttl_hours."""
        cutoff = time.time() - (self.config.stale_temp_ttl_hours * 3600)
        removed = 0
        if not self.config.staging_path.exists():
            return {"removed": 0}
        for p in self.config.staging_path.iterdir():
            if p.is_dir() and p.name.startswith("dl_"):
                if p.stat().st_mtime < cutoff:
                    shutil.rmtree(p, ignore_errors=True)
                    removed += 1
        return {"removed": removed}

    @staticmethod
    def _dir_bytes(path: Path) -> Tuple[int, int]:
        total = 0
        count = 0
        if not path.exists():
            return 0, 0
        for p in path.rglob("*"):
            if p.is_file():
                try:
                    total += p.stat().st_size
                    count += 1
                except OSError:
                    pass
        return total, count

    def get_status(self) -> Dict[str, Any]:
        cache_info = self.backend.cache_status()
        counts = self.state.queue_counts()
        mounted = False
        mp = str(self.config.mount_path.resolve())
        try:
            with open("/proc/mounts", "r", encoding="utf-8") as fh:
                for line in fh:
                    parts = line.split(" ")
                    if len(parts) >= 2 and parts[1] == mp:
                        mounted = True
                        break
        except OSError:
            pass
        return {
            "profile": self.config.profile,
            "mountpoint": mp,
            "mounted": mounted,
            "online": self.is_online(),
            "topics": self.state.get_topics(),
            "queue_counts": counts,
            "active_downloads": list(self._active_downloads.values()),
            "cache": cache_info,
            "runtime": self.state.get_all_status(),
            "allow_remote_delete": False,
        }

    def get_storage_report(self) -> Dict[str, Any]:
        st = self.get_status()
        staging_bytes, staging_files = self._dir_bytes(self.config.staging_path)
        all_files = self.backend.list_files()
        verified_remote = sum(1 for r in all_files if r.remote_available and r.remote_message_id is not None)
        du_stat = os.statvfs(self.config.staging_path)
        seen = set()
        unique_used = 0
        for d in (self.config.cache_path, self.config.staging_path, self.config.state_path):
            if not d.exists():
                continue
            for p in d.rglob("*"):
                if p.is_file():
                    try:
                        fst = p.stat()
                        k = (fst.st_dev, fst.st_ino)
                        if k not in seen:
                            seen.add(k)
                            unique_used += fst.st_size
                    except OSError:
                        pass
        return {
            "profile": self.config.profile,
            "mountpoint": st["mountpoint"],
            "mounted": st["mounted"],
            "telegram_destination": {
                "title": self.config.target_chat_title,
                "chat_id": self.config.target_chat,
                "topics": st["topics"],
            },
            "paths": {
                "staging_dir": str(self.config.staging_path),
                "cache_dir": str(self.config.cache_path),
                "state_dir": str(self.config.state_path),
                "log_file": str(self.config.log_file),
            },
            "cache": st["cache"],
            "staging": {"used_bytes": staging_bytes, "file_count": staging_files},
            "queue": st["queue_counts"],
            "catalog": {"total_files": len(all_files), "remotely_verified_files": verified_remote},
            "disk": {
                "teledrive_unique_used_bytes": unique_used,
                "partition_free_bytes": du_stat.f_bavail * du_stat.f_frsize,
                "partition_total_bytes": du_stat.f_blocks * du_stat.f_frsize,
            },
        }

    def inspect_file(self, identifier: str) -> Dict[str, Any]:
        rec = self.backend.metadata(identifier)
        job = self.state.get_job(identifier)
        if not rec and not job:
            for r in self.backend.list_files():
                if r.filename == identifier:
                    rec = r
                    break
            if not rec:
                for j in self.state.list_jobs(limit=200):
                    if j.filename == identifier:
                        job = j
                        break
        if not rec and not job:
            raise FileNotFoundError(f"No file or job found matching '{identifier}'")
        topics = self.discover_topics()
        id_to_title = {int(t["topic_id"]): t["title"] for t in topics}
        overrides = self.state.get_display_overrides()
        if rec:
            if not job:
                job = next((j for j in self.state.list_jobs(limit=200) if j.remote_file_id == rec.id), None)
            vdir, dname = self._record_virtual_location(rec, overrides, id_to_title)
            cache_exists = bool(rec.cache_path and Path(rec.cache_path).is_file())
            staging_exists = bool(job and job.staging_path and Path(job.staging_path).is_file())
            return {
                "file_id": rec.id, "display_filename": dname, "original_filename": rec.filename,
                "virtual_dir": vdir, "telegram_topic_id": rec.remote_topic_id,
                "telegram_topic": id_to_title.get(rec.remote_topic_id or -1, rec.folder),
                "remote_message_id": rec.remote_message_id,
                "remote_verified": bool(rec.remote_available and rec.remote_message_id is not None),
                "sha256": rec.sha256 or "(pending first download)",
                "size_bytes": int(rec.size_bytes), "size_known": int(rec.size_bytes) > 0,
                "staging_path": job.staging_path if staging_exists else None,
                "cache_path": rec.cache_path if cache_exists else None,
                "cached": cache_exists, "upload_status": job.state if job else "remote",
                "queue_job_id": job.id if job else None, "upload_marker": job.upload_marker if job else None,
                "last_error": job.last_error if job else None,
            }
        assert job is not None
        staging_exists = bool(job.staging_path and Path(job.staging_path).is_file())
        return {
            "file_id": job.remote_file_id, "display_filename": job.filename,
            "original_filename": job.filename, "virtual_dir": job.virtual_dir,
            "telegram_topic_id": job.topic_id,
            "telegram_topic": id_to_title.get(job.topic_id, f"topic_{job.topic_id}"),
            "remote_message_id": job.remote_message_id, "remote_verified": False,
            "sha256": job.sha256 or "(pending)", "size_bytes": int(job.size_bytes),
            "size_known": int(job.size_bytes) > 0,
            "staging_path": job.staging_path if staging_exists else None,
            "cache_path": None, "cached": False, "upload_status": job.state,
            "queue_job_id": job.id, "upload_marker": job.upload_marker, "last_error": job.last_error,
        }
