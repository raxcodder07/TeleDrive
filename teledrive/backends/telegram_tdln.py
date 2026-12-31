"""Telegram storage backend wrapping the external `tdln` CLI (v0.2.6+ contract)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..auth.credentials import load_credentials
from ..cache.manager import CacheManager
from ..config.settings import TeleDriveConfig
from ..core.catalog import Catalog
from ..core.db import tighten_private_perms
from ..core.logging import setup_logger
from ..core.models import FileRecord, utc_now_iso
from ..core.paths import (
    assert_not_symlink,
    collision_safe_path,
    sanitize_filename,
    sha256_file,
)
from .base import StorageBackend, StorageError

_MSG_ID_RE = re.compile(r"/(\d+)(?:\?.*)?$")
_VERSION_RE = re.compile(r"Version:\s*(\d+)\.(\d+)\.(\d+)")
MIN_TDLN_VERSION = (0, 2, 6)


def parse_json_output(stdout: str) -> Any:
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        objs = []
        for line in text.splitlines():
            ln = line.strip()
            if not ln:
                continue
            try:
                objs.append(json.loads(ln))
            except json.JSONDecodeError:
                continue
        if objs:
            return objs if len(objs) > 1 else objs[0]
        return None


def parse_json_error(stderr: str, exit_code: int = 1) -> Tuple[str, str, bool]:
    """Parse tdln v0.2.6 `--json-errors` final stderr line."""
    lines = [ln.strip() for ln in (stderr or "").splitlines() if ln.strip()]
    for ln in reversed(lines):
        if ln.startswith("{"):
            try:
                obj = json.loads(ln)
                if obj.get("type") == "error":
                    msg = str(obj.get("message") or obj.get("code") or "tdln error")
                    hint = obj.get("hint")
                    if hint:
                        msg = f"{msg} ({hint})"
                    code = str(obj.get("code") or obj.get("category") or "tdln_error")
                    retryable = bool(obj.get("retryable", exit_code == 4))
                    return msg, code, retryable
            except json.JSONDecodeError:
                continue
    tail = "\n".join(lines[-5:]) if lines else f"tdln command failed (exit {exit_code})"
    # Exit code 4 = network/rate-limit (verified in tdln v0.2.6 docs/cli.md).
    return tail, "tdln_error", exit_code == 4


def extract_message_id(item: Dict[str, Any]) -> Optional[int]:
    sent_ids = item.get("sent_message_ids")
    if isinstance(sent_ids, list) and sent_ids:
        first = sent_ids[0]
        if isinstance(first, int) and first > 0:
            return first
        if isinstance(first, str) and first.isdigit():
            return int(first)
    for key in ("message_id", "msg_id", "id"):
        val = item.get(key)
        if isinstance(val, int) and val > 0:
            return val
        if isinstance(val, str) and val.isdigit():
            return int(val)
    for key in ("url", "link", "message_url"):
        val = item.get(key)
        if isinstance(val, str):
            m = _MSG_ID_RE.search(val)
            if m:
                return int(m.group(1))
    return None


def parse_tdln_version(text: str) -> Optional[Tuple[int, int, int]]:
    m = _VERSION_RE.search(text or "")
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


class TelegramTdlnBackend(StorageBackend):
    """Isolated Telegram backend calling external `tdln` with strict security guards."""

    def __init__(self, config: TeleDriveConfig) -> None:
        self.config = config
        self.config.ensure_dirs()
        self._creds = load_credentials(
            profile=self.config.profile,
            store_mode=self.config.credential_store,
            credentials_path=self.config.credentials_path,
        )
        self.logger = setup_logger(self.config.log_file, name="teledrive", secrets=self._creds.values())
        self.catalog = Catalog(self.config.catalog_db)
        self.cache = CacheManager(self.config.cache_path, self.config.cache_max_bytes, self.catalog)

    def _build_env(self) -> Dict[str, str]:
        env = os.environ.copy()
        env["TDLN_DATA_DIR"] = str(self.config.tdln_data_path)
        env["TDLN_DOWNLOAD_DIR"] = str(self.config.staging_path)
        env["TDLN_NS"] = self.config.tdln_namespace
        env["TDLN_NO_UPDATE_CHECK"] = "1"
        if self.config.allowed_dirs:
            env["TDLN_ALLOWED_DIRS"] = os.pathsep.join(self.config.allowed_dirs)
        if self.config.target_chat:
            env["TDLN_ALLOWED_CHATS"] = str(self.config.target_chat)
        # Inject secrets only into child environment (never logged or passed as CLI args).
        for key, value in self._creds.items():
            env[key] = value
        return env

    def _run_tdln(
        self,
        args: List[str],
        timeout: Optional[int] = None,
        allow_fail: bool = False,
        env_override: Optional[Dict[str, str]] = None,
    ) -> subprocess.CompletedProcess[str]:
        if not Path(self.config.tdln_bin).is_file():
            raise StorageError(
                f"External `tdln` binary not found at {self.config.tdln_bin}. "
                "Install tdln >= 0.2.6 (https://github.com/beautifulrem/tdl-next).",
                code="tdln_missing",
            )
        cmd = [self.config.tdln_bin, *args]
        self.logger.info("exec: %s", " ".join(cmd))
        env = self._build_env()
        if env_override:
            env.update(env_override)
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout, check=False)
        if proc.returncode != 0 and not allow_fail:
            msg, code, retryable = parse_json_error(proc.stderr, exit_code=proc.returncode)
            self.logger.error("tdln failed rc=%s code=%s retryable=%s msg=%s", proc.returncode, code, retryable, msg)
            raise StorageError(msg, code=code, retryable=retryable, exit_code=proc.returncode)
        return proc

    def _require_chat(self) -> str:
        if not self.config.target_chat:
            raise StorageError(
                "No target Telegram forum supergroup configured. Run: teledrive setup",
                code="not_configured",
            )
        return str(self.config.target_chat)

    def _resolve_topic(self, folder: str, topic_id: Optional[int]) -> int:
        if topic_id is not None:
            return int(topic_id)
        if folder in self.config.topic_map:
            return int(self.config.topic_map[folder])
        for k, v in self.config.topic_map.items():
            if k.lower() == folder.lower():
                return int(v)
        return int(self.config.default_topic_id)

    def version_info(self) -> Dict[str, Any]:
        exists = Path(self.config.tdln_bin).is_file()
        raw = ""
        parsed = None
        compatible = False
        if exists:
            proc = subprocess.run([self.config.tdln_bin, "version"], capture_output=True, text=True, check=False)
            raw = (proc.stdout or proc.stderr).strip()
            parsed = parse_tdln_version(raw)
            compatible = bool(parsed and parsed >= MIN_TDLN_VERSION)
        return {
            "path": self.config.tdln_bin,
            "installed": exists,
            "raw": raw.splitlines()[0] if raw else "",
            "version_tuple": parsed,
            "compatible": compatible,
        }

    def health(self) -> Dict[str, Any]:
        vi = self.version_info()
        accounts: List[Any] = []
        doctor: Any = None
        if vi["installed"]:
            ap = self._run_tdln(["account", "ls", "--json"], allow_fail=True)
            if ap.returncode == 0:
                parsed = parse_json_output(ap.stdout)
                if isinstance(parsed, list):
                    accounts = parsed
            dp = self._run_tdln(["doctor", "--json"], allow_fail=True)
            if dp.returncode == 0:
                doctor = parse_json_output(dp.stdout)
        return {
            "tdln": vi,
            "tdln_data_dir": str(self.config.tdln_data_path),
            "tdln_namespace": self.config.tdln_namespace,
            "credential_store": self.config.credential_store,
            "credentials_keys_loaded": sorted(self._creds.keys()),
            "authenticated": len(accounts) > 0,
            "accounts": accounts,
            "doctor": doctor,
            "target_chat": self.config.target_chat,
            "target_chat_title": self.config.target_chat_title,
            "topic_map": self.config.topic_map,
            "cache": self.cache.inspect(),
        }

    def list_chats(self, name_filter: Optional[str] = None, max_count: int = 200) -> List[Dict[str, Any]]:
        args = ["chat", "ls", "--max", str(max_count), "--json", "--json-errors"]
        if name_filter:
            args.extend(["--name", name_filter])
        proc = self._run_tdln(args, timeout=45)
        parsed = parse_json_output(proc.stdout)
        return parsed if isinstance(parsed, list) else []

    def probe_export_permission(self, chat_target: str) -> bool:
        """Verify live read/export permission on a destination before accepting it."""
        args = ["chat", "export", "-c", chat_target, "-T", "last", "-i", "1", "-o", "-", "--json-errors"]
        proc = self._run_tdln(args, timeout=30, allow_fail=True, env_override={"TDLN_ALLOWED_CHATS": chat_target})
        return proc.returncode == 0

    def list_files(self, folder: Optional[str] = None) -> List[FileRecord]:
        return self.catalog.list_files(folder=folder)

    def search(self, query: str, folder: Optional[str] = None) -> List[FileRecord]:
        return self.catalog.search(query=query, folder=folder)

    def metadata(self, file_id: str) -> Optional[FileRecord]:
        return self.catalog.get_file(file_id)

    def fetch_recent_messages(self, limit: int = 30, topic_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Single-call metadata-only export across topics (zero file bytes downloaded)."""
        chat = self._require_chat()
        args = [
            "chat", "export", "-c", chat,
            "-T", "last", "-i", str(int(limit)),
            "--with-content", "--raw", "-o", "-", "--json-errors",
        ]
        if topic_id is not None:
            args.extend(["--topic", str(int(topic_id))])
        proc = self._run_tdln(args, timeout=60)
        data = parse_json_output(proc.stdout)
        if isinstance(data, dict):
            return list(data.get("messages") or [])
        if isinstance(data, list):
            return data
        return []

    def find_message_by_marker(self, marker: str, topic_id: int, limit: int = 50) -> Optional[int]:
        """Search recent topic messages for a crash-recovery marker (raises on probe failure!)."""
        msgs = self.fetch_recent_messages(limit=limit, topic_id=topic_id)
        for msg in msgs:
            if not isinstance(msg, dict):
                continue
            text = str(msg.get("text") or msg.get("caption") or "")
            if marker in text:
                mid = extract_message_id(msg)
                if mid is not None:
                    return mid
        return None

    def upload(
        self,
        local_path: Path,
        folder: str = "General",
        topic_id: Optional[int] = None,
        caption: Optional[str] = None,
        dry_run: bool = False,
        notes: Optional[str] = None,
        file_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        # FIX: check symlink BEFORE resolving!
        raw_path = Path(local_path).expanduser()
        assert_not_symlink(raw_path, label="upload source")
        src = raw_path.resolve()
        if not src.is_file():
            raise StorageError(f"Source file does not exist: {src}", code="not_found")
        size = src.stat().st_size
        if size == 0:
            raise StorageError(f"Refusing to upload 0-byte file: {src}", code="empty_file")
        if size > self.config.max_single_file_bytes:
            raise StorageError(
                f"File size {size} B exceeds configured single-file limit ({self.config.max_single_file_bytes} B).",
                code="file_too_large",
            )

        chat = self._require_chat()
        resolved_topic = self._resolve_topic(folder, topic_id)
        digest = sha256_file(src)
        fid = file_id or self.catalog.new_id()
        safe_name = sanitize_filename(src.name)

        base_caption = caption.strip() if caption else safe_name
        marker = f"[teledrive:{fid} | sha256:{digest[:16]}]"
        full_caption = f"{base_caption}\n{marker}"

        args = [
            "up", "-p", str(src), "-c", chat,
            "--topic", str(resolved_topic),
            "--caption", full_caption,
            "--json", "--json-errors",
        ]
        if dry_run:
            args.append("--dry-run")

        proc = self._run_tdln(args)
        payload = parse_json_output(proc.stdout)

        if dry_run:
            return {
                "dry_run": True, "source": str(src), "folder": folder,
                "topic_id": resolved_topic, "size_bytes": size,
                "sha256": digest, "marker": marker, "tdln_result": payload,
            }

        msg_id: Optional[int] = None
        if isinstance(payload, dict):
            msg_id = extract_message_id(payload)
            if msg_id is None:
                for list_key in ("uploaded", "sent", "items", "files", "messages", "results"):
                    items = payload.get(list_key)
                    if isinstance(items, list) and items and isinstance(items[0], dict):
                        msg_id = extract_message_id(items[0])
                        if msg_id is not None:
                            break
        elif isinstance(payload, list) and payload and isinstance(payload[0], dict):
            msg_id = extract_message_id(payload[0])

        if msg_id is None:
            msg_id = self.find_message_by_marker(marker, resolved_topic, limit=30)

        rec = FileRecord(
            id=fid,
            filename=safe_name,
            extension=Path(safe_name).suffix.lower(),
            folder=folder,
            size_bytes=size,
            sha256=digest,
            uploaded_at=utc_now_iso(),
            backend="telegram_tdln",
            remote_chat=chat,
            remote_topic_id=resolved_topic,
            remote_message_id=msg_id,
            remote_available=msg_id is not None,
            local_source_path=str(src),
            cache_path=None,
            downloaded_path=None,
            caption=full_caption,
            last_accessed_at=utc_now_iso(),
            verified_at=utc_now_iso() if msg_id is not None else None,
            notes=notes,
        )
        self.catalog.add_file(rec)
        self.logger.info(
            "upload ok id=%s file=%s folder=%s topic=%s msg_id=%s bytes=%s sha256=%s",
            rec.id, rec.filename, folder, resolved_topic, msg_id, size, digest,
        )
        return {"dry_run": False, "record": rec.to_dict(), "marker": marker, "tdln_result": payload}

    def _build_message_url(self, remote_chat: str, remote_message_id: int) -> str:
        chat_str = str(remote_chat).strip()
        if chat_str.startswith("-100"):
            return f"https://t.me/c/{chat_str[4:]}/{remote_message_id}"
        if chat_str.startswith("@"):
            return f"https://t.me/{chat_str[1:]}/{remote_message_id}"
        raise StorageError(f"Unsupported chat target format: {remote_chat}", code="unsupported_chat_format")

    def download(
        self,
        file_id: str,
        destination: Optional[Path] = None,
        use_cache: bool = True,
        verify: bool = True,
        overwrite: bool = False,
    ) -> Dict[str, Any]:
        rec = self.catalog.get_file(file_id)
        if not rec:
            raise StorageError(f"File ID not found in catalog: {file_id}", code="not_found")

        dest_dir = destination.expanduser().resolve() if destination else self.config.downloads_path
        if dest_dir.suffix and not dest_dir.is_dir():
            final_path = dest_dir
            final_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            dest_dir.mkdir(parents=True, exist_ok=True)
            final_path = collision_safe_path(dest_dir, rec.filename, rec.id, rec.sha256)

        if use_cache:
            cached = self.cache.get_valid(rec, verify=verify)
            if cached:
                if final_path.resolve() != cached.resolve():
                    if final_path.exists() and not overwrite:
                        if rec.sha256 and sha256_file(final_path) != rec.sha256:
                            final_path = collision_safe_path(final_path.parent, rec.filename, rec.id, rec.sha256)
                    if not final_path.exists() or overwrite:
                        try:
                            if final_path.exists():
                                final_path.unlink()
                            os.link(cached, final_path)
                        except OSError:
                            shutil.copy2(cached, final_path)
                self.catalog.update_fields(rec.id, downloaded_path=str(final_path), last_accessed_at=utc_now_iso())
                return {
                    "id": rec.id, "source": "cache", "path": str(final_path),
                    "sha256_verified": verify, "sha256": rec.sha256,
                }

        if rec.remote_message_id is None:
            raise StorageError(f"File {rec.id} has no recorded Telegram message_id.", code="missing_remote_id")

        url = self._build_message_url(rec.remote_chat, rec.remote_message_id)
        staging_dir = self.config.staging_path / f"dl_{rec.id}"
        staging_dir.mkdir(parents=True, exist_ok=True)
        tighten_private_perms(staging_dir, is_dir=True)

        # tdln dl resumes chunk-by-chunk automatically if .tdln.*.part exists in staging_dir.
        args = ["dl", "-u", url, "-d", str(staging_dir), "--skip-same", "--json", "--json-errors"]
        proc = self._run_tdln(args)
        payload = parse_json_output(proc.stdout)

        candidates = [p for p in staging_dir.rglob("*") if p.is_file() and not p.name.endswith(".part")]
        if not candidates:
            skipped_deleted = 0
            deleted_ids: List[str] = []
            if isinstance(payload, dict):
                skipped_deleted = int(payload.get("skipped_deleted") or 0)
                raw_deleted = payload.get("deleted_ids")
                if isinstance(raw_deleted, list):
                    deleted_ids = [str(x) for x in raw_deleted]
            if skipped_deleted > 0 or deleted_ids:
                shutil.rmtree(staging_dir, ignore_errors=True)
                self.catalog.update_fields(rec.id, remote_available=False)
                self.catalog.log_event(
                    "download",
                    "remote_deleted",
                    rec.id,
                    f"message_id={rec.remote_message_id} deleted_ids={deleted_ids}",
                )
                raise StorageError(
                    f"File '{rec.filename}' (message_id={rec.remote_message_id}) was deleted on Telegram.",
                    code="remote_deleted",
                )
            raise StorageError(f"tdln succeeded but produced no file in {staging_dir}", code="missing_output")
        dl_file = max(candidates, key=lambda p: p.stat().st_mtime)
        actual_sha = sha256_file(dl_file)
        if verify and rec.sha256 and actual_sha != rec.sha256:
            self.catalog.log_event("download", "checksum_mismatch", rec.id, f"expected={rec.sha256} actual={actual_sha}")
            raise StorageError(
                f"SHA-256 mismatch for {rec.id}: expected {rec.sha256}, got {actual_sha}. "
                f"Staged file preserved at {dl_file}.",
                code="checksum_mismatch",
            )

        if final_path.exists() and not overwrite:
            final_path = collision_safe_path(final_path.parent, rec.filename, rec.id, rec.sha256)
        shutil.move(str(dl_file), str(final_path))
        tighten_private_perms(final_path, is_dir=False)
        shutil.rmtree(staging_dir, ignore_errors=True)

        actual_size = final_path.stat().st_size
        updates: Dict[str, Any] = {
            "downloaded_path": str(final_path),
            "last_accessed_at": utc_now_iso(),
            "verified_at": utc_now_iso() if verify else rec.verified_at,
        }
        if not rec.size_bytes:
            updates["size_bytes"] = actual_size
            rec.size_bytes = actual_size
        if not rec.sha256:
            updates["sha256"] = actual_sha
            rec.sha256 = actual_sha
        self.catalog.update_fields(rec.id, **updates)
        self.cache.store(rec, final_path)
        self.catalog.log_event("download", "ok", rec.id, f"path={final_path} sha256={actual_sha}")
        return {
            "id": rec.id, "source": "telegram", "path": str(final_path),
            "size_bytes": actual_size, "sha256": actual_sha,
            "sha256_verified": verify and (actual_sha == rec.sha256),
            "tdln_result": payload,
        }

    def check_availability(self, file_id: str) -> Dict[str, Any]:
        rec = self.catalog.get_file(file_id)
        if not rec:
            raise StorageError(f"File ID not found: {file_id}", code="not_found")
        remote_verified: Optional[bool] = None
        if rec.remote_message_id is not None:
            args = [
                "chat", "export", "-c", rec.remote_chat,
                "-T", "id", "-i", f"{rec.remote_message_id},{rec.remote_message_id}",
                "-o", "-", "--json-errors",
            ]
            proc = self._run_tdln(args, allow_fail=True, timeout=30)
            if proc.returncode == 0:
                data = parse_json_output(proc.stdout)
                msgs = data.get("messages", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
                remote_verified = len(msgs) > 0
                self.catalog.update_fields(rec.id, remote_available=remote_verified)
        return {
            "id": rec.id, "filename": rec.filename, "folder": rec.folder,
            "remote_chat": rec.remote_chat, "remote_topic_id": rec.remote_topic_id,
            "remote_message_id": rec.remote_message_id, "remote_verified": remote_verified,
            "cache_exists": bool(rec.cache_path and Path(rec.cache_path).is_file()),
            "downloaded_exists": bool(rec.downloaded_path and Path(rec.downloaded_path).is_file()),
        }

    def cache_status(self) -> Dict[str, Any]:
        return self.cache.inspect()

    def cache_clean(self, target_bytes: Optional[int] = None, dry_run: bool = True) -> Dict[str, Any]:
        return self.cache.clean(target_bytes=target_bytes, dry_run=dry_run)
