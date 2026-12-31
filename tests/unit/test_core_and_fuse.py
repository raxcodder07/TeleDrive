"""Unit tests for Catalog FD safety, corruption guard, Cache, Queue recovery, Sync, and FUSE3."""

from __future__ import annotations

import errno
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

from mfusepy import FuseOSError

from teledrive.cache.manager import CacheManager
from teledrive.config.settings import TeleDriveConfig
from teledrive.core.catalog import Catalog
from teledrive.core.db import DatabaseCorruptionError, backup_database
from teledrive.core.logging import setup_logger
from teledrive.core.models import FileRecord, utc_now_iso
from teledrive.core.paths import sha256_file
from teledrive.core.service import TeleDriveService
from teledrive.filesystem.fuse_fs import TeleDriveFS


class MockBackend:
    def __init__(self, cfg: TeleDriveConfig) -> None:
        self.config = cfg
        self.logger = setup_logger(cfg.log_file, name=f"teledrive.mock.{id(self)}")
        self.catalog = Catalog(cfg.catalog_db)
        self.cache = CacheManager(cfg.cache_path, cfg.cache_max_bytes, self.catalog)
        self.upload_calls = 0
        self.download_calls = 0
        self.fail_upload = False
        self.fail_marker_probe = False
        self.remote_blobs: Dict[str, bytes] = {}
        self.remote_messages: List[Dict[str, Any]] = []
        self._next_mid = 10
        self.simulate_crash_after_remote_accept = False

    def list_chats(self, name_filter: Optional[str] = None, max_count: int = 200) -> List[Dict[str, Any]]:
        return [{"target": "-1009999999999", "type": "group", "visible_name": "TestDrive", "topics": [
            {"id": 1, "title": "General"}, {"id": 2, "title": "Documents"}, {"id": 3, "title": "Test"}
        ]}]

    def list_files(self, folder: Optional[str] = None) -> List[FileRecord]:
        return self.catalog.list_files(folder=folder)

    def metadata(self, file_id: str) -> Optional[FileRecord]:
        return self.catalog.get_file(file_id)

    def fetch_recent_messages(self, limit: int = 30, topic_id: Optional[int] = None) -> List[Dict[str, Any]]:
        if self.fail_marker_probe:
            raise RuntimeError("network unreachable during probe")
        return list(self.remote_messages)

    def find_message_by_marker(self, marker: str, topic_id: int, limit: int = 50) -> Optional[int]:
        if self.fail_marker_probe:
            raise RuntimeError("network unreachable during probe")
        for m in self.remote_messages:
            if marker in str(m.get("text") or ""):
                return int(m["id"])
        return None

    def upload(self, local_path: Path, folder: str = "General", topic_id: Optional[int] = None,
               caption: Optional[str] = None, dry_run: bool = False, notes: Optional[str] = None,
               file_id: Optional[str] = None) -> Dict[str, Any]:
        if self.fail_upload:
            raise RuntimeError("simulated upload error")
        self.upload_calls += 1
        data = local_path.read_bytes()
        digest = sha256_file(local_path)
        fid = file_id or self.catalog.new_id()
        mid = self._next_mid
        self._next_mid += 1
        marker = f"[teledrive:{fid} | sha256:{digest[:16]}]"
        full_caption = f"{caption or local_path.name}\n{marker}"
        self.remote_blobs[fid] = data
        self.remote_messages.append({
            "id": mid, "file": local_path.name, "date": 1798676000,
            "text": full_caption, "raw": {"reply_to_msg_id": topic_id or 1, "reply_to_top_id": None},
        })
        if self.simulate_crash_after_remote_accept:
            self.simulate_crash_after_remote_accept = False
            raise RuntimeError("simulated crash before local catalog commit")
        rec = FileRecord(
            id=fid, filename=local_path.name, extension=local_path.suffix.lower(),
            folder=folder, size_bytes=len(data), sha256=digest, uploaded_at=utc_now_iso(),
            backend="mock", remote_chat="-1009999999999", remote_topic_id=topic_id or 1,
            remote_message_id=mid, remote_available=True, local_source_path=str(local_path),
            cache_path=None, downloaded_path=None, caption=full_caption,
            last_accessed_at=utc_now_iso(), verified_at=utc_now_iso(), notes=notes,
        )
        self.catalog.add_file(rec)
        return {"dry_run": False, "record": rec.to_dict(), "marker": marker}

    def download(self, file_id: str, destination: Optional[Path] = None,
                 use_cache: bool = True, verify: bool = True, overwrite: bool = False) -> Dict[str, Any]:
        self.download_calls += 1
        rec = self.catalog.get_file(file_id)
        assert rec is not None
        out = self.config.downloads_path / rec.filename
        out.write_bytes(self.remote_blobs[file_id])
        self.cache.store(rec, out)
        return {"id": file_id, "source": "telegram", "path": str(out), "sha256": rec.sha256, "sha256_verified": True}

    def cache_status(self) -> Dict[str, Any]:
        return self.cache.inspect()

    def cache_clean(self, target_bytes: Optional[int] = None, dry_run: bool = True) -> Dict[str, Any]:
        return self.cache.clean(target_bytes=target_bytes, dry_run=dry_run)


class FullSystemUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="teledrive_unit_")
        root = Path(self._tmp.name)
        self.cfg = TeleDriveConfig(
            profile="unit",
            mountpoint=str(root / "mnt"),
            target_chat="-1009999999999",
            target_chat_title="TestDrive",
            state_dir=str(root / "state"),
            cache_dir=str(root / "cache"),
            staging_dir=str(root / "staging"),
            downloads_dir=str(root / "downloads"),
            manifests_dir=str(root / "manifests"),
            log_path=str(root / "logs" / "teledrive.log"),
            catalog_db_path=str(root / "state" / "catalog.sqlite"),
            state_db_path=str(root / "state" / "state.sqlite"),
            tdln_data_dir=str(root / "tdln"),
            notifications_enabled=False,
            worker_retry_base_seconds=1,
            worker_max_retries=3,
        )
        self.backend = MockBackend(self.cfg)
        self.svc = TeleDriveService(self.cfg, backend=self.backend)
        self.svc.is_online = lambda: True  # type: ignore[method-assign]

    def tearDown(self) -> None:
        for h in list(self.backend.logger.handlers):
            h.close()
        self.backend.logger.handlers.clear()
        self._tmp.cleanup()

    def test_crash_after_remote_accept_recovers_without_duplicate(self) -> None:
        jid, p = self.svc.allocate_staging_path()
        p.write_bytes(b"unique crash-safe bytes")
        self.svc.enqueue_upload(jid, p, "Documents", "report.pdf")
        # Telegram accepts the upload (msg=10), THEN local DB commit crashes!
        self.backend.simulate_crash_after_remote_accept = True
        self.svc.process_one_now()
        self.assertEqual(self.backend.upload_calls, 1)
        job = self.svc.state.get_job(jid)
        assert job is not None
        self.assertEqual(job.state, "needs_verification")

        # If probe fails, TeleDrive MUST refuse blind re-upload!
        self.backend.fail_marker_probe = True
        self.svc.state.update_job(jid, next_retry_at=0)
        self.svc.process_one_now()
        self.assertEqual(self.backend.upload_calls, 1)
        self.assertEqual(self.svc.state.get_job(jid).state, "needs_verification")  # type: ignore[union-attr]

        # Once probe succeeds, marker finds msg=10 and recovers WITHOUT second upload!
        self.backend.fail_marker_probe = False
        self.svc.state.update_job(jid, next_retry_at=0)
        self.svc.process_one_now()
        self.assertEqual(self.backend.upload_calls, 1)  # NO DUPLICATE!
        done = self.svc.state.get_job(jid)
        assert done is not None
        self.assertEqual(done.state, "completed")
        self.assertEqual(done.remote_message_id, 10)

    def test_catalog_fd_invariance_corruption_guard_and_backup(self) -> None:
        before_fds = len(os.listdir("/proc/self/fd"))
        for _ in range(100):
            self.backend.catalog.list_files()
        after_fds = len(os.listdir("/proc/self/fd"))
        self.assertLessEqual(after_fds - before_fds, 1)

        bak = backup_database(self.cfg.catalog_db)
        self.assertTrue(bak.is_file())

        corrupt = Path(self._tmp.name) / "corrupt.sqlite"
        corrupt.write_bytes(b"not a valid sqlite database" * 20)
        with self.assertRaises(DatabaseCorruptionError):
            Catalog(corrupt)

    def test_corrupted_cache_evicted_and_refetched(self) -> None:
        jid, p = self.svc.allocate_staging_path()
        p.write_bytes(b"real verified payload")
        self.svc.enqueue_upload(jid, p, "Test", "check.txt")
        self.svc.process_one_now()
        rec = self.backend.list_files()[0]
        assert rec.cache_path
        # Corrupt cached copy on disk.
        Path(rec.cache_path).write_bytes(b"CORRUPTED!!!")
        self.cfg.verify_cache_on_open = True
        local = self.svc.ensure_local_copy(rec.id)
        self.assertEqual(local.read_bytes(), b"real verified payload")
        self.assertEqual(self.backend.download_calls, 1)

    def test_sync_sanitizes_malicious_remote_filenames(self) -> None:
        res = self.svc.workers.sync_messages([
            {
                "id": 77,
                "file": "../../evil\u202ename.txt",
                "date": 1798676000,
                "text": "",
                "raw": {"reply_to_msg_id": 2, "reply_to_top_id": None},
            }
        ])
        self.assertEqual(res["added"], 1)
        rec = self.backend.catalog.find_by_remote("-1009999999999", 77)
        assert rec is not None
        self.assertEqual(rec.filename, "evilname.txt")

    def test_fuse_semantics_create_etxtbsy_erofs_eacces(self) -> None:
        fs = TeleDriveFS(self.svc)
        # create -> getattr -> write -> release (zero ENOENT gap!)
        fh = fs.create("/Documents/notes.txt", 0o600)
        self.assertEqual(fs.getattr("/Documents/notes.txt")["st_size"], 0)
        fs.write("/Documents/notes.txt", b"hello fuse3", 0, fh)
        self.assertEqual(fs.getattr("/Documents/notes.txt")["st_size"], 11)
        fs.release("/Documents/notes.txt", fh)

        # Simulate active upload -> write-open MUST return ETXTBSY!
        job = self.svc.state.find_pending_upload("Documents", "notes.txt")
        assert job is not None
        self.svc.state.update_job(job.id, state="uploading")
        self.svc.invalidate_dir_cache()
        with self.assertRaises(FuseOSError) as ctx:
            fs.open("/Documents/notes.txt", os.O_RDWR)
        self.assertEqual(ctx.exception.errno, errno.ETXTBSY)

        # Complete upload -> overwrite returns EROFS, unlink returns EACCES!
        self.svc.state.update_job(job.id, state="queued")
        self.svc.invalidate_dir_cache()
        self.svc.process_one_now()
        with self.assertRaises(FuseOSError) as ctx_w:
            fs.open("/Documents/notes.txt", os.O_WRONLY)
        self.assertEqual(ctx_w.exception.errno, errno.EROFS)
        with self.assertRaises(FuseOSError) as ctx_u:
            fs.unlink("/Documents/notes.txt")
        self.assertEqual(ctx_u.exception.errno, errno.EACCES)
