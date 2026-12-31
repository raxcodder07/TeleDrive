"""Path sanitization, symlink rejection, hashing, and collision safety helpers."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

HASH_CHUNK_SIZE = 1024 * 1024  # 1 MiB streaming SHA-256 (low RAM)
MAX_FILENAME_BYTES = 255

# Unicode bidirectional override/control characters that can spoof extensions.
_BIDI_AND_CTRL_RE = re.compile(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069\u200e\u200f\u061c]")
_UNSAFE_FS_RE = re.compile(r'[<>:"/\\|?*]')
_RESERVED_WIN = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sha256_file(path: Path) -> str:
    """Compute SHA-256 digest of a file using constant 1 MiB streaming memory."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(HASH_CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def is_symlink_strict(path: Path) -> bool:
    """Check symlink status BEFORE resolving (never call .resolve() first)."""
    try:
        st = os.lstat(path)
        return os.path.islink(path) or ((st.st_mode & 0o170000) == 0o120000)
    except OSError:
        return False


def assert_not_symlink(path: Path, label: str = "path") -> None:
    if is_symlink_strict(path):
        raise PermissionError(f"Refusing symbolic link for {label}: {path}")


def _truncate_utf8_filename(name: str, max_bytes: int = MAX_FILENAME_BYTES) -> str:
    encoded = name.encode("utf-8")
    if len(encoded) <= max_bytes:
        return name
    p = Path(name)
    ext = p.suffix
    ext_bytes = ext.encode("utf-8")
    if len(ext_bytes) >= max_bytes:
        return encoded[:max_bytes].decode("utf-8", errors="ignore") or "unnamed"
    budget = max_bytes - len(ext_bytes)
    stem_bytes = p.stem.encode("utf-8")[:budget]
    stem = stem_bytes.decode("utf-8", errors="ignore").rstrip(" .") or "file"
    return f"{stem}{ext}"


def sanitize_filename(raw_name: str, fallback: str = "unnamed_file") -> str:
    """Sanitize an untrusted local or remote Telegram filename safely."""
    name = str(raw_name or "")
    # Strip any path component across POSIX and Windows separators.
    name = name.replace("\\", "/").split("/")[-1]
    name = _BIDI_AND_CTRL_RE.sub("", name)
    name = _UNSAFE_FS_RE.sub("_", name)
    # Preserve a legitimate single leading dot (e.g. .gitignore, .goutputstream-*),
    # while blocking traversal names (., ..) and trailing dots/spaces.
    name = name.rstrip(" .").lstrip(" ")
    if not name or set(name) == {"."}:
        return fallback
    stem_upper = Path(name).stem.upper()
    if stem_upper in _RESERVED_WIN:
        name = f"_{name}"
    return _truncate_utf8_filename(name)


def sanitize_topic_dirname(title: str, topic_id: int) -> str:
    return sanitize_filename(title, fallback=f"Topic_{topic_id}")


def ensure_within_dir(base_dir: Path, target: Path) -> Path:
    """Verify target resolves strictly inside base_dir (blocks path traversal)."""
    base_resolved = base_dir.resolve()
    target_resolved = target.resolve()
    try:
        target_resolved.relative_to(base_resolved)
    except ValueError as exc:
        raise PermissionError(f"Path traversal blocked: {target} escapes {base_dir}") from exc
    return target_resolved


def collision_safe_path(directory: Path, filename: str, file_id: str, expected_sha256: str) -> Path:
    safe = sanitize_filename(filename)
    candidate = directory / safe
    if not candidate.exists():
        return candidate
    try:
        if expected_sha256 and sha256_file(candidate) == expected_sha256:
            return candidate
    except OSError:
        pass
    p = Path(safe)
    tag = file_id[:8] if file_id else "dup"
    return directory / _truncate_utf8_filename(f"{p.stem}.{tag}{p.suffix}")


def human_bytes(n: int) -> str:
    val = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if val < 1024.0 or unit == "TiB":
            return f"{val:.2f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{n} B"
