<p align="center">
  <img src="assets/banner.svg" alt="TeleDrive Banner" width="100%">
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.1.2-0ea5e9?style=flat-square" alt="Version 0.1.2">
  <img src="https://img.shields.io/badge/license-MIT-22c55e?style=flat-square" alt="MIT License">
  <img src="https://img.shields.io/badge/python-3.11%2B-3b82f6?style=flat-square" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/platform-Ubuntu%20AMD64-e95420?style=flat-square" alt="Ubuntu AMD64">
  <img src="https://img.shields.io/badge/filesystem-FUSE3-0284c7?style=flat-square" alt="FUSE3">
</p>

## What TeleDrive Is

**TeleDrive** mounts a **private, forum-enabled Telegram supergroup** as a lightweight **FUSE3** virtual filesystem at `~/TeleDrive` on Ubuntu Linux. Browse, drag, drop, open, rename, and copy files directly in **GNOME Files**, while keeping the same files accessible 24/7 from Telegram’s native **iPhone, Android, and Desktop** apps — even when your laptop is powered off.

## Why It Exists

Existing Telegram drive tools often require Electron/JVM GUIs, PostgreSQL + always-on servers, or custom encryption/splitting that breaks reading files in Telegram’s native iPhone app. TeleDrive stays minimal (pure Python + `mfusepy` + SQLite WAL + external `tdln`), keeps ordinary uncompressed documents readable directly in Telegram, and uses zero background servers or Docker containers.

## How Telegram-Backed Storage Works

- Each **Forum Topic** inside your private supergroup appears as a top-level folder (`General/`, `Documents/`, `Photos/`, etc.).
- Files are stored as **ordinary Telegram documents** (up to `2 GiB` free / `4 GiB` Premium per file) inside their matching topic.
- TeleDrive keeps a local **SQLite catalog** (metadata, SHA-256, topic/message IDs) and an **evictable 5 GiB LRU cache** under standard XDG directories (`~/.config/teledrive`, `~/.local/state/teledrive`, `~/.cache/teledrive`).

## Main Features

- **Real FUSE3 Mount (`~/TeleDrive`):** Works with GNOME Files and ordinary POSIX apps (`mfusepy==3.2.0` over `libfuse3`).
- **Dynamic Topic Discovery:** Existing and newly created Telegram forum topics appear automatically as top-level directories.
- **Lazy Downloads & Configurable LRU Cache:** Nothing downloads on mount. Opening a file fetches it once, verifies SHA-256, and caches it for offline use (never evicts open files or sole remaining copies).
- **Offline Queue & Auto-Reconnect:** Drag files in without internet; they stage locally on disk (SQLite WAL) and upload automatically with exponential backoff once online.
- **Crash-Safe Duplicate Prevention:** Each upload commits `[teledrive:<job_id> | sha256:<prefix>]` before sending and embeds it in the Telegram caption. On crash recovery or retry, TeleDrive probes Telegram first and fails safely into `needs_verification` if the probe fails.
- **Near-Real-Time Two-Way Sync:** Single lightweight metadata-only poll every `20s` discovers new files sent from your phone (zero bytes downloaded until opened).
- **Security First:** Linux Secret Service (`libsecret`) credential storage (explicit opt-in only for `0600` file fallback), strict `0700`/`0600` XDG paths, pre-resolve symlink checks, remote filename sanitization, secret-redacting logs, and remote deletion disabled by default (`EACCES`).
- **Multi-Profile Isolation:** Run independent accounts/destinations with `--profile <name>`.

## Architecture Overview

<p align="center">
  <img src="assets/architecture.svg" alt="TeleDrive System Architecture" width="100%">
</p>

<p align="center">
  <img src="assets/upload-lifecycle.svg" alt="Crash-Safe Upload Lifecycle" width="100%">
</p>

## Support & Verification Status

Initial supported target: **Ubuntu Linux AMD64** (tested on **Ubuntu 26.04.1 LTS**, Python `3.14.4`, `fuse3 3.18.2`, `tdln v0.2.6`). Other Linux distributions are **unverified**.

- **Automated verification (passed in repository):** 20/20 unit tests (`tests/unit/`), real kernel FUSE3 mount test (`MockBackend`, `-W error::DeprecationWarning`, nanosecond `utimens`, offline→reconnect via local TCP socket, atomic `.goutputstream-*` save), live `os_keyring` & `libsecret` multi-profile isolation, sandbox `install.sh`/`uninstall.sh`, wheel contents audit, and `scripts/scan_secrets.py`.
- **Real-world acceptance testing:** **User-confirmed** completed successfully (no fabricated logs or screenshots included).
- **Untested:** Multi-GB (`>1 GiB`) transfers, live `FLOOD_WAIT` throttling, non-Ubuntu Linux distributions, and automated network execution of `install.sh --install-tdln` (logic verified; skipped in sandbox to avoid modifying the host `tdln`).
- **Unsupported:** Permanent remote deletion (`EACCES`), overwriting uploaded remote files (`EROFS`), writing to actively uploading files (`ETXTBSY`), broadcast channels, legacy non-forum basic groups, private chats/Saved Messages, hard links, symlinks, `mknod`, POSIX ACLs/xattrs (`ENODATA`), byte-range locks, `chmod`/`chown` enforcement, sparse files, and `O_DIRECT`.

---

## Installation Requirements

- **OS:** Ubuntu Linux AMD64 (Python `>= 3.11`).
- **System packages:** `fuse3`, `python3-venv`, `python3-pip`, `gir1.2-secret-1`, `libnotify-bin`, `curl`.
- **External CLI:** [`tdln`](https://github.com/beautifulrem/tdl-next) `>= 0.2.6` (`AGPL-3.0-only`, installed separately — **not** bundled).
- **Telegram account** + personal `api_id`/`api_hash` from [my.telegram.org](https://my.telegram.org/).

## Installation Instructions

```bash
# 1. Install Ubuntu system dependencies
sudo apt update
sudo apt install -y fuse3 python3-venv python3-pip gir1.2-secret-1 libnotify-bin curl

# 2. Clone repository and install TeleDrive + optional verified tdln
git clone https://github.com/raxcodder07/TeleDrive.git
cd TeleDrive
./scripts/install.sh --install-tdln

# 3. Ensure ~/.local/bin is on PATH (or open a new terminal)
export PATH="$HOME/.local/bin:$PATH"
command -v teledrive tdln
```

> `./scripts/install.sh` (without `--install-tdln`) installs only MIT-licensed TeleDrive. Adding `--install-tdln` fetches upstream `tdln v0.2.6` (`AGPL-3.0-only`) directly from GitHub Releases with fail-closed SHA-256 verification against both `tdln_checksums.txt` and the GitHub Release API digest.

## Telegram Authentication & Setup

1. Create an app at [my.telegram.org](https://my.telegram.org/) → **API development tools** and note your `api_id` and `api_hash`.
2. In Telegram (iPhone, Android, or Desktop), create a **New Group** (keep it **Private**, no invite links, no other members).
3. Open **Group Settings → Edit → Topics → ON** (upgrades it to a forum-enabled supergroup) and create starter topics (e.g., `Documents`, `Photos`, `Backups`).
4. Run the interactive wizard:
   ```bash
   teledrive setup
   ```
   The wizard stores your API credentials in **Secret Service** (`libsecret`), links your account via `tdln login -T qr`, validates your forum supergroup (including a live read/export probe), and configures your mountpoint and cache limit.

## Mounting & Using in GNOME Files

```bash
teledrive install-desktop   # enables systemd --user auto-mount on login
teledrive mount             # mounts ~/TeleDrive immediately
teledrive status            # verify mount, topics, sync, queue & cache
```

Open **Files (GNOME Files)** and click **`TeleDrive`** in the sidebar:
- Browse topic directories (`General/`, `Documents/`, etc.).
- Drag files into any topic folder to upload asynchronously.
- Double-click a remote file to lazy-download, verify SHA-256, and open it normally.
- Create logical subfolders (`mkdir`) without creating Telegram topics.
- Renaming an uploaded file updates its local display name only (Telegram’s original attachment name cannot be edited in place).
- On desktops that do not auto-show user FUSE mounts, pass `--with-bookmark` to `install-desktop`. For named profiles (e.g. `--profile work`), pass `--profile work` consistently to every command.

## iPhone Access Through Telegram

Open the native Telegram app on your iPhone → open your private forum supergroup → pick a topic. Files uploaded from Ubuntu appear as ordinary documents (available 24/7 even when your laptop is off). When uploading photos from iPhone, use **Attach → File** to avoid JPEG compression. New phone uploads appear on Ubuntu automatically on the next `20s` sync poll (or immediately via `teledrive refresh`). Newly imported phone files display `0 B` / empty SHA-256 until opened once (Telegram’s `chat export` omits both).

## Offline Queue, Cache & Lazy Downloads

- **Offline uploads:** Files copied into `~/TeleDrive/<Topic>/` without internet stream to `~/.local/state/teledrive/staging/<job>.part`, enter SQLite WAL (`queued`), and auto-upload when connectivity returns.
- **Cache (`5 GiB` default):** Stored in `~/.cache/teledrive/` (hardlinked on upload when on the same filesystem). Inspect with `teledrive storage` / `teledrive cache inspect`; safely evict oldest unused remotely verified entries with `teledrive cache clean --confirm`.
- **Inspect a file:** `teledrive storage inspect <ID|filename>`.

## Security & Credential Handling

- Regular Telegram cloud chats use **MTProto client-server encryption, NOT end-to-end encryption**. Encrypt sensitive files locally (`gpg -c file`) before uploading. Telegram must **not** be your only backup.
- Credentials default to Linux Secret Service (`libsecret`); plaintext `0600` file fallback requires explicit opt-in (`--credential-store file`).
- All TeleDrive-owned XDG parent and child directories use mode `0700`; sensitive files use mode `0600`; symlinks are rejected before path resolution; logs redact secrets automatically.
- See [SECURITY.md](SECURITY.md) and [docs/SECURITY.md](docs/SECURITY.md).

## Uninstallation

```bash
./scripts/uninstall.sh          # removes venv, CLI link & systemd unit; preserves user data
./scripts/uninstall.sh --purge  # also removes local config/state/cache after typing PURGE
```
Remote Telegram files and external `tdln` are never deleted.

## Troubleshooting

See [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) and [docs/FAQ.md](docs/FAQ.md). Quick checks:
```bash
teledrive doctor --clean-temp
teledrive queue ls
teledrive backup-db
journalctl --user -u teledrive.service -n 50
```

## Screenshots

No genuine acceptance-test screenshots are currently stored in `assets/screenshots/`. This section is intentionally left without mockups or generated images until real screenshots are added.

## Documentation

- [Installation, Upgrades & Uninstallation](docs/INSTALLATION.md)
- [Configuration & XDG Directories](docs/CONFIGURATION.md)
- [Example Config (`config.example.json`)](docs/config.example.json)
- [Architecture & Crash Recovery](docs/ARCHITECTURE.md)
- [Security Model](docs/SECURITY.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)
- [FAQ](docs/FAQ.md)
- [Third-Party Notices](THIRD_PARTY_NOTICES.md)

## Contributing

Contributions are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## License

TeleDrive is released under the **[MIT License](LICENSE)**. External CLI dependency [`tdln`](https://github.com/beautifulrem/tdl-next) (`AGPL-3.0-only`) is **not** bundled or redistributed. Not affiliated with Telegram FZ-LLC.
