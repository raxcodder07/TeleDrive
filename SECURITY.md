# Security Policy

## Reporting a Vulnerability

Do **not** open a public GitHub issue for security vulnerabilities, exposed credentials, or session-handling bugs.

Report vulnerabilities privately through GitHub’s **Security → Report a vulnerability** (Private Vulnerability Reporting) tab once the repository is published, or to the maintainer contact configured when publishing.

## Scope & Security Architecture

See [docs/SECURITY.md](docs/SECURITY.md) for the full security model, including:
- Telegram MTProto transport vs end-to-end encryption (regular Telegram cloud chats are **not** E2EE).
- Secret Service (`libsecret`) primary credential storage and explicit opt-in `0600` file fallback.
- Isolated `TDLN_DATA_DIR` / `TDLN_NS` sessions.
- Pre-resolve symlink rejection, remote filename sanitization, SQLite `quick_check`, and `0700`/`0600` XDG permissions.
- Disabled permanent remote deletion (`EACCES`) by default.

## Supported Versions

| Version | Supported |
|---|---|
| `0.1.x` | Yes (pre-release / initial release) |
