"""Shared secret-redacting rotating file logger (mode 0600)."""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterable, Optional

from .db import tighten_private_perms

_SECRET_PATTERNS = [
    re.compile(r"(TDLN_API_HASH\s*[=:]\s*)(\S+)", re.IGNORECASE),
    re.compile(r"(TDLN_API_ID\s*[=:]\s*)(\S+)", re.IGNORECASE),
    re.compile(r"(TDLN_VAULT_PASSPHRASE\s*[=:]\s*)(\S+)", re.IGNORECASE),
    re.compile(r"(TDLN_BACKUP_PASSPHRASE\s*[=:]\s*)(\S+)", re.IGNORECASE),
    re.compile(r"(api[_-]?hash[\"']?\s*[=:]\s*[\"']?)([0-9a-fA-F]{16,})", re.IGNORECASE),
    re.compile(r"(Bearer\s+)(\S+)", re.IGNORECASE),
    re.compile(r"(socks5h?://[^:/@\s]+:)([^@\s]+)(@)", re.IGNORECASE),
]


class RedactingFormatter(logging.Formatter):
    def __init__(self, fmt: str, secrets: Optional[Iterable[str]] = None) -> None:
        super().__init__(fmt)
        self._secrets = [s for s in (secrets or ()) if s and len(s) >= 6]

    def format(self, record: logging.LogRecord) -> str:
        msg = super().format(record)
        for pat in _SECRET_PATTERNS:
            if pat.groups == 3:
                msg = pat.sub(r"\1[REDACTED]\3", msg)
            else:
                msg = pat.sub(r"\1[REDACTED]", msg)
        for secret in self._secrets:
            if secret in msg:
                msg = msg.replace(secret, "[REDACTED]")
        return msg


def setup_logger(
    log_path: Path,
    name: str = "teledrive",
    secrets: Optional[Iterable[str]] = None,
) -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    tighten_private_perms(log_path.parent, is_dir=True)
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    for old in list(logger.handlers):
        try:
            old.close()
        except Exception:
            pass
    logger.handlers.clear()

    handler = RotatingFileHandler(
        log_path,
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    handler.setFormatter(
        RedactingFormatter("%(asctime)s [%(levelname)s] %(message)s", secrets=secrets)
    )
    logger.addHandler(handler)
    logger.propagate = False
    tighten_private_perms(log_path, is_dir=False)
    return logger
