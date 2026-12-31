"""Opt-in live integration test using a DISPOSABLE forum supergroup.

Usage (NEVER use your production destination):
  TELEDRIVE_LIVE_INTEGRATION=1 \\
  TELEDRIVE_TEST_CHAT=-100XXXXXXXXXX \\
  TELEDRIVE_TEST_TOPIC=1 \\
  python3 -m unittest discover -s tests/integration -v
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from teledrive.backends.telegram_tdln import TelegramTdlnBackend
from teledrive.config.settings import TeleDriveConfig
from teledrive.core.paths import sha256_file


@unittest.skipUnless(
    os.environ.get("TELEDRIVE_LIVE_INTEGRATION") == "1"
    and os.environ.get("TELEDRIVE_TEST_CHAT", "").startswith("-100"),
    "Opt-in only: set TELEDRIVE_LIVE_INTEGRATION=1 and TELEDRIVE_TEST_CHAT=-100...",
)
class LiveTelegramIntegrationTests(unittest.TestCase):
    def test_upload_verify_download_roundtrip(self) -> None:
        chat = os.environ["TELEDRIVE_TEST_CHAT"]
        topic = int(os.environ.get("TELEDRIVE_TEST_TOPIC", "1"))
        with tempfile.TemporaryDirectory(prefix="teledrive_live_it_") as td:
            root = Path(td)
            cfg = TeleDriveConfig(
                profile="integration",
                target_chat=chat,
                default_topic_id=topic,
                state_dir=str(root / "state"),
                cache_dir=str(root / "cache"),
                staging_dir=str(root / "staging"),
                downloads_dir=str(root / "downloads"),
                manifests_dir=str(root / "manifests"),
                log_path=str(root / "teledrive.log"),
                catalog_db_path=str(root / "catalog.sqlite"),
                state_db_path=str(root / "state.sqlite"),
                mountpoint=str(root / "mnt"),
            )
            backend = TelegramTdlnBackend(cfg)
            src = root / "disposable_it.txt"
            src.write_text("TeleDrive isolated integration test payload\n", encoding="utf-8")
            expected = sha256_file(src)
            up = backend.upload(src, folder="IntegrationTest", topic_id=topic)
            fid = up["record"]["id"]
            self.assertIsNotNone(up["record"]["remote_message_id"])
            avail = backend.check_availability(fid)
            self.assertTrue(avail["remote_verified"])
            dl = backend.download(fid, use_cache=False, verify=True)
            self.assertEqual(dl["sha256"], expected)
