# Changelog

## v0.1.1 (Alpha)
- Fixed `.gitignore` rules (`cache/`, `staging/`, `logs/` → `/cache/`, `/staging/`, `/logs/`) that excluded `teledrive/cache/` from `v0.1.0` commits and release artifacts.
- Restored `teledrive/cache/__init__.py` and `teledrive/cache/manager.py` to Git tracking.
- Restored clean standard MIT text in `LICENSE` for accurate GitHub license detection (external `tdln` `AGPL-3.0-only` notice preserved in `THIRD_PARTY_NOTICES.md`, `README.md`, and `docs/INSTALLATION.md`).
- Verified clean-checkout builds, wheel/sdist contents, isolated wheel installation, and CI.

## v0.1.0 (Alpha) — *Superseded by v0.1.1*
- Standalone MIT-licensed package merging virtual FUSE3 filesystem and Telegram backend (zero external `tgstore` dependency).
- XDG Base Directory paths with multi-profile isolation.
- Linux Secret Service (`libsecret`) credential storage with explicit opt-in `0600` file fallback.
- Multi-factor forum supergroup validation (handles `tdln v0.2.6` `username: '-'` quirk + live read/export probe).
- Crash-safe duplicate prevention using `[teledrive:<job_id> | sha256:<prefix16>]` markers and `needs_verification` state.
- Fixed pre-resolve symlink check, `Catalog` SQLite FD leak, unified log redaction, and remote filename sanitization.
- Reproducible `scripts/install.sh` (optional fail-closed `--install-tdln`) and `scripts/uninstall.sh`.
- Unit test suite, GitHub Actions CI/release workflows, SVG diagrams, and full documentation.
