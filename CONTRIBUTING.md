# Contributing to TeleDrive

1. Fork and create a feature branch.
2. Run syntax checks, unit tests, and the secret scan before opening a PR:
   ```bash
   python3 -m compileall -q teledrive tests scripts
   python3 -m unittest discover -s tests/unit -v
   python3 scripts/scan_secrets.py
   ```
3. Never commit credentials, `.sqlite` files, logs, personal Telegram IDs, or `tdln` binaries.
4. Keep changes modular and respect the boundary between `filesystem/`, `core/`, and `backends/`.
5. Do not claim features or platforms are supported unless actually tested.
