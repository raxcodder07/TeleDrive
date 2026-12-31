#!/usr/bin/env python3
"""Pre-publish / CI secret, binary, DB, and personal-path scanner for TeleDrive."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_FILENAMES = {
    "credentials.env",
    "vault.enc",
    "vault.key",
    "tdln",
    "tdln.exe",
    "tdln.sqlite",
    "catalog.sqlite",
    "state.sqlite",
}
FORBIDDEN_EXTS = {".sqlite", ".sqlite-wal", ".sqlite-shm", ".session", ".env", ".bak", ".log"}

TEXT_PATTERNS = [
    ("telegram_supergroup_id", re.compile(r"-100\d{9,}")),
    ("api_hash_assignment", re.compile(r"TDLN_API_HASH\s*=\s*[0-9a-fA-F]{16,}")),
    ("hardcoded_personal_home", re.compile(r"/home/[a-zA-Z0-9_-]+/(?!\.\.\.|USER|<)")),
    ("personal_data_path", re.compile(r"/data/Telegram_Storage")),
    ("private_key_block", re.compile(r"BEGIN [A-Z ]*PRIVATE KEY")),
]

SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "dist", "build"}
ALLOWED_HOME_PLACEHOLDERS = ("/home/user", "/home/<user>", "/home/alice", "/home/example")


def scan() -> int:
    findings = []
    for p in ROOT.rglob("*"):
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT)
        if p.name in FORBIDDEN_FILENAMES or p.suffix in FORBIDDEN_EXTS:
            findings.append(f"FORBIDDEN FILE: {rel}")
            continue
        if p.name == "scan_secrets.py":
            continue
        if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".ico", ".gz", ".zip"}:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for label, pat in TEXT_PATTERNS:
                m = pat.search(line)
                if not m:
                    continue
                val = m.group(0)
                if label == "hardcoded_personal_home" and any(val.startswith(a) for a in ALLOWED_HOME_PLACEHOLDERS):
                    continue
                if label == "telegram_supergroup_id" and val in {"-1001234567890", "-1009999999999", "-1000000000001"}:
                    continue
                findings.append(f"{label}: {rel}:{lineno} -> {val}")
    if findings:
        print("SECRET/POLICY SCAN FAILED:", file=sys.stderr)
        for f in findings:
            print(f"  - {f}", file=sys.stderr)
        return 1
    print("Secret & repository hygiene scan: CLEAN (0 findings)")
    return 0


if __name__ == "__main__":
    raise SystemExit(scan())
