"""CLI command implementations for TeleDrive."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, List, Optional

from ..backends.base import StorageError
from ..backends.telegram_tdln import TelegramTdlnBackend
from ..config.settings import TeleDriveConfig, default_config_path, load_config, save_config
from ..core.db import backup_database
from ..core.paths import human_bytes, sha256_file
from ..core.service import TeleDriveService


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _is_mounted(mountpoint: Path) -> bool:
    target = str(mountpoint.resolve())
    try:
        with open("/proc/mounts", "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split(" ")
                if len(parts) >= 2 and parts[1] == target:
                    return True
    except OSError:
        pass
    return False


def _unit_name(profile: str) -> str:
    return "teledrive.service" if profile == "default" else f"teledrive-{profile}.service"


def _add_gtk_bookmark(mountpoint: Path, label: str = "TeleDrive") -> bool:
    bm_path = Path.home() / ".config" / "gtk-3.0" / "bookmarks"
    bm_path.parent.mkdir(parents=True, exist_ok=True)
    uri = f"file://{mountpoint.resolve()}"
    existing = bm_path.read_text(encoding="utf-8").splitlines() if bm_path.exists() else []
    if any(ln.startswith(uri) for ln in existing):
        return False
    existing.append(f"{uri} {label}")
    bm_path.write_text("\n".join(existing) + "\n", encoding="utf-8")
    return True


def _remove_gtk_bookmark(mountpoint: Path) -> bool:
    bm_path = Path.home() / ".config" / "gtk-3.0" / "bookmarks"
    if not bm_path.exists():
        return False
    uri = f"file://{mountpoint.resolve()}"
    lines = bm_path.read_text(encoding="utf-8").splitlines()
    new_lines = [ln for ln in lines if not ln.startswith(uri)]
    if len(new_lines) == len(lines):
        return False
    bm_path.write_text("\n".join(new_lines) + ("\n" if new_lines else ""), encoding="utf-8")
    return True


def _render_systemd_unit(cfg: TeleDriveConfig, cfg_path: Path) -> str:
    bin_path = shutil.which("teledrive") or sys.executable
    if Path(bin_path).name == "teledrive":
        exec_start = f"{bin_path} --profile {cfg.profile} --config {cfg_path} mount --foreground"
    else:
        exec_start = f"{sys.executable} -m teledrive --profile {cfg.profile} --config {cfg_path} mount --foreground"
    fusermount = shutil.which("fusermount3") or "/usr/bin/fusermount3"
    local_bin = str(Path.home() / ".local" / "bin")
    return f"""[Unit]
Description=TeleDrive Telegram FUSE3 Virtual Filesystem ({cfg.profile})
After=graphical-session.target network-online.target
Wants=network-online.target

[Service]
Type=simple
Environment="PATH={local_bin}:/usr/local/bin:/usr/bin:/bin"
ExecStart={exec_start}
ExecStop={fusermount} -u {cfg.mount_path}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
"""


def _print_records(records: List[Any]) -> None:
    if not records:
        print("(no files)")
        return
    print(f"{'ID':<13} {'FOLDER':<14} {'SIZE':>10}  {'MSG':>8}  {'CACHE':<5}  NAME")
    print("-" * 78)
    for r in records:
        msg = str(r.remote_message_id) if r.remote_message_id is not None else "-"
        cached = "yes" if (r.cache_path and Path(r.cache_path).is_file()) else "no"
        sz = human_bytes(r.size_bytes) if r.size_bytes > 0 else "unknown"
        print(f"{r.id:<13} {r.folder[:14]:<14} {sz:>10}  {msg:>8}  {cached:<5}  {r.filename}")


def dispatch(args: Any) -> int:
    cfg_path = args.config or default_config_path(args.profile)
    cfg = load_config(cfg_path, profile=args.profile)

    if args.command == "setup":
        from .setup_wizard import run_setup
        return run_setup(
            profile=args.profile,
            config_path=cfg_path,
            credential_store_override=args.credential_store,
            allow_public=args.allow_public,
        )

    if args.command == "unmount":
        mp = cfg.mount_path
        if not _is_mounted(mp):
            print(f"{mp} is not mounted.")
            return 0
        fusermount = shutil.which("fusermount3") or "fusermount3"
        res = subprocess.run([fusermount, "-u", str(mp)], capture_output=True, text=True, check=False)
        if res.returncode != 0:
            res2 = subprocess.run([fusermount, "-uz", str(mp)], capture_output=True, text=True, check=False)
            if res2.returncode != 0:
                print(f"ERROR unmounting {mp}: {res.stderr.strip()} {res2.stderr.strip()}", file=sys.stderr)
                return 1
        print(f"Unmounted {mp}")
        return 0

    if args.command == "mount":
        from mfusepy import FUSE
        from ..filesystem.fuse_fs import TeleDriveFS

        cfg.ensure_dirs()
        mp = cfg.mount_path
        if _is_mounted(mp):
            print(f"TeleDrive is already mounted at {mp}")
            return 0
        if not args.foreground:
            unit = Path.home() / ".config" / "systemd" / "user" / _unit_name(cfg.profile)
            if unit.exists():
                return subprocess.run(["systemctl", "--user", "start", _unit_name(cfg.profile)], check=False).returncode
            subprocess.Popen(
                [sys.executable, "-m", "teledrive", "--profile", cfg.profile, "--config", str(cfg_path), "mount", "--foreground"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            )
            print(f"Starting TeleDrive at {mp} ...")
            return 0
        svc = TeleDriveService(cfg)
        svc.discover_topics(force=False)
        fs = TeleDriveFS(svc)
        FUSE(
            fs, str(mp), foreground=True, nothreads=False, allow_other=False,
            fsname=f"TeleDrive-{cfg.profile}" if cfg.profile != "default" else "TeleDrive",
            subtype="teledrive", debug=args.debug,
        )
        return 0

    if args.command == "install-desktop":
        cfg.ensure_dirs()
        if not cfg_path.exists():
            save_config(cfg, cfg_path)
        unit_dir = Path.home() / ".config" / "systemd" / "user"
        unit_dir.mkdir(parents=True, exist_ok=True)
        unit_file = unit_dir / _unit_name(cfg.profile)
        unit_file.write_text(_render_systemd_unit(cfg, cfg_path), encoding="utf-8")
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        subprocess.run(["systemctl", "--user", "enable", _unit_name(cfg.profile)], check=False)
        bm_added = _add_gtk_bookmark(cfg.mount_path) if args.with_bookmark else False
        print(f"Installed & enabled systemd user unit: {unit_file}")
        if args.with_bookmark:
            print(f"Sidebar bookmark added: {bm_added}")
        else:
            print("No duplicate GTK bookmark added (GNOME Files shows mounted FUSE volume automatically; pass --with-bookmark to add one).")
        return 0

    if args.command == "uninstall-desktop":
        subprocess.run(["systemctl", "--user", "disable", "--now", _unit_name(cfg.profile)], check=False)
        unit_file = Path.home() / ".config" / "systemd" / "user" / _unit_name(cfg.profile)
        if unit_file.exists():
            unit_file.unlink()
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        removed_bm = _remove_gtk_bookmark(cfg.mount_path)
        print(f"Removed systemd unit ({_unit_name(cfg.profile)}); bookmark_removed={removed_bm}.")
        return 0

    svc = TeleDriveService(cfg)
    try:
        if args.command == "doctor":
            health = svc.backend.health()
            cleaned = svc.cleanup_stale_temp() if args.clean_temp else {"removed": 0}
            out = {"profile": cfg.profile, "config_path": str(cfg_path), "backend": health, "stale_temp_cleaned": cleaned}
            _print_json(out)
            return 0

        if args.command == "backup-db":
            backups = []
            for p in (cfg.catalog_db, cfg.state_db):
                if p.is_file():
                    backups.append(str(backup_database(p, cfg.manifests_path / "backups")))
            _print_json({"backups": backups})
            return 0

        if args.command == "status":
            st = svc.get_status()
            if args.json:
                _print_json(st)
            else:
                qc = st["queue_counts"]
                rt = st["runtime"]
                last_sync = rt.get("last_refresh_at", {}).get("value", "never")
                print(f"Profile:     {st['profile']}")
                print(f"Mountpoint:  {st['mountpoint']} ({'MOUNTED' if st['mounted'] else 'not mounted'})")
                print(f"Network:     {'ONLINE' if st['online'] else 'OFFLINE'}")
                print(f"Topics:      {', '.join(t['title'] for t in st['topics']) or '(none)'}")
                print(f"Queue:       queued={qc.get('queued',0)} uploading={qc.get('uploading',0)} verify={qc.get('needs_verification',0)} completed={qc.get('completed',0)} failed={qc.get('failed',0)}")
                print(f"Last sync:   {last_sync} (auto every {cfg.sync_interval_seconds}s)")
                print(f"Cache:       {st['cache']['used_human']} / {human_bytes(cfg.cache_max_bytes)} ({st['cache']['tracked_count']} tracked)")
                print("Remote del:  DISABLED (safe mode)")
            return 0

        if args.command == "storage":
            if args.storage_cmd == "inspect":
                try:
                    info = svc.inspect_file(args.file_id)
                except FileNotFoundError as exc:
                    if args.json:
                        _print_json({"error": str(exc)})
                    else:
                        print(f"ERROR: {exc}", file=sys.stderr)
                    return 1
                if args.json:
                    _print_json(info)
                else:
                    sz = human_bytes(info["size_bytes"]) if info["size_known"] else "unknown (populates on first download)"
                    print(f"File ID:          {info['file_id'] or '(not uploaded yet)'}")
                    print(f"Display filename: {info['display_filename']}")
                    print(f"Original name:    {info['original_filename']}")
                    print(f"Virtual folder:   /{info['virtual_dir']}")
                    print(f"Telegram topic:   {info['telegram_topic']} (id={info['telegram_topic_id']})")
                    print(f"Remote msg ID:    {info['remote_message_id'] if info['remote_message_id'] is not None else '(none)'}")
                    print(f"Remote verified:  {info['remote_verified']}")
                    print(f"SHA-256:          {info['sha256']}")
                    print(f"Size:             {sz}")
                    print(f"Upload status:    {info['upload_status']}" + (f" (job={info['queue_job_id']})" if info["queue_job_id"] else ""))
                    print(f"Upload marker:    {info['upload_marker'] or '(none)'}")
                    print(f"Staging path:     {info['staging_path'] or '(none)'}")
                    print(f"Cache path:       {info['cache_path'] or '(not cached)'}")
                return 0
            rep = svc.get_storage_report()
            if args.json:
                _print_json(rep)
            else:
                dest = rep["telegram_destination"]
                c = rep["cache"]
                sg = rep["staging"]
                q = rep["queue"]
                cat = rep["catalog"]
                d = rep["disk"]
                print(f"Mountpoint:        {rep['mountpoint']} ({'MOUNTED' if rep['mounted'] else 'not mounted'})")
                print(f"Telegram dest:     {dest['title'] or '(unset)'} ({dest['chat_id'] or '-'}, {len(dest['topics'])} topics)")
                print(f"Staging used:      {human_bytes(sg['used_bytes'])} ({sg['file_count']} file(s)) at {rep['paths']['staging_dir']}")
                print(f"Cache used:        {human_bytes(c['used_bytes'])} / {human_bytes(cfg.cache_max_bytes)} ({c['tracked_count']} tracked, {c['orphan_count']} orphan)")
                print(f"Upload queue:      queued={q.get('queued',0)} active={q.get('uploading',0)} verify={q.get('needs_verification',0)} failed={q.get('failed',0)} completed={q.get('completed',0)}")
                print(f"Remote verified:   {cat['remotely_verified_files']} / {cat['total_files']} catalogued")
                print(f"TeleDrive disk:    {human_bytes(d['teledrive_unique_used_bytes'])} unique")
                print(f"Free space:        {human_bytes(d['partition_free_bytes'])} / {human_bytes(d['partition_total_bytes'])}")
            return 0

        if args.command == "queue":
            if args.queue_cmd == "retry":
                print(f"Re-queued {svc.state.retry_failed(args.job_id)} failed job(s) for marker verification.")
                return 0
            jobs = svc.state.list_jobs(limit=50)
            if args.json:
                _print_json([j.to_dict() for j in jobs])
            else:
                if not jobs:
                    print("(queue empty)")
                for j in jobs:
                    print(f"{j.id}  {j.state:<19}  att={j.attempts}  {j.virtual_dir}/{j.filename}  err={j.last_error or '-'}")
            return 0

        if args.command == "refresh":
            _print_json(svc.refresh_remote(limit=args.limit))
            return 0

        if args.command == "cache":
            if args.cache_cmd == "inspect":
                _print_json(svc.backend.cache_status())
            elif args.cache_cmd == "evict":
                _print_json(svc.backend.cache.evict_file(args.file_id, dry_run=not args.confirm, pinned_ids=svc.pinned_reader_ids()))
            else:
                _print_json(svc.backend.cache.clean(target_bytes=cfg.cache_max_bytes, dry_run=not args.confirm, pinned_ids=svc.pinned_reader_ids()))
            return 0

        if args.command == "ls":
            recs = svc.backend.list_files(folder=args.folder)
            _print_json([r.to_dict() for r in recs]) if args.json else _print_records(recs)
            return 0

        if args.command == "search":
            recs = svc.backend.search(args.query, folder=args.folder)
            _print_json([r.to_dict() for r in recs]) if args.json else _print_records(recs)
            return 0

        if args.command == "upload":
            res = svc.backend.upload(args.path, folder=args.folder, topic_id=args.topic, caption=args.caption, dry_run=args.dry_run)
            _print_json(res)
            return 0

        if args.command == "download":
            res = svc.backend.download(args.file_id, destination=args.dest, use_cache=not args.no_cache, verify=not args.no_verify, overwrite=args.overwrite)
            _print_json(res)
            return 0

        if args.command == "verify":
            rec = svc.backend.metadata(args.file_id)
            if not rec:
                raise StorageError(f"File not found: {args.file_id}", code="not_found")
            checks = {}
            for label, ps in (("cache", rec.cache_path), ("downloaded", rec.downloaded_path)):
                if ps and Path(ps).is_file():
                    actual = sha256_file(Path(ps))
                    checks[label] = {"path": ps, "sha256": actual, "match": (actual == rec.sha256) if rec.sha256 else None}
            _print_json({"id": rec.id, "expected_sha256": rec.sha256, "checks": checks})
            return 1 if any(v["match"] is False for v in checks.values()) else 0

        if args.command == "export-manifest":
            out_path = args.output or (cfg.manifests_path / "manifest.json")
            saved = svc.backend.catalog.export_json(out_path)
            print(f"Exported manifest to {saved}")
            return 0
    except (StorageError, PermissionError, KeyError, RuntimeError, FileNotFoundError) as exc:
        if args.json:
            _print_json({"error": str(exc), "code": getattr(exc, "code", "error")})
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0
