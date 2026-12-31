# Configuration & XDG Directories

TeleDrive follows the XDG Base Directory Specification with full override support:

| Purpose | Default Path | Override Env Var | Mode |
|---|---|---|---|
| Config & optional opt-in credentials | `~/.config/teledrive/` | `TELEDRIVE_CONFIG_HOME` | `0700` / `0600` |
| State (`catalog.sqlite`, `state.sqlite`, `staging/`, `logs/`) | `~/.local/state/teledrive/` | `TELEDRIVE_STATE_HOME` | `0700` / `0600` |
| Evictable LRU cache (`5 GiB` default) | `~/.cache/teledrive/` | `TELEDRIVE_CACHE_HOME` | `0700` / `0600` |
| Isolated `tdln` data directory | `~/.local/share/teledrive/tdln/` | `TELEDRIVE_TDLN_DATA_DIR` | `0700` / `0600` |
| Mountpoint | `~/TeleDrive` | `mountpoint` in `config.json` | `0755` |

## Multiple Isolated Profiles
Pass `--profile <name>` to run completely separate accounts, destinations, mounts, caches, databases, and `tdln` namespaces:
```bash
teledrive --profile work setup
teledrive --profile work install-desktop
```

## Key `config.json` Fields (`schema_version: 1`)
- `target_chat`: validated forum supergroup target (`-100...`).
- `topic_map`: `{title: topic_id}` initial mapping (updated dynamically when online).
- `credential_store`: `"secret-service"` (default, encrypted via `libsecret`) or `"file"` (explicit opt-in `0600` file).
- `cache_max_bytes`: default `5368709120` (`5 GiB`).
- `max_single_file_bytes`: default `2147483648` (`2 GiB` free Telegram cap; `4294967296` for Premium).
- `sync_interval_seconds`: default `20` (minimum `15`).
- `verify_cache_on_open`: default `false` (enable for extra SHA-256 verification on cached reads up to `verify_cache_max_bytes`).
- `allow_remote_delete`: enforced `false` by default.
