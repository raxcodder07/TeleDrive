# Installation, Upgrades & Uninstallation

## Supported Environment
- **Tested:** Ubuntu 26.04.1 LTS (AMD64), Python 3.14.4, `fuse3 3.18.2`, `tdln v0.2.6`.
- **Should work (untested):** Ubuntu 22.04 / 24.04 AMD64, Python 3.11+.

## 1. System Packages
```bash
sudo apt update
sudo apt install -y fuse3 python3-venv python3-pip gir1.2-secret-1 libnotify-bin curl
```

## 2. Install TeleDrive
```bash
git clone https://github.com/raxcodder07/TeleDrive.git
cd TeleDrive
./scripts/install.sh
```
This creates an isolated virtualenv at `~/.local/share/teledrive/venv` (containing only `mfusepy==3.2.0` + TeleDrive) and links `~/.local/bin/teledrive`.

## 3. External Dependency: `tdln` (`AGPL-3.0-only`)
TeleDrive does **not** bundle `tdln`. Install `tdln >= 0.2.6` separately:
- **Manual:** Download from https://github.com/beautifulrem/tdl-next/releases, verify SHA-256 against `tdln_checksums.txt`, place binary at `~/.local/bin/tdln` (`chmod 755`).
- **Optional verified helper:** `./scripts/install.sh --install-tdln` checks **both** `tdln_checksums.txt` and the GitHub Release API asset digest, inspects tar entries against symlinks/traversal, and aborts on any mismatch. *(For offline cryptographic Sigstore signature verification, install `gh >= 2.49` or `cosign`.)*

## 4. First-Run Setup
```bash
teledrive setup
teledrive install-desktop
teledrive mount
```
Verify `~/.local/bin` is on your `PATH`.

## 5. Upgrades
```bash
systemctl --user stop teledrive.service
teledrive backup-db
git pull
./scripts/install.sh
systemctl --user start teledrive.service
teledrive status
```
Config, state databases, cache, and credentials are preserved in XDG directories.

## 6. Clean Uninstallation
- **Keep data (default):**
  ```bash
  ./scripts/uninstall.sh
  ```
  Stops/removes `teledrive.service`, unmounts `~/TeleDrive`, removes the venv and CLI symlink. Preserves `~/.config/teledrive/`, `~/.local/state/teledrive/`, `~/.cache/teledrive/`, external `tdln`, and **all remote Telegram files**.
- **Remove local data too:**
  ```bash
  ./scripts/uninstall.sh --purge
  ```
  Requires typing `PURGE`. Never deletes remote Telegram files.
