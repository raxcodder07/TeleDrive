"""Unit tests for credential storage and unified log redaction."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from teledrive.auth.credentials import CredentialError, load_credentials_file, save_credentials_file
from teledrive.core.logging import setup_logger


class CredentialsAndLoggingTests(unittest.TestCase):
    def test_credentials_file_mode_and_symlink_checks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            creds = Path(td) / "credentials.env"
            save_credentials_file(creds, {"TDLN_API_ID": "123456", "TDLN_API_HASH": "0123456789abcdef0123456789abcdef"})
            self.assertEqual(creds.stat().st_mode & 0o777, 0o600)
            loaded = load_credentials_file(creds)
            self.assertEqual(loaded["TDLN_API_ID"], "123456")

            os.chmod(creds, 0o644)
            with self.assertRaises(CredentialError):
                load_credentials_file(creds)

            os.chmod(creds, 0o600)
            link = Path(td) / "link.env"
            link.symlink_to(creds)
            with self.assertRaises(PermissionError):
                load_credentials_file(link)

    def test_logger_redacts_secrets_and_closes_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_file = Path(td) / "teledrive.log"
            secret = "SECRET_HASH_VALUE_9876543210"
            logger = setup_logger(log_file, name="teledrive.test", secrets=[secret])
            logger.info("api_hash=%s Bearer mytoken123 socks5://user:pass@1.2.3.4:1080", secret)
            for h in list(logger.handlers):
                h.flush()
                h.close()
            logger.handlers.clear()
            text = log_file.read_text(encoding="utf-8")
            self.assertNotIn(secret, text)
            self.assertNotIn("mytoken123", text)
            self.assertNotIn(":pass@", text)
            self.assertIn("[REDACTED]", text)
            self.assertEqual(log_file.stat().st_mode & 0o777, 0o600)
