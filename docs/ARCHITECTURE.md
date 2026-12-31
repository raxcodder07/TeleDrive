# Architecture & Crash-Safe Semantics

## Module Layout
- `core/`: models, path sanitization, FD-safe SQLite helper (`db_tx`), `PRAGMA quick_check`, online backups, secret-redacting logger, catalog, `TeleDriveService`.
- `config/`: XDG resolution, profile isolation, versioned JSON config.
- `auth/`: `gi.repository.Secret` (libsecret) primary + explicit opt-in `0600` file fallback.
- `backends/`: `StorageBackend` ABC, multi-factor destination validator, `TelegramTdlnBackend` (`tdln v0.2.6+` subprocess wrapper).
- `queue/`: persistent SQLite WAL queue (`queued`, `uploading`, `needs_verification`, `completed`, `failed`, `cancelled`).
- `sync/`: independent `teledrive-uploader` and `teledrive-sync` workers.
- `cache/`: LRU cache manager with hardlink optimization, open-fd pinning, sole-copy guard, and corrupted-cache recovery.
- `filesystem/`: FUSE3 `TeleDriveFS` (`mfusepy==3.2.0` / `libfuse3.so.4`).
- `notifications/`: optional non-blocking `notify-send`.
- `cli/`: `setup` wizard and management commands.

## Crash-Safe Duplicate Prevention
1. Before calling `tdln up`, TeleDrive commits `state='uploading'` and `upload_marker='[teledrive:<job_id> | sha256:<prefix16>]'` to `state.sqlite` and embeds that marker in the Telegram message caption.
2. On retry **or** after a crash (`recover_interrupted_jobs()` moves `uploading → needs_verification` strictly inside the daemon worker), TeleDrive:
   - Checks `catalog.sqlite` by `(sha256, target_chat, topic_id)`.
   - Probes Telegram for `upload_marker` via `tdln chat export --topic <id>`.
   - If found, recovers the `remote_message_id` into `catalog.sqlite` **without re-uploading**.
   - If the probe itself fails, it **fails safely** (stays `needs_verification`, refusing blind re-upload).

## Unsupported POSIX Operations
`link` (hard links), `symlink`, `mknod`, POSIX ACLs/xattrs (`ENODATA`), byte-range locks, `chmod`/`chown` enforcement (virtual no-ops), sparse files, `O_DIRECT`, and permanent remote deletion (`EACCES`). Overwriting an uploaded remote file returns `EROFS`; writing to an actively uploading file returns `ETXTBSY`.
