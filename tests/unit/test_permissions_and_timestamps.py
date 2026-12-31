"""Automated tests for 0700/0600 XDG permissions (no symlinks/unrelated dirs) and use_ns timestamps."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from teledrive.auth.credentials import save_credentials_file
from teledrive.config.settings import TeleDriveConfig, save_config
from teledrive.core.db import ensure_private_dir, tighten_private_perms
from teledrive.core.service import TeleDriveService
from teledrive.filesystem.fuse_fs import TeleDriveFS


class PermissionsAndTimestampsTests(unittest.TestCase):
    def test_xdg_parent_and_child_dirs_0700_without_touching_unrelated_parents(self) -> None:
        with tempfile.TemporaryDirectory(prefix="td_perms_") as td:
            root = Path(td)
            xdg_cfg = root / "xdg_cfg"
            xdg_state = root / "xdg_state"
            xdg_cache = root / "xdg_cache"
            xdg_data = root / "xdg_data"
            for parent in (xdg_cfg, xdg_state, xdg_cache, xdg_data):
                parent.mkdir(mode=0o755)

            env = {
                "TELEDRIVE_CONFIG_HOME": str(xdg_cfg),
                "TELEDRIVE_STATE_HOME": str(xdg_state),
                "TELEDRIVE_CACHE_HOME": str(xdg_cache),
                "XDG_DATA_HOME": str(xdg_data),
            }
            with mock.patch.dict(os.environ, env, clear=False):
                cfg = TeleDriveConfig(profile="acceptance", mountpoint=str(root / "mnt"))
                cfg.ensure_dirs()
                cfg_path = save_config(cfg)
                creds_path = save_credentials_file(
                    cfg.credentials_path, {"TDLN_API_ID": "123456"}
                )

                # Unrelated XDG parent roots MUST remain untouched (0755)!
                for parent in (xdg_cfg, xdg_state, xdg_cache, xdg_data):
                    self.assertEqual(parent.stat().st_mode & 0o777, 0o755, f"touched unrelated {parent}")

                # ALL TeleDrive-owned parents AND children MUST be 0700!
                private_dirs = [
                    xdg_cfg / "teledrive",
                    xdg_cfg / "teledrive" / "profiles",
                    xdg_cfg / "teledrive" / "profiles" / "acceptance",
                    xdg_state / "teledrive",
                    xdg_state / "teledrive" / "profiles",
                    xdg_state / "teledrive" / "profiles" / "acceptance",
                    cfg.staging_path,
                    cfg.downloads_path,
                    cfg.manifests_path,
                    cfg.log_file.parent,
                    xdg_cache / "teledrive",
                    xdg_cache / "teledrive" / "profiles",
                    cfg.cache_path,
                    xdg_data / "teledrive",
                    xdg_data / "teledrive" / "profiles",
                    xdg_data / "teledrive" / "profiles" / "acceptance",
                    cfg.tdln_data_path,
                ]
                for d in private_dirs:
                    self.assertTrue(d.is_dir(), f"missing {d}")
                    self.assertEqual(d.stat().st_mode & 0o777, 0o700, f"bad mode on {d}")

                # Sensitive files MUST be 0600!
                self.assertEqual(cfg_path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(creds_path.stat().st_mode & 0o777, 0o600)

    def test_tighten_private_perms_never_follows_symlinks(self) -> None:
        with tempfile.TemporaryDirectory(prefix="td_sym_") as td:
            root = Path(td)
            outside = root / "outside.txt"
            outside.write_text("unrelated")
            os.chmod(outside, 0o644)
            link = root / "sym_link"
            link.symlink_to(outside)
            tighten_private_perms(link, is_dir=False)
            self.assertEqual(outside.stat().st_mode & 0o777, 0o644)
            ensure_private_dir(root / "owned" / "sub", stop_at=root / "owned")
            self.assertEqual((root / "owned").stat().st_mode & 0o777, 0o700)
            self.assertEqual((root / "owned" / "sub").stat().st_mode & 0o777, 0o700)

    def test_fuse_use_ns_timestamps_and_utimens(self) -> None:
        from tests.unit.test_core_and_fuse import MockBackend

        with tempfile.TemporaryDirectory(prefix="td_ns_") as td:
            root = Path(td)
            cfg = TeleDriveConfig(
                profile="ns_test",
                mountpoint=str(root / "mnt"),
                target_chat="-1009999999999",
                topic_map={"General": 1, "Documents": 2},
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
            )
            backend = MockBackend(cfg)
            svc = TeleDriveService(cfg, backend=backend)
            fs = TeleDriveFS(svc)
            try:
                self.assertTrue(fs.use_ns)
                root_st = fs.getattr("/")
                self.assertIsInstance(root_st["st_mtime"], int)
                self.assertGreater(root_st["st_mtime"], 1_000_000_000_000_000_000)

                dir_st = fs.getattr("/Documents")
                self.assertIsInstance(dir_st["st_mtime"], int)
                self.assertGreater(dir_st["st_mtime"], 1_000_000_000_000_000_000)

                fh = fs.create("/Documents/ts_file.txt", 0o600)
                fs.write("/Documents/ts_file.txt", b"nanosecond test", 0, fh)
                target_ns = 1_700_000_123_456_789_000
                self.assertEqual(fs.utimens("/Documents/ts_file.txt", (target_ns, target_ns)), 0)
                st_after = fs.getattr("/Documents/ts_file.txt")
                self.assertEqual(st_after["st_mtime"], target_ns)
                self.assertEqual(st_after["st_mtime"], int(st_after["st_mtime"]))
                fs.release("/Documents/ts_file.txt", fh)
                # utimens on queued file also works without error.
                target_ns2 = 1_700_000_222_333_444_000
                self.assertEqual(fs.utimens("/Documents/ts_file.txt", (target_ns2, target_ns2)), 0)
                st_q = fs.getattr("/Documents/ts_file.txt")
                self.assertIsInstance(st_q["st_mtime"], int)
            finally:
                for h in list(backend.logger.handlers):
                    h.close()
                backend.logger.handlers.clear()
