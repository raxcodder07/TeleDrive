"""Unit tests for path sanitization, symlink checks, traversal, and collision naming."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from teledrive.core.paths import (
    assert_not_symlink,
    collision_safe_path,
    ensure_within_dir,
    is_symlink_strict,
    sanitize_filename,
    sha256_file,
)


class PathSecurityTests(unittest.TestCase):
    def test_sanitize_filename_blocks_traversal_and_bidi(self) -> None:
        self.assertEqual(sanitize_filename("../../.ssh/authorized_keys"), "authorized_keys")
        self.assertEqual(sanitize_filename("..\\evil:file?.txt"), "evil_file_.txt")
        self.assertEqual(sanitize_filename("report\u202efdp.exe"), "reportfdp.exe")
        self.assertEqual(sanitize_filename("..."), "unnamed_file")
        self.assertEqual(sanitize_filename(".goutputstream-XYZ"), ".goutputstream-XYZ")
        self.assertEqual(sanitize_filename("CON.txt"), "_CON.txt")
        long_name = "a" * 300 + ".pdf"
        sanitized = sanitize_filename(long_name)
        self.assertLessEqual(len(sanitized.encode("utf-8")), 255)
        self.assertTrue(sanitized.endswith(".pdf"))

    def test_pre_resolve_symlink_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            real = root / "real.txt"
            real.write_bytes(b"hello")
            link = root / "link.txt"
            link.symlink_to(real)
            self.assertTrue(is_symlink_strict(link))
            with self.assertRaises(PermissionError):
                assert_not_symlink(link, "upload source")
            self.assertFalse(is_symlink_strict(real))

    def test_ensure_within_dir_and_collision_safe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td) / "base"
            base.mkdir()
            with self.assertRaises(PermissionError):
                ensure_within_dir(base, base / ".." / "escape")
            f = base / "doc.pdf"
            f.write_bytes(b"original")
            self.assertEqual(collision_safe_path(base, "doc.pdf", "12345678abcd", sha256_file(f)), f)
            diff = collision_safe_path(base, "doc.pdf", "12345678abcd", "0" * 64)
            self.assertEqual(diff.name, "doc.12345678.pdf")
