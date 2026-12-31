# Debian Packaging Roadmap

`.deb` packaging is intentionally deferred until post-`v0.1.0` stabilization.
Any future `.deb` package will declare `fuse3`, `python3`, `gir1.2-secret-1`, and `libnotify-bin` as Debian dependencies and will **not** bundle `tdln` (`AGPL-3.0-only`).
