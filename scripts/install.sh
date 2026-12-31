#!/usr/bin/env bash
# Reproducible installer for TeleDrive on Ubuntu Linux (AMD64).
# Does NOT modify system packages without consent and does NOT bundle tdln.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}/teledrive"
VENV_DIR="$DATA_HOME/venv"
BIN_DIR="$HOME/.local/bin"
INSTALL_TDLN=0
TDLN_VERSION="${TDLN_VERSION:-v0.2.6}"

for arg in "$@"; do
  case "$arg" in
    --install-tdln) INSTALL_TDLN=1 ;;
    --help|-h)
      echo "Usage: $0 [--install-tdln]"
      echo "  --install-tdln  Optionally fetch upstream tdln ($TDLN_VERSION, AGPL-3.0-only)"
      echo "                  directly from GitHub Releases with fail-closed SHA-256 verification."
      exit 0
      ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

echo "=== TeleDrive Installer (Ubuntu AMD64) ==="
[ "$(uname -s)" = "Linux" ] || { echo "ERROR: Linux required." >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "ERROR: python3 >= 3.11 required." >&2; exit 1; }
python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" || {
  echo "ERROR: Python 3.11+ required." >&2; exit 1;
}

# Check system dependencies (never silently invoke sudo).
MISSING=()
[ -e /dev/fuse ] || MISSING+=("fuse3")
command -v fusermount3 >/dev/null 2>&1 || MISSING+=("fuse3")
python3 -c "import venv" >/dev/null 2>&1 || MISSING+=("python3-venv")
if [ "${#MISSING[@]}" -gt 0 ]; then
  echo "Missing required system packages: ${MISSING[*]}" >&2
  echo "Run: sudo apt install -y fuse3 python3-venv gir1.2-secret-1 libnotify-bin" >&2
  exit 1
fi

mkdir -p "$DATA_HOME" "$BIN_DIR"
chmod 700 "$DATA_HOME"

echo "Creating/updating isolated venv (with system-site-packages for gir1.2-secret-1) at $VENV_DIR ..."
if [ ! -d "$VENV_DIR" ]; then
  python3 -m venv --system-site-packages "$VENV_DIR"
fi
"$VENV_DIR/bin/pip" install --quiet --upgrade pip
"$VENV_DIR/bin/pip" install --quiet "$REPO_DIR"
ln -sf "$VENV_DIR/bin/teledrive" "$BIN_DIR/teledrive"
echo "Installed TeleDrive CLI -> $BIN_DIR/teledrive"

if ! command -v tdln >/dev/null 2>&1 && [ ! -x "$BIN_DIR/tdln" ]; then
  if [ "$INSTALL_TDLN" -eq 1 ]; then
    echo ""
    echo "Fetching external dependency tdln $TDLN_VERSION (AGPL-3.0-only) from upstream GitHub Releases..."
    TMP="$(mktemp -d)"
    trap 'rm -rf "$TMP"' EXIT
    ARCH="$(uname -m)"
    case "$ARCH" in
      x86_64|amd64) ASSET="tdln_Linux_64bit.tar.gz" ;;
      aarch64|arm64) ASSET="tdln_Linux_arm64.tar.gz" ;;
      *) echo "ERROR: Unsupported architecture for tdln: $ARCH" >&2; exit 1 ;;
    esac
    BASE_URL="https://github.com/beautifulrem/tdl-next/releases/download/$TDLN_VERSION"
    API_URL="https://api.github.com/repos/beautifulrem/tdl-next/releases/tags/$TDLN_VERSION"

    curl -fsSL "$BASE_URL/$ASSET" -o "$TMP/$ASSET"
    curl -fsSL "$BASE_URL/tdln_checksums.txt" -o "$TMP/tdln_checksums.txt"
    (cd "$TMP" && grep " $ASSET\$" tdln_checksums.txt | sha256sum -c -) || {
      echo "ABORT: SHA-256 verification against tdln_checksums.txt failed!" >&2
      exit 1
    }
    ACTUAL_SHA="$(sha256sum "$TMP/$ASSET" | awk '{print $1}')"
    API_SHA="$(curl -fsSL -H "Accept: application/vnd.github+json" "$API_URL" | python3 -c '
import json, sys
d = json.load(sys.stdin)
name = sys.argv[1]
for a in d.get("assets", []):
    if a.get("name") == name and a.get("digest", "").startswith("sha256:"):
        print(a["digest"].split(":", 1)[1])
        break
' "$ASSET")"
    if [ -z "$API_SHA" ] || [ "$ACTUAL_SHA" != "$API_SHA" ]; then
      echo "ABORT: GitHub Release API digest missing or mismatch! Refusing to install unverified binary." >&2
      exit 1
    fi
    # Reject unsafe tar entries (symlinks, hardlinks, absolute paths, ..).
    python3 - "$TMP/$ASSET" <<'PY'
import sys, tarfile
with tarfile.open(sys.argv[1], "r:gz") as tf:
    for m in tf.getmembers():
        if m.issym() or m.islnk() or m.name.startswith("/") or ".." in m.name.split("/"):
            raise SystemExit(f"ABORT: unsafe tar entry: {m.name}")
PY
    tar -xzf "$TMP/$ASSET" -C "$TMP"
    install -m 755 "$TMP/tdln" "$BIN_DIR/tdln"
    echo "Verified & installed external tdln $TDLN_VERSION -> $BIN_DIR/tdln (SHA-256: $ACTUAL_SHA)"
  else
    echo ""
    echo "NOTE: External dependency 'tdln' (AGPL-3.0-only) is not installed."
    echo "Install it manually from https://github.com/beautifulrem/tdl-next/releases"
    echo "or re-run: $0 --install-tdln"
  fi
fi

echo ""
echo "Done! Ensure $BIN_DIR is in your PATH, then run:"
echo "  teledrive setup"
