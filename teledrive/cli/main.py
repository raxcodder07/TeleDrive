"""CLI entry point for TeleDrive."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .. import __version__
from .commands import dispatch


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="teledrive",
        description="TeleDrive: lightweight FUSE3 Telegram cloud drive for Linux",
    )
    p.add_argument("--version", action="version", version=f"TeleDrive {__version__}")
    p.add_argument("--profile", default="default", help="Isolated profile name (default: default)")
    p.add_argument("--config", type=Path, default=None, help="Explicit path to config.json")
    p.add_argument("--json", action="store_true", help="Emit structured JSON output")

    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("setup", help="Interactive first-run configuration wizard")
    sp.add_argument("--credential-store", choices=("secret-service", "file"), default=None)
    sp.add_argument("--allow-public", action="store_true")

    mp = sub.add_parser("mount", help="Mount TeleDrive FUSE3 filesystem")
    mp.add_argument("--foreground", action="store_true")
    mp.add_argument("--debug", action="store_true")

    sub.add_parser("unmount", help="Safely unmount TeleDrive")
    sub.add_parser("status", help="Show mount, network, topics, sync, queue, and cache status")

    doc = sub.add_parser("doctor", help="Inspect tdln health, keyring, DBs, and stale temp files")
    doc.add_argument("--clean-temp", action="store_true", help="Remove stale download staging dirs older than TTL")

    sub.add_parser("backup-db", help="Create WAL-safe online backups of catalog and state SQLite DBs")

    stp = sub.add_parser("storage", help="Show local storage usage and inspect file locations")
    st_sub = stp.add_subparsers(dest="storage_cmd", required=False)
    si = st_sub.add_parser("inspect")
    si.add_argument("file_id")

    qp = sub.add_parser("queue", help="Inspect or retry persistent upload queue")
    q_sub = qp.add_subparsers(dest="queue_cmd", required=False)
    q_sub.add_parser("ls")
    qr = q_sub.add_parser("retry")
    qr.add_argument("job_id", nargs="?")

    rf = sub.add_parser("refresh", help="Discover topics and index new remote Telegram files")
    rf.add_argument("--limit", type=int, default=30)

    cp = sub.add_parser("cache", help="Inspect or safely clean local cache")
    c_sub = cp.add_subparsers(dest="cache_cmd", required=True)
    c_sub.add_parser("inspect")
    cc = c_sub.add_parser("clean")
    cc.add_argument("--confirm", action="store_true")
    ce = c_sub.add_parser("evict")
    ce.add_argument("file_id")
    ce.add_argument("--confirm", action="store_true")

    lp = sub.add_parser("ls", help="List catalogued files")
    lp.add_argument("--folder")

    srp = sub.add_parser("search", help="Search catalog metadata")
    srp.add_argument("query")
    srp.add_argument("--folder")

    up = sub.add_parser("upload", help="Upload a file directly via the backend")
    up.add_argument("path", type=Path)
    up.add_argument("--folder", default="General")
    up.add_argument("--topic", type=int)
    up.add_argument("--caption")
    up.add_argument("--dry-run", action="store_true")

    dl = sub.add_parser("download", help="Download a file by ID and verify SHA-256")
    dl.add_argument("file_id")
    dl.add_argument("-o", "--dest", type=Path)
    dl.add_argument("--no-cache", action="store_true")
    dl.add_argument("--no-verify", action="store_true")
    dl.add_argument("--overwrite", action="store_true")

    vp = sub.add_parser("verify", help="Verify local cache/download SHA-256 against catalog")
    vp.add_argument("file_id")

    ep = sub.add_parser("export-manifest", help="Export catalog to portable JSON")
    ep.add_argument("-o", "--output", type=Path)

    id_p = sub.add_parser("install-desktop", help="Install systemd --user auto-mount service")
    id_p.add_argument("--with-bookmark", action="store_true", help="Also add a GTK sidebar bookmark")

    sub.add_parser("uninstall-desktop", help="Remove systemd --user service and optional bookmark")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return dispatch(args)


if __name__ == "__main__":
    sys.exit(main())
