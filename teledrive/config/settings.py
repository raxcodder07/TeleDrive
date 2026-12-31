"""Configuration and XDG Base Directory management."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from ..core.db import ensure_private_dir, tighten_private_perms

CONFIG_SCHEMA_VERSION = 1
DEFAULT_CACHE_MAX_BYTES = 5 * 1024 * 1024 * 1024  # 5 GiB
DEFAULT_MAX_SINGLE_FILE_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB (free Telegram limit)


def xdg_config_home() -> Path:
    return Path(os.environ.get("TELEDRIVE_CONFIG_HOME") or os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "teledrive"


def xdg_state_home() -> Path:
    return Path(os.environ.get("TELEDRIVE_STATE_HOME") or os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state")) / "teledrive"


def xdg_cache_home() -> Path:
    return Path(os.environ.get("TELEDRIVE_CACHE_HOME") or os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "teledrive"


def xdg_data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "teledrive"


def default_tdln_bin() -> str:
    found = shutil.which("tdln")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / "tdln"
    return str(candidate)


def profile_paths(profile: str = "default") -> Dict[str, Path]:
    """Return isolated XDG directories for a profile (never shares state across profiles)."""
    safe_profile = "".join(c for c in profile if c.isalnum() or c in ("-", "_")) or "default"
    if safe_profile == "default":
        cfg_dir = xdg_config_home()
        state_dir = xdg_state_home()
        cache_dir = xdg_cache_home()
        tdln_dir = Path(os.environ.get("TELEDRIVE_TDLN_DATA_DIR") or (xdg_data_home() / "tdln"))
        mount_dir = Path.home() / "TeleDrive"
    else:
        cfg_dir = xdg_config_home() / "profiles" / safe_profile
        state_dir = xdg_state_home() / "profiles" / safe_profile
        cache_dir = xdg_cache_home() / "profiles" / safe_profile
        tdln_dir = Path(os.environ.get("TELEDRIVE_TDLN_DATA_DIR") or (xdg_data_home() / "profiles" / safe_profile / "tdln"))
        mount_dir = Path.home() / f"TeleDrive-{safe_profile}"
    return {
        "config_dir": cfg_dir,
        "config_file": cfg_dir / "config.json",
        "credentials_file": cfg_dir / "credentials.env",
        "state_dir": state_dir,
        "catalog_db": state_dir / "catalog.sqlite",
        "state_db": state_dir / "state.sqlite",
        "staging_dir": state_dir / "staging",
        "downloads_dir": state_dir / "downloads",
        "manifests_dir": state_dir / "manifests",
        "logs_dir": state_dir / "logs",
        "log_file": state_dir / "logs" / "teledrive.log",
        "cache_dir": cache_dir,
        "tdln_data_dir": tdln_dir,
        "mountpoint": mount_dir,
    }


def default_config_path(profile: str = "default") -> Path:
    return profile_paths(profile)["config_file"]


@dataclass
class TeleDriveConfig:
    schema_version: int = CONFIG_SCHEMA_VERSION
    profile: str = "default"
    mountpoint: str = ""
    backend: str = "telegram_tdln"
    # Telegram / tdln settings
    tdln_bin: str = ""
    tdln_data_dir: str = ""
    tdln_namespace: str = "teledrive"
    target_chat: Optional[str] = None
    target_chat_title: Optional[str] = None
    default_topic_id: int = 1
    topic_map: Dict[str, int] = field(default_factory=dict)
    allow_public_destination: bool = False
    # Auth storage: "auto" (Secret Service first, refuse silent plaintext), "secret-service", or "file"
    credential_store: str = "secret-service"
    credentials_file: str = ""
    # Local workspace paths (all XDG-derived by default)
    state_dir: str = ""
    cache_dir: str = ""
    staging_dir: str = ""
    downloads_dir: str = ""
    manifests_dir: str = ""
    log_path: str = ""
    catalog_db_path: str = ""
    state_db_path: str = ""
    # Limits & sync behavior
    cache_max_bytes: int = DEFAULT_CACHE_MAX_BYTES
    max_single_file_bytes: int = DEFAULT_MAX_SINGLE_FILE_BYTES
    verify_cache_on_open: bool = False
    verify_cache_max_bytes: int = 50 * 1024 * 1024  # 50 MiB if verify_cache_on_open=True
    stale_temp_ttl_hours: int = 24
    topic_refresh_ttl_seconds: int = 300
    sync_enabled: bool = True
    sync_interval_seconds: int = 20
    sync_batch_size: int = 30
    sync_backoff_max_seconds: int = 300
    worker_retry_base_seconds: int = 5
    worker_retry_max_seconds: int = 300
    worker_max_retries: int = 8
    connectivity_host: str = "149.154.167.41"  # Public Telegram DC2 IP
    connectivity_port: int = 443
    connectivity_timeout_seconds: float = 2.0
    notifications_enabled: bool = True
    allowed_dirs: List[str] = field(default_factory=list)
    allow_remote_delete: bool = False  # Safety invariant: disabled by default

    def __post_init__(self) -> None:
        paths = profile_paths(self.profile)
        if not self.mountpoint:
            self.mountpoint = str(paths["mountpoint"])
        if not self.tdln_bin:
            self.tdln_bin = default_tdln_bin()
        if not self.tdln_data_dir:
            self.tdln_data_dir = str(paths["tdln_data_dir"])
        if self.tdln_namespace == "teledrive" and self.profile != "default":
            self.tdln_namespace = f"teledrive-{self.profile}"
        if not self.credentials_file:
            self.credentials_file = str(paths["credentials_file"])
        if not self.state_dir:
            self.state_dir = str(paths["state_dir"])
        if not self.cache_dir:
            self.cache_dir = str(paths["cache_dir"])
        if not self.staging_dir:
            self.staging_dir = str(paths["staging_dir"])
        if not self.downloads_dir:
            self.downloads_dir = str(paths["downloads_dir"])
        if not self.manifests_dir:
            self.manifests_dir = str(paths["manifests_dir"])
        if not self.log_path:
            self.log_path = str(paths["log_file"])
        if not self.catalog_db_path:
            self.catalog_db_path = str(paths["catalog_db"])
        if not self.state_db_path:
            self.state_db_path = str(paths["state_db"])

    @property
    def mount_path(self) -> Path:
        return Path(self.mountpoint).expanduser()

    @property
    def state_path(self) -> Path:
        return Path(self.state_dir).expanduser()

    @property
    def cache_path(self) -> Path:
        return Path(self.cache_dir).expanduser()

    @property
    def staging_path(self) -> Path:
        return Path(self.staging_dir).expanduser()

    @property
    def downloads_path(self) -> Path:
        return Path(self.downloads_dir).expanduser()

    @property
    def manifests_path(self) -> Path:
        return Path(self.manifests_dir).expanduser()

    @property
    def log_file(self) -> Path:
        return Path(self.log_path).expanduser()

    @property
    def catalog_db(self) -> Path:
        return Path(self.catalog_db_path).expanduser()

    @property
    def state_db(self) -> Path:
        return Path(self.state_db_path).expanduser()

    @property
    def tdln_data_path(self) -> Path:
        return Path(self.tdln_data_dir).expanduser()

    @property
    def credentials_path(self) -> Path:
        return Path(self.credentials_file).expanduser()

    def ensure_dirs(self) -> None:
        roots = (
            (self.state_path, xdg_state_home()),
            (self.cache_path, xdg_cache_home()),
            (self.staging_path, self.state_path),
            (self.downloads_path, self.state_path),
            (self.manifests_path, self.state_path),
            (self.log_file.parent, self.state_path),
            (self.tdln_data_path, xdg_data_home()),
        )
        for d, stop in roots:
            # Walk up only when d is strictly inside the known TeleDrive XDG root.
            try:
                d.resolve().relative_to(stop.resolve())
                ensure_private_dir(d, stop_at=stop)
            except ValueError:
                ensure_private_dir(d, stop_at=None)
        self.mount_path.mkdir(parents=True, exist_ok=True)


def load_config(path: Optional[Path] = None, profile: str = "default") -> TeleDriveConfig:
    cfg_path = path or default_config_path(profile)
    if not cfg_path.exists():
        return TeleDriveConfig(profile=profile)
    with cfg_path.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)
    known = set(TeleDriveConfig.__dataclass_fields__.keys())
    filtered = {k: v for k, v in raw.items() if k in known}
    filtered.setdefault("profile", profile)
    cfg = TeleDriveConfig(**filtered)
    # Safety invariant: never auto-enable destructive remote deletion.
    cfg.allow_remote_delete = False
    return cfg


def save_config(cfg: TeleDriveConfig, path: Optional[Path] = None) -> Path:
    cfg_path = path or default_config_path(cfg.profile)
    cfg_root = xdg_config_home()
    try:
        cfg_path.parent.resolve().relative_to(cfg_root.resolve())
        ensure_private_dir(cfg_path.parent, stop_at=cfg_root)
    except ValueError:
        ensure_private_dir(cfg_path.parent, stop_at=None)
    if cfg_path.exists():
        backup = cfg_path.with_suffix(".json.bak")
        backup.write_bytes(cfg_path.read_bytes())
        tighten_private_perms(backup, is_dir=False)
    tmp = cfg_path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(asdict(cfg), fh, indent=2, sort_keys=True)
        fh.write("\n")
    tighten_private_perms(tmp, is_dir=False)
    os.replace(tmp, cfg_path)
    return cfg_path
