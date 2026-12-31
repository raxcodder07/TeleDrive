"""Unit tests for multi-factor Telegram destination validation & tdln JSON parsers."""

from __future__ import annotations

import unittest

from teledrive.backends.destination import assess_destination
from teledrive.backends.telegram_tdln import extract_message_id, parse_json_error, parse_tdln_version


class DestinationAndParserTests(unittest.TestCase):
    def test_private_forum_supergroup_accepted(self) -> None:
        chat = {
            "id": 999,
            "target": "-1009999999999",
            "type": "group",
            "visible_name": "MyCloud",
            "topics": [{"id": 1, "title": "General"}, {"id": 2, "title": "Docs"}],
        }
        a = assess_destination(chat, export_probe=lambda _: True)
        self.assertTrue(a.supported)
        self.assertFalse(a.is_public)
        self.assertFalse(a.requires_public_confirm)
        self.assertTrue(a.export_probe_ok)

    def test_legacy_basic_group_with_dash_username_rejected(self) -> None:
        # Real tdln v0.2.6 quirk: legacy groups emit username: '-'
        chat = {"id": 123, "target": "-123456", "type": "group", "visible_name": "OldGroup", "username": "-"}
        a = assess_destination(chat)
        self.assertFalse(a.supported)
        self.assertFalse(a.is_public)
        self.assertIn("Topics", a.reason)

    def test_public_supergroup_warns_and_requires_confirm(self) -> None:
        chat = {
            "id": 999,
            "target": "-1009999999999",
            "type": "group",
            "visible_name": "PubCloud",
            "username": "pubcloud_example",
            "topics": [{"id": 1, "title": "General"}],
        }
        a = assess_destination(chat, export_probe=lambda _: True)
        self.assertTrue(a.supported)
        self.assertTrue(a.is_public)
        self.assertTrue(a.requires_public_confirm)

    def test_broadcast_channel_private_chat_and_failed_probe_rejected(self) -> None:
        self.assertFalse(assess_destination({"target": "-1001234567890", "type": "channel"}).supported)
        self.assertFalse(assess_destination({"target": "user:777000", "type": "private"}).supported)
        forum = {
            "target": "-1009999999999", "type": "group", "visible_name": "Denied",
            "topics": [{"id": 1, "title": "General"}],
        }
        self.assertFalse(assess_destination(forum, export_probe=lambda _: False).supported)

    def test_tdln_receipt_and_error_parsers(self) -> None:
        self.assertEqual(extract_message_id({"sent_message_ids": [42]}), 42)
        self.assertEqual(extract_message_id({"url": "https://t.me/c/999/88"}), 88)
        self.assertEqual(parse_tdln_version("Version: 0.2.6\nOS/Arch: linux/x86_64"), (0, 2, 6))
        msg, code, retryable = parse_json_error(
            '{"category":"usage","code":"usage","exit_code":2,"message":"Invalid arguments","retryable":false,"schema_version":1,"type":"error"}',
            exit_code=2,
        )
        self.assertEqual(code, "usage")
        self.assertFalse(retryable)
        self.assertIn("Invalid arguments", msg)
        _, _, net_retry = parse_json_error("network timeout", exit_code=4)
        self.assertTrue(net_retry)

    def test_download_reports_remote_deleted_and_cleans_staging(self) -> None:
        import json
        import subprocess
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from teledrive.backends.base import StorageError
        from teledrive.backends.telegram_tdln import TelegramTdlnBackend
        from teledrive.cache.manager import CacheManager
        from teledrive.config.settings import TeleDriveConfig
        from teledrive.core.catalog import Catalog
        from teledrive.core.models import FileRecord

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = TeleDriveConfig(
                profile="test",
                mountpoint=str(root / "mnt"),
                target_chat="-1009999999999",
                state_dir=str(root / "state"),
                cache_dir=str(root / "cache"),
                staging_dir=str(root / "staging"),
                downloads_dir=str(root / "downloads"),
                manifests_dir=str(root / "manifests"),
                log_path=str(root / "logs" / "teledrive.log"),
                catalog_db_path=str(root / "state" / "catalog.sqlite"),
                state_db_path=str(root / "state" / "state.sqlite"),
                tdln_data_dir=str(root / "tdln"),
                credential_store="file",
                credentials_file=str(root / "creds.env"),
            )
            with patch("teledrive.backends.telegram_tdln.load_credentials", return_value={}):
                backend = TelegramTdlnBackend(cfg)
            rec = FileRecord(
                id="deltest00001",
                filename="gone.mp4",
                extension=".mp4",
                folder="Documents",
                size_bytes=0,
                sha256="",
                uploaded_at="2026-12-31T00:00:00+00:00",
                backend="telegram_tdln",
                remote_chat="-1009999999999",
                remote_topic_id=14,
                remote_message_id=25,
                remote_available=True,
                local_source_path=None,
                cache_path=None,
                downloaded_path=None,
                caption="",
                last_accessed_at=None,
                verified_at=None,
                notes=None,
            )
            backend.catalog.add_file(rec)
            fake_proc = subprocess.CompletedProcess(
                args=["tdln", "dl"],
                returncode=0,
                stdout=json.dumps({
                    "completed": [],
                    "skipped_existing": 0,
                    "skipped_filtered": 0,
                    "skipped_deleted": 1,
                    "deleted_ids": ["9999999999/25"],
                    "failed": [],
                    "incomplete": False,
                }),
                stderr="warn: 1 message(s) were skipped because they were deleted: [9999999999/25]\n",
            )
            with patch.object(backend, "_run_tdln", return_value=fake_proc):
                with self.assertRaises(StorageError) as ctx:
                    backend.download(rec.id, use_cache=False, verify=False)
            self.assertEqual(ctx.exception.code, "remote_deleted")
            self.assertIn("deleted on Telegram", str(ctx.exception))
            self.assertFalse((cfg.staging_path / f"dl_{rec.id}").exists())
            updated = backend.catalog.get_file(rec.id)
            assert updated is not None
            self.assertFalse(updated.remote_available)
            for h in list(backend.logger.handlers):
                h.close()
                backend.logger.removeHandler(h)
