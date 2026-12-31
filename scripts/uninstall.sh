#!/usr/bin/env bash
# Clean uninstaller for TeleDrive.
# Preserves user config, state, and cache by default; never touches remote Telegram files.
set -euo pipefail

PURGE=0
for arg in "$@"; do
  case "$arg" in
    --purge) PURGE=1 ;;
    --help|-h)
      echo "Usage: $0 [--purge]"
      echo "  (default)  Remove venv, CLI symlink, and systemd unit; keep user data."
      echo "  --purge    Also delete local config, state, and cache after explicit confirmation."
      exit 0
      ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

CFG_DIR="${TELEDRIVE_CONFIG_HOME:-${XDG_CONFIG_HOME:-$HOME/.config}}/teledrive"
STATE_DIR="${TELEDRIVE_STATE_HOME:-${XDG_STATE_HOME:-$HOME/.local/state}}/teledrive"
CACHE_DIR="${TELEDRIVE_CACHE_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}}/teledrive"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/teledrive"
BIN_LINK="$HOME/.local/bin/teledrive"
UNIT_FILE="$HOME/.config/systemd/user/teledrive.service"

if command -v systemctl >/dev/null 2>&1 && [ -f "$UNIT_FILE" ]; then
  systemctl --user disable --now teledrive.service 2>/dev/null || true
  rm -f "$UNIT_FILE"
  systemctl --user daemon-reload 2>/dev/null || true
fi

if command -v fusermount3 >/dev/null 2>&1 && [ -d "$HOME/TeleDrive" ]; then
  fusermount3 -u "$HOME/TeleDrive" 2>/dev/null || true
fi

rm -rf "$DATA_DIR/venv" "$BIN_LINK"
echo "Removed TeleDrive executable, venv, and systemd unit."

if [ "$PURGE" -eq 1 ]; then
  echo "WARNING: --purge will delete local TeleDrive config, databases, logs, and cache:"
  for d in "$CFG_DIR" "$STATE_DIR" "$CACHE_DIR"; do
    [ -d "$d" ] && du -sh "$d"
  done
  read -rp "Type PURGE to confirm (remote Telegram files will NOT be deleted): " CONF
  if [ "$CONF" = "PURGE" ]; then
    rm -rf "$CFG_DIR" "$STATE_DIR" "$CACHE_DIR"
    echo "Purged local TeleDrive directories. Remote Telegram files remain intact."
  else
    echo "Purge cancelled; local user data preserved."
  fi
else
  echo "Preserved user data in:"
  echo "  Config: $CFG_DIR"
  echo "  State:  $STATE_DIR"
  echo "  Cache:  $CACHE_DIR"
  echo "External tdln (if installed) and remote Telegram files were NOT modified."
fi
