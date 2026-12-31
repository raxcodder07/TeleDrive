# Troubleshooting & FAQ

## Troubleshooting
- **`tdln` not found:** Verify `command -v tdln` or `~/.local/bin/tdln` exists and is on `PATH`.
- **GNOME Files shows empty / `Transport endpoint is not connected`:** Run `teledrive unmount && systemctl --user restart teledrive.service`.
- **`Permission denied` when deleting a file:** Intentional safety default — permanent remote deletion is disabled. Remove files from Telegram manually if truly intended.
- **`File '...' (message_id=...) was deleted on Telegram.`:** TeleDrive uses additive-only sync so deleted remote messages never auto-wipe catalog entries or cached copies. If a message was deleted on Telegram, TeleDrive marks `remote_available=False` (protecting any local cached copy from eviction) and cleans up the empty download staging directory.
- **Job stuck in `needs_verification`:** TeleDrive could not confirm whether a previous upload landed on Telegram and refuses to risk a duplicate. Restore internet and wait (or run `teledrive queue retry <job_id>`).
- **Check logs:** `~/.local/state/teledrive/logs/teledrive.log` and `journalctl --user -u teledrive.service -n 50`.
- **Database integrity error:** Run `teledrive backup-db` / restore from `~/.local/state/teledrive/manifests/backups/`. Never delete the database without backing up first.

## FAQ (see also `docs/FAQ.md`)
See [FAQ.md](FAQ.md) for common questions on iPhone usage, offline uploads, caching, and licensing.
