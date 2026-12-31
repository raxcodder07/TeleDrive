"""Credential storage: Linux Secret Service (libsecret) primary + explicit 0600 file fallback.

Never silently stores secrets in plaintext.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Dict, Optional

from ..core.db import tighten_private_perms
from ..core.paths import assert_not_symlink

ALLOWED_CREDENTIAL_KEYS = (
    "TDLN_API_ID",
    "TDLN_API_HASH",
    "TDLN_VAULT_PASSPHRASE",
    "TDLN_PROXY",
)


class CredentialError(RuntimeError):
    """Raised when credentials cannot be stored or loaded safely."""


def _load_libsecret():
    """Return (Secret module, schema) if gi.repository.Secret 1.0 is available."""
    try:
        import gi  # type: ignore[import-not-found]
        gi.require_version("Secret", "1")
        from gi.repository import Secret  # type: ignore[import-not-found]

        schema = Secret.Schema.new(
            "org.teledrive.credentials",
            Secret.SchemaFlags.NONE,
            {
                "profile": Secret.SchemaAttributeType.STRING,
                "key": Secret.SchemaAttributeType.STRING,
            },
        )
        return Secret, schema
    except Exception:
        return None, None


def secret_service_available() -> bool:
    Secret, _ = _load_libsecret()
    if Secret is None:
        return False
    try:
        svc = Secret.Service.get_sync(Secret.ServiceFlags.OPEN_SESSION)
        return svc is not None
    except Exception:
        return False


def store_secret_service(profile: str, key: str, value: str) -> None:
    if key not in ALLOWED_CREDENTIAL_KEYS:
        raise CredentialError(f"Unsupported credential key: {key}")
    Secret, schema = _load_libsecret()
    if Secret is None or schema is None:
        raise CredentialError(
            "Linux Secret Service (gir1.2-secret-1) is unavailable. "
            "Install gir1.2-secret-1 or explicitly opt in with --credential-store file."
        )
    attrs = {"profile": profile, "key": key}
    label = f"TeleDrive ({profile}) {key}"
    ok = Secret.password_store_sync(schema, attrs, Secret.COLLECTION_DEFAULT, label, value, None)
    if not ok:
        raise CredentialError(f"Failed to store {key} in Secret Service.")


def load_secret_service(profile: str) -> Dict[str, str]:
    Secret, schema = _load_libsecret()
    if Secret is None or schema is None:
        return {}
    result: Dict[str, str] = {}
    for key in ALLOWED_CREDENTIAL_KEYS:
        try:
            val = Secret.password_lookup_sync(schema, {"profile": profile, "key": key}, None)
            if val:
                result[key] = str(val)
        except Exception:
            continue
    return result


def delete_secret_service(profile: str, key: Optional[str] = None) -> None:
    Secret, schema = _load_libsecret()
    if Secret is None or schema is None:
        return
    keys = [key] if key else list(ALLOWED_CREDENTIAL_KEYS)
    for k in keys:
        try:
            Secret.password_clear_sync(schema, {"profile": profile, "key": k}, None)
        except Exception:
            pass


def load_credentials_file(credentials_path: Path) -> Dict[str, str]:
    """Load strictly permissioned (0600, non-symlink) credentials file."""
    if not credentials_path.exists():
        return {}
    assert_not_symlink(credentials_path, label="credentials file")
    st = os.lstat(credentials_path)
    if not stat.S_ISREG(st.st_mode):
        raise CredentialError(f"Credentials path is not a regular file: {credentials_path}")
    if st.st_mode & 0o077:
        raise CredentialError(
            f"Credentials file {credentials_path} has overly permissive mode "
            f"{oct(st.st_mode & 0o777)}; run: chmod 600 {credentials_path}"
        )
    values: Dict[str, str] = {}
    with credentials_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("export "):
                stripped = stripped[7:].strip()
            if "=" not in stripped:
                continue
            k, v = stripped.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k in ALLOWED_CREDENTIAL_KEYS and v:
                values[k] = v
    return values


def save_credentials_file(credentials_path: Path, values: Dict[str, str]) -> Path:
    """Write explicit opt-in 0600 credentials file (atomic replace, rejects symlinks)."""
    if credentials_path.exists():
        assert_not_symlink(credentials_path, label="credentials file")
    from ..config.settings import xdg_config_home
    cfg_root = xdg_config_home()
    try:
        credentials_path.parent.resolve().relative_to(cfg_root.resolve())
        from ..core.db import ensure_private_dir
        ensure_private_dir(credentials_path.parent, stop_at=cfg_root)
    except ValueError:
        credentials_path.parent.mkdir(parents=True, exist_ok=True)
        tighten_private_perms(credentials_path.parent, is_dir=True)
    tmp = credentials_path.with_suffix(".env.tmp")
    lines = [f"{k}={v}" for k, v in values.items() if k in ALLOWED_CREDENTIAL_KEYS and v]
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    tighten_private_perms(tmp, is_dir=False)
    os.replace(tmp, credentials_path)
    return credentials_path


def load_credentials(profile: str, store_mode: str, credentials_path: Path) -> Dict[str, str]:
    """Load credentials according to configured store_mode."""
    if store_mode == "secret-service":
        return load_secret_service(profile)
    if store_mode == "file":
        return load_credentials_file(credentials_path)
    raise CredentialError(f"Unknown credential_store mode: {store_mode!r}")


def store_credentials(
    profile: str,
    store_mode: str,
    credentials_path: Path,
    values: Dict[str, str],
) -> str:
    """Persist credentials strictly in the chosen backend (never silently downgrades to plaintext)."""
    if store_mode == "secret-service":
        for k, v in values.items():
            if k in ALLOWED_CREDENTIAL_KEYS and v:
                store_secret_service(profile, k, v)
        return "secret-service"
    if store_mode == "file":
        save_credentials_file(credentials_path, values)
        return "file"
    raise CredentialError(f"Unsupported credential_store mode: {store_mode!r}")
