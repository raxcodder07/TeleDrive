"""Background upload worker (crash-safe dedupe) and 20s metadata sync worker."""

from __future__ import annotations

import os
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from ..config.settings import TeleDriveConfig
from ..core.models import FileRecord, QueueJob, utc_now_iso
from ..core.paths import sanitize_filename, sha256_file
from ..notifications.desktop import Notifier
from ..queue.store import StateStore


class TransferWorkers:
    """Manages independent background upload and remote metadata sync threads."""

    def __init__(
        self,
        config: TeleDriveConfig,
        backend: Any,
        state: StateStore,
        notifier: Notifier,
        logger: Any,
        is_online: Callable[[], bool],
        discover_topics: Callable[..., List[Dict[str, Any]]],
        on_change: Callable[[], None],
        enforce_cache_limit: Callable[[], None],
    ) -> None:
        self.config = config
        self.backend = backend
        self.state = state
        self.notifier = notifier
        self.logger = logger
        self.is_online = is_online
        self.discover_topics = discover_topics
        self.on_change = on_change
        self.enforce_cache_limit = enforce_cache_limit

        self._stop_event = threading.Event()
        self._upload_wake = threading.Event()
        self._sync_wake = threading.Event()
        self._upload_thread: Optional[threading.Thread] = None
        self._sync_thread: Optional[threading.Thread] = None

    def wake_uploader(self) -> None:
        self._upload_wake.set()

    def start(self) -> None:
        if self._upload_thread and self._upload_thread.is_alive():
            return
        # ONLY the daemon worker recovers crashed 'uploading' jobs (never read-only CLI!).
        recovered = self.state.recover_interrupted_jobs()
        if recovered:
            self.logger.info("Recovered %d interrupted upload job(s) -> needs_verification", recovered)
        self._stop_event.clear()
        self._upload_thread = threading.Thread(target=self._upload_loop, name="teledrive-uploader", daemon=True)
        self._upload_thread.start()
        if self.config.sync_enabled and (not self._sync_thread or not self._sync_thread.is_alive()):
            self._sync_thread = threading.Thread(target=self._sync_loop, name="teledrive-sync", daemon=True)
            self._sync_thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        self._upload_wake.set()
        self._sync_wake.set()
        if self._upload_thread and self._upload_thread.is_alive():
            self._upload_thread.join(timeout=timeout)
        if self._sync_thread and self._sync_thread.is_alive():
            self._sync_thread.join(timeout=timeout)

    def _upload_loop(self) -> None:
        self.logger.info("Background upload worker started")
        while not self._stop_event.is_set():
            job = self.state.next_ready_upload()
            if not job:
                self._upload_wake.wait(timeout=15.0)
                self._upload_wake.clear()
                continue
            if not self.is_online():
                self._upload_wake.wait(timeout=15.0)
                self._upload_wake.clear()
                continue
            self.process_upload_job(job)
        self.logger.info("Background upload worker stopped")

    def _sync_loop(self) -> None:
        interval = max(15, int(self.config.sync_interval_seconds))
        backoff = interval
        self.logger.info("Background remote sync worker started (interval=%ds)", interval)
        self._sync_wake.wait(timeout=3.0)
        while not self._stop_event.is_set():
            self._sync_wake.clear()
            if not self.is_online():
                self._sync_wake.wait(timeout=interval)
                continue
            try:
                res = self.refresh_remote(limit=self.config.sync_batch_size, force_topics=False)
                self.state.set_status("last_sync_error", "")
                self.state.set_status("last_sync_added", str(res.get("added", 0)))
                self.state.set_status("last_sync_duration_ms", str(res.get("duration_ms", 0)))
                backoff = interval
            except Exception as exc:
                self.state.set_status("last_sync_error", str(exc)[:240])
                self.logger.warning("Background sync failed (retry in %ds): %s", backoff, exc)
                backoff = min(backoff * 2, int(self.config.sync_backoff_max_seconds))
            self._sync_wake.wait(timeout=backoff)
        self.logger.info("Background remote sync worker stopped")

    def _finalize_existing_match(self, job: QueueJob, rec: FileRecord, src: Path, upload_dir: Path, reason: str) -> None:
        if rec.filename != job.filename or rec.folder != job.virtual_dir:
            self.state.set_display_override(rec.id, job.virtual_dir, job.filename)
        try:
            if src.is_file():
                self.backend.cache.store(rec, src)
                self.enforce_cache_limit()
        except Exception as exc:
            self.logger.warning("Cache store skipped for id=%s: %s", rec.id, exc)
        shutil.rmtree(upload_dir, ignore_errors=True)
        try:
            src.unlink(missing_ok=True)
        except OSError:
            pass
        self.state.update_job(
            job.id, state="completed", remote_file_id=rec.id,
            remote_message_id=rec.remote_message_id, sha256=rec.sha256, last_error=None,
        )
        self.on_change()
        self.logger.info("Job=%s finalized without duplicate upload (%s -> id=%s msg=%s)",
                         job.id, reason, rec.id, rec.remote_message_id)

    def _register_recovered_remote_message(self, job: QueueJob, msg_id: int, digest: str) -> FileRecord:
        chat = str(self.config.target_chat or "")
        existing = self.backend.catalog.find_by_remote(chat, msg_id)
        if existing:
            return existing
        safe_name = sanitize_filename(job.filename)
        rec = FileRecord(
            id=job.id,
            filename=safe_name,
            extension=Path(safe_name).suffix.lower(),
            folder=job.virtual_dir,
            size_bytes=job.size_bytes,
            sha256=digest,
            uploaded_at=utc_now_iso(),
            backend=self.config.backend,
            remote_chat=chat,
            remote_topic_id=job.topic_id,
            remote_message_id=msg_id,
            remote_available=True,
            local_source_path=job.staging_path,
            cache_path=None,
            downloaded_path=None,
            caption=f"{safe_name}\n{job.upload_marker or ''}".strip(),
            last_accessed_at=utc_now_iso(),
            verified_at=utc_now_iso(),
            notes="recovered after interrupted local commit (no duplicate uploaded)",
        )
        return self.backend.catalog.add_file(rec)

    def process_upload_job(self, job: QueueJob) -> None:
        if not job.staging_path or not Path(job.staging_path).is_file():
            self.state.update_job(job.id, state="failed", last_error="Staging file missing on disk")
            self.notifier.send("TeleDrive Upload Failed", f"{job.filename}: staging file missing", urgency="critical")
            self.on_change()
            return

        src = Path(job.staging_path)
        digest = job.sha256 or sha256_file(src)
        marker = job.upload_marker or f"[teledrive:{job.id} | sha256:{digest[:16]}]"
        from ..core.db import tighten_private_perms
        upload_dir = self.config.staging_path / f"send_{job.id}"
        upload_dir.mkdir(parents=True, exist_ok=True)
        tighten_private_perms(upload_dir, is_dir=True)
        named_path = upload_dir / sanitize_filename(job.filename)
        try:
            if named_path.exists():
                named_path.unlink()
            os.link(src, named_path)
        except OSError:
            shutil.copy2(src, named_path)

        # ---- CRASH-SAFE DUPLICATE GUARD ----
        # 1. Check local catalog by SHA-256 + chat + topic first.
        chat = str(self.config.target_chat or "")
        matches = [
            r for r in self.backend.catalog.find_by_sha256(digest, chat)
            if r.remote_available and r.remote_message_id is not None and r.remote_topic_id == job.topic_id
        ]
        if matches:
            self._finalize_existing_match(job, matches[0], src, upload_dir, reason="catalog sha256 match")
            self.notifier.send("TeleDrive Already Uploaded", f"{job.filename} matched existing remote copy.")
            return

        # 2. If job is 'needs_verification' (or retried after attempt >= 1), probe Telegram
        #    for our exact [teledrive:<job_id> | sha256:<prefix>] marker BEFORE re-uploading!
        #    If the probe itself fails, FAIL SAFELY (stay needs_verification; DO NOT blind-upload!).
        if job.state == "needs_verification" or job.attempts >= 1:
            try:
                found_mid = self.backend.find_message_by_marker(marker, job.topic_id, limit=50)
            except Exception as exc:
                delay = min(
                    self.config.worker_retry_base_seconds * (2 ** min(job.attempts, 5)),
                    self.config.worker_retry_max_seconds,
                )
                self.state.update_job(
                    job.id,
                    state="needs_verification",
                    next_retry_at=time.time() + delay,
                    last_error=f"Cannot verify prior upload safely (will not duplicate): {exc}",
                )
                shutil.rmtree(upload_dir, ignore_errors=True)
                self.logger.warning(
                    "Probe failed for needs_verification job=%s; refusing blind re-upload (retry in %ds): %s",
                    job.id, delay, exc,
                )
                return

            if found_mid is not None:
                rec = self._register_recovered_remote_message(job, found_mid, digest)
                self._finalize_existing_match(job, rec, src, upload_dir, reason="remote marker recovered")
                self.notifier.send("TeleDrive Upload Recovered", f"{job.filename} already existed on Telegram.")
                return

        # ---- SAFE TO UPLOAD ----
        try:
            self.state.update_job(
                job.id, state="uploading", attempts=job.attempts + 1,
                upload_marker=marker, sha256=digest, last_error=None,
            )
            self.on_change()
            res = self.backend.upload(
                named_path,
                folder=job.virtual_dir,
                topic_id=job.topic_id,
                caption=job.filename,
                notes=f"uploaded via TeleDrive (job={job.id}, virtual_dir={job.virtual_dir})",
                file_id=job.id,
            )
            rec = self.backend.metadata(res["record"]["id"])
            if rec is None:
                raise RuntimeError("Upload returned no catalog record")

            if "/" in job.virtual_dir or self.state.get_logical_folder(job.virtual_dir):
                self.state.set_display_override(rec.id, job.virtual_dir, job.filename)

            self._finalize_existing_match(job, rec, src, upload_dir, reason="fresh upload verified")
            self.notifier.send("TeleDrive Upload Complete", f"{job.filename} → {job.virtual_dir}")
        except Exception as exc:
            attempts = job.attempts + 1
            if attempts >= self.config.worker_max_retries:
                self.state.update_job(job.id, state="failed", last_error=str(exc))
                self.notifier.send("TeleDrive Upload Failed", f"{job.filename}: {exc}", urgency="critical")
                self.logger.error("Upload permanently failed job=%s after %d attempts: %s", job.id, attempts, exc)
            else:
                delay = min(
                    self.config.worker_retry_base_seconds * (2 ** (attempts - 1)),
                    self.config.worker_retry_max_seconds,
                )
                # Next attempt MUST probe Telegram marker before re-uploading!
                self.state.update_job(
                    job.id, state="needs_verification", next_retry_at=time.time() + delay, last_error=str(exc),
                )
                self.logger.warning(
                    "Upload failed job=%s attempt=%d; next try verifies marker first in %ds: %s",
                    job.id, attempts, delay, exc,
                )
            shutil.rmtree(upload_dir, ignore_errors=True)
            self.on_change()

    def sync_messages(self, messages: List[Dict[str, Any]], force_topics: bool = False) -> Dict[str, Any]:
        chat = str(self.config.target_chat or "")
        topics = self.discover_topics(force=force_topics)
        id_to_title = {int(t["topic_id"]): t["title"] for t in topics}
        default_tid = int(self.config.default_topic_id)
        added = 0
        already_known = 0
        new_files: List[str] = []

        for msg in messages:
            if not isinstance(msg, dict):
                continue
            mid = msg.get("id")
            if not isinstance(mid, int) or mid <= 0:
                continue
            raw_fname = msg.get("file") or msg.get("file_name") or msg.get("name")
            if not raw_fname:
                continue
            # SECURITY FIX: sanitize untrusted remote filenames on sync!
            fname = sanitize_filename(str(raw_fname), fallback=f"msg_{mid}")
            if self.backend.catalog.find_by_remote(chat, mid):
                already_known += 1
                continue

            raw = msg.get("raw") if isinstance(msg.get("raw"), dict) else {}
            topic_id = int(raw.get("reply_to_top_id") or raw.get("reply_to_msg_id") or msg.get("topic_id") or default_tid)
            if topic_id not in id_to_title:
                topics = self.discover_topics(force=True)
                id_to_title = {int(t["topic_id"]): t["title"] for t in topics}
            folder = id_to_title.get(topic_id, f"topic_{topic_id}")

            raw_date = msg.get("date")
            if isinstance(raw_date, (int, float)) and raw_date > 0:
                uploaded_iso = datetime.fromtimestamp(raw_date, tz=timezone.utc).isoformat()
            else:
                uploaded_iso = str(raw_date or utc_now_iso())

            size_val = int(msg.get("size") or msg.get("file_size") or 0)
            caption = str(msg.get("text") or msg.get("caption") or "")

            rec = FileRecord(
                id=self.backend.catalog.new_id(),
                filename=fname,
                extension=Path(fname).suffix.lower(),
                folder=folder,
                size_bytes=size_val,
                sha256="",
                uploaded_at=uploaded_iso,
                backend=self.config.backend,
                remote_chat=chat,
                remote_topic_id=topic_id,
                remote_message_id=mid,
                remote_available=True,
                local_source_path=None,
                cache_path=None,
                downloaded_path=None,
                caption=caption,
                last_accessed_at=None,
                verified_at=None,
                notes="auto-indexed from Telegram (size/sha256 populated on first download)",
            )
            self.backend.catalog.add_file(rec)
            added += 1
            new_files.append(f"{folder}/{fname}")
            self.logger.info("Auto-indexed remote file id=%s msg=%d -> %s/%s", rec.id, mid, folder, fname)

        if added:
            self.on_change()
            summary = new_files[0] if added == 1 else f"{added} new files"
            self.notifier.send("TeleDrive New File", summary)
        return {
            "online": True, "scanned": len(messages), "topics_known": len(id_to_title),
            "added": added, "already_known": already_known, "new_files": new_files,
        }

    def refresh_remote(self, limit: int = 30, force_topics: bool = True) -> Dict[str, Any]:
        if not self.is_online():
            return {"online": False, "scanned": 0, "added": 0, "already_known": 0, "duration_ms": 0}
        t0 = time.monotonic()
        msgs = self.backend.fetch_recent_messages(limit=limit)
        res = self.sync_messages(msgs, force_topics=force_topics)
        res["duration_ms"] = int((time.monotonic() - t0) * 1000)
        self.state.set_status("last_refresh_at", utc_now_iso())
        return res
