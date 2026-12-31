"""Unit tests for XDG config, profile isolation, permissions, and backups."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from teledrive.config.settings import TeleDriveConfig, load_config, profile_paths, save_config


class ConfigTests(unittest.TestCase):
    def test_xdg_overrides_and_profile_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = {
                "TELEDRIVE_CONFIG_HOME": f"{td}/cfg",
                "TELEDRIVE_STATE_HOME": f"{td}/state",
                "TELEDRIVE_CACHE_HOME": f"{td}/cache",
                "XDG_DATA_HOME": f"{td}/data",
            }
            with mock.patch.dict(os.environ, env, clear=False):
                p_def = profile_paths("default")
                p_wrk = profile_paths("work")
                self.assertNotEqual(p_def["state_dir"], p_wrk["state_dir"])
                self.assertNotEqual(p_def["cache_dir"], p_wrk["cache_dir"])
                self.assertNotEqual(p_def["tdln_data_dir"], p_wrk["tdln_data_dir"])
                self.assertTrue(str(p_def["config_file"]).startswith(f"{td}/cfg/teledrive"))

    def test_save_backup_perms_and_safety_invariant(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg = TeleDriveConfig(profile="unit", allow_remote_delete=True, state_dir=f"{td}/s", cache_dir=f"{td}/c", tdln_data_dir=f"{td}/t", mountpoint=f"{td}/m")
            save_config(cfg, cfg_path)
            self.assertEqual(cfg_path.stat().st_mode & 0o777, 0o600)
            loaded = load_config(cfg_path, profile="unit")
            self.assertFalse(loaded.allow_remote_delete)
            save_config(loaded, cfg_path)
            self.assertTrue(cfg_path.with_suffix(".json.bak").is_file())
