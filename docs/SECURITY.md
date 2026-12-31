# Security Model

## Transport & Storage Encryption
- Standard Telegram forum supergroups use **MTProto client-server encryption** (encrypted in transit and at rest on Telegram’s servers), **NOT end-to-end encryption**. Telegram holds server keys.
- For confidential files, encrypt locally before copying into `~/TeleDrive/` (e.g. `gpg -c secret.pdf`).
- **Not a sole backup:** Keep an independent backup of important files.

## Local Security Controls
- **Credentials:** Stored in Linux Secret Service (`libsecret` / `gnome-keyring`) by default. Plaintext `0600` file fallback requires explicit opt-in (`--credential-store file`). Symlinks and group/world-readable files are rejected.
- **Session isolation:** Each profile uses its own `TDLN_DATA_DIR` and `TDLN_NS` (never modifies existing `tdln` installations).
- **Permissions:** All XDG config, state, cache, DB, and log directories use `0700`; files use `0600`.
- **Log redaction:** `RedactingFormatter` strips API IDs, hashes, bearer tokens, proxy credentials, and passphrases across all loggers.
- **Filename & symlink defense:** Pre-resolve `lstat()` symlink rejection on uploads; untrusted remote filenames sanitized against path traversal, null bytes, bidi overrides, Windows reserved names, and UTF-8 byte length >255.
- **Safe defaults:** Remote deletion disabled (`EACCES`); `tdln` never invoked with `--rm` or `shell=True`.
- **Pre-publish scanning:** Run `python3 scripts/scan_secrets.py` before any commit/release.
