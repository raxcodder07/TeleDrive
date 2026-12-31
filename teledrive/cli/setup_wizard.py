"""Interactive first-run setup wizard (`teledrive setup`)."""

from __future__ import annotations

import getpass
import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from ..auth.credentials import (
    CredentialError,
    secret_service_available,
    store_credentials,
)
from ..backends.destination import assess_destination
from ..backends.telegram_tdln import TelegramTdlnBackend
from ..config.settings import (
    TeleDriveConfig,
    default_config_path,
    load_config,
    save_config,
)
from ..core.paths import human_bytes


def _prompt(text: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    val = input(f"{text}{suffix}: ").strip()
    return val or default


def _parse_size(spec: str) -> int:
    s = spec.strip().upper()
    for suffix, mult in (
        ("GIB", 1024**3), ("GB", 1000**3), ("G", 1024**3),
        ("MIB", 1024**2), ("MB", 1000**2), ("M", 1024**2),
        ("B", 1),
    ):
        if s.endswith(suffix):
            return int(float(s[: -len(suffix)].strip()) * mult)
    return int(s)


def run_setup(
    profile: str = "default",
    config_path: Optional[Path] = None,
    credential_store_override: Optional[str] = None,
    allow_public: bool = False,
) -> int:
    cfg_path = config_path or default_config_path(profile)
    cfg = load_config(cfg_path, profile=profile)
    print(f"\n=== TeleDrive Setup Wizard (profile: {profile}) ===\n")

    # 1. Verify external tdln binary
    tdln_bin = shutil.which("tdln") or cfg.tdln_bin
    if not Path(tdln_bin).is_file():
        print(f"ERROR: External `tdln` CLI not found at {tdln_bin}.")
        print("Install `tdln >= 0.2.6` (AGPL-3.0-only) from:")
        print("  https://github.com/beautifulrem/tdl-next/releases")
        print("Or re-run `scripts/install.sh --install-tdln` (verifies SHA-256).")
        return 1
    cfg.tdln_bin = tdln_bin
    cfg.ensure_dirs()
    print(f"[1/5] Found tdln: {tdln_bin}")
    print(f"      Isolated data dir: {cfg.tdln_data_path} (ns={cfg.tdln_namespace})")

    # 2. Credential storage (Secret Service primary; explicit opt-in file fallback)
    ss_ok = secret_service_available()
    if credential_store_override:
        chosen_store = credential_store_override
    elif ss_ok:
        chosen_store = "secret-service"
        print("[2/5] Secret Service (libsecret / GNOME Keyring) detected.")
    else:
        print("[2/5] Secret Service (gir1.2-secret-1) is unavailable.")
        print("      Install gir1.2-secret-1 for encrypted storage, OR explicitly opt in to a 0600 file.")
        ans = _prompt("Use explicit 0600 plaintext credentials file fallback? (yes/no)", "no").lower()
        if ans not in ("yes", "y"):
            print("Setup cancelled (refusing to store credentials in plaintext without explicit opt-in).")
            return 1
        chosen_store = "file"
    cfg.credential_store = chosen_store

    set_api = _prompt("Configure personal Telegram api_id / api_hash from my.telegram.org? (Y/n)", "y").lower()
    if set_api in ("y", "yes"):
        print("      Create an app at https://my.telegram.org/ -> API development tools.")
        api_id = _prompt("      App api_id (numeric)")
        api_hash = getpass.getpass("      App api_hash (hidden): ").strip()
        if not api_id.isdigit() or len(api_hash) < 16:
            print("ERROR: Invalid api_id or api_hash format.")
            return 1
        try:
            used = store_credentials(
                profile=profile,
                store_mode=chosen_store,
                credentials_path=cfg.credentials_path,
                values={"TDLN_API_ID": api_id, "TDLN_API_HASH": api_hash},
            )
            print(f"      Credentials saved securely via: {used}")
        except CredentialError as exc:
            print(f"ERROR: {exc}")
            return 1

    # Save interim config so backend loads cleanly.
    save_config(cfg, cfg_path)
    backend = TelegramTdlnBackend(cfg)

    # 3. Interactive Telegram sign-in if not already authenticated
    health = backend.health()
    if not health["authenticated"]:
        print("\n[3/5] Signing in to Telegram via QR code (link on phone: Settings -> Devices -> Link Desktop Device)...")
        env = backend._build_env()
        rc = subprocess.call([cfg.tdln_bin, "login", "-T", "qr"], env=env)
        if rc != 0:
            print("ERROR: Telegram sign-in failed or was cancelled.")
            return 1
    else:
        print(f"[3/5] Already authenticated in namespace '{cfg.tdln_namespace}'.")

    # 4. Discover & validate private forum-enabled supergroup
    print("\n[4/5] Scanning Telegram chats for forum-enabled supergroups...")
    chats = backend.list_chats(max_count=200)
    assessments = [assess_destination(ch) for ch in chats]
    supported = [a for a in assessments if a.supported]
    if not supported:
        print("No compatible forum-enabled supergroup found yet.")
        print("In Telegram:")
        print("  1. Create a NEW group (keep it PRIVATE, no other members/invite links).")
        print("  2. Group Settings -> Edit -> toggle Topics ON (upgrades to supergroup).")
        print("  3. Create at least one topic (e.g. Documents), then re-run `teledrive setup`.")
        return 1

    print("\nCompatible forum-enabled supergroups:")
    for idx, a in enumerate(supported, 1):
        vis = "PUBLIC (!)" if a.is_public else "private"
        tlist = ", ".join(f"{t['title']} ({t['id']})" for t in a.topics[:5])
        print(f"  [{idx}] {a.title} | target={a.target} | {vis} | topics: {tlist}")

    choice = _prompt(f"Select destination [1-{len(supported)}]", "1")
    try:
        selected = supported[int(choice) - 1]
    except (ValueError, IndexError):
        print("ERROR: Invalid selection.")
        return 1

    # Re-run with live read/export permission probe before accepting.
    raw_chat = next(ch for ch in chats if str(ch.get("target")) == selected.target)
    verified = assess_destination(raw_chat, export_probe=backend.probe_export_permission)
    if not verified.supported:
        print(f"ERROR: Destination failed validation: {verified.reason}")
        return 1
    if verified.requires_public_confirm and not allow_public:
        print(f"\n{verified.reason}")
        ok = _prompt("Proceed with a PUBLIC supergroup anyway? (yes/no)", "no").lower()
        if ok not in ("yes", "y"):
            print("Cancelled. Make the group private and re-run `teledrive setup`.")
            return 1
        cfg.allow_public_destination = True

    cfg.target_chat = verified.target
    cfg.target_chat_title = verified.title
    cfg.topic_map = {t["title"]: int(t["id"]) for t in verified.topics}
    cfg.default_topic_id = int(verified.topics[0]["id"])
    for t in verified.topics:
        if t["title"].lower() == "general" or t["id"] == 1:
            cfg.default_topic_id = int(t["id"])
            break

    # 5. Local mountpoint & cache limit
    print("\n[5/5] Local workspace settings:")
    cfg.mountpoint = _prompt("Mountpoint", cfg.mountpoint)
    cache_in = _prompt("Cache limit (e.g. 5GiB, 10GiB, 500MiB)", human_bytes(cfg.cache_max_bytes).replace(" ", ""))
    cfg.cache_max_bytes = _parse_size(cache_in)
    cfg.ensure_dirs()
    saved = save_config(cfg, cfg_path)

    print(f"\nSetup complete! Saved config to: {saved}")
    print(f"  Destination: {cfg.target_chat_title} ({cfg.target_chat})")
    print(f"  Mountpoint:  {cfg.mountpoint}")
    print(f"  Cache limit: {human_bytes(cfg.cache_max_bytes)}")
    print("\nNext steps:")
    print("  teledrive install-desktop   # enable systemd --user auto-mount")
    print("  teledrive mount             # mount ~/TeleDrive now")
    print("  teledrive status            # verify health, topics, sync")
    return 0
