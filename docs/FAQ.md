# Frequently Asked Questions

**Does TeleDrive require my laptop to stay on for iPhone access?**
No. Files live in your private Telegram supergroup and are accessible 24/7 via the native Telegram app.

**Why does a newly imported iPhone file show `0 B`?**
`tdln v0.2.6 chat export` does not include byte size or SHA-256 metadata. Both are automatically populated the first time you open/download the file.

**Should I send photos from iPhone as Photo or File?**
Send as **Attach → File** to preserve original uncompressed bytes and filename.

**Does deleting a file from cache delete it from Telegram?**
No. Cache eviction only removes the local copy on remotely verified files.

**Does `mkdir ~/TeleDrive/MyFolder` create a Telegram topic?**
No. It creates a logical folder stored in `state.sqlite` (mapped to the parent topic or `General`).

**Why is `tdln` installed separately?**
`tdln` is licensed under `AGPL-3.0-only`. Keeping it external lets TeleDrive stay cleanly under `MIT` without redistributing `tdln`.
