# Third-Party Notices & Licensing Boundary

TeleDrive itself is licensed under the **[MIT License](LICENSE)**.

## Direct Python Dependencies (Installed by `pip`)

| Package | Version | License | How Used |
|---|---|---|---|
| [`mfusepy`](https://github.com/mxmlnkn/mfusepy) | `3.2.0` | **ISC** | Pure-Python `ctypes` bindings for `libfuse3` |
| Python standard library | `>=3.11` | **PSF-2.0** | `sqlite3`, `hashlib`, `subprocess`, `json`, `argparse`, etc. |

## System Runtime Dependencies (Dynamically Loaded / External, Installed by User via `apt`)

| Package | Typical Ubuntu License | How Used |
|---|---|---|
| `fuse3` (`libfuse3.so.4`, `fusermount3`) | **LGPL-2.1** / **GPL-2.0** | Userspace FUSE3 kernel mount |
| `gir1.2-secret-1` (`libsecret`) | **LGPL-2.1** | Optional encrypted credential storage (Secret Service) |
| `libnotify-bin` (`notify-send`) | **LGPL-2.1** | Optional non-blocking desktop notifications |

## External CLI Dependency (NOT Bundled, NOT Redistributed)

| Tool | Pinned Version | License | Relationship to TeleDrive |
|---|---|---|---|
| [`tdln`](https://github.com/beautifulrem/tdl-next) | `>= 0.2.6` | **AGPL-3.0-only** | Executed as a separate external CLI binary via `subprocess.run`. **No `tdln` source code or binary is included in TeleDrive’s Git repository, wheel, sdist, or release archives.** |

- **Installer note:** `scripts/install.sh` does **not** download or bundle `tdln` by default. Only when the user explicitly passes `--install-tdln` does the script fetch the official upstream release directly from `beautifulrem/tdl-next` on GitHub Releases and verify its SHA-256 checksum against both `tdln_checksums.txt` and the GitHub Release API digest.
- **CI safeguard:** `.github/workflows/release.yml` audits built wheels to ensure no `tdln` binary or source directory is accidentally included.
- **Legal disclaimer:** This summary is provided for engineering transparency only and does **not** constitute independent legal certification.
