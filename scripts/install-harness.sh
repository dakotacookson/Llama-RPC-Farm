#!/usr/bin/env bash
# Install the standalone Harness terminal client from the latest farm release.
set -euo pipefail

REPO="${HARNESS_REPO:-dakotacookson/Llama-RPC-Farm}"
VERSION="${HARNESS_VERSION:-latest}"
DEST="${HARNESS_INSTALL_DIR:-$HOME/.local/bin}"

case "$(uname -s)" in
  Linux) os=linux ;;
  Darwin) os=darwin ;;
  *) echo "unsupported OS: $(uname -s)" >&2; exit 1 ;;
esac
case "$(uname -m)" in
  x86_64|amd64) arch=amd64 ;;
  arm64|aarch64) arch=arm64 ;;
  *) echo "unsupported architecture: $(uname -m)" >&2; exit 1 ;;
esac
asset="harness-${os}-${arch}"

if [ "$VERSION" = "latest" ]; then
  url=$(curl -fsSL "https://api.github.com/repos/${REPO}/releases/latest" \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); a=sys.argv[1]; print(next((x["browser_download_url"] for x in d.get("assets",[]) if x["name"]==a), ""))' "$asset")
else
  url="https://github.com/${REPO}/releases/download/release-${VERSION}/${asset}"
fi
if [ -z "${url:-}" ]; then
  echo "could not find ${asset} in the latest release" >&2
  exit 1
fi

tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
echo "Downloading ${asset}…"
curl -fL --retry 3 -o "$tmp" "$url"
if curl -fsL --retry 2 -o "${tmp}.sha256" "${url}.sha256" 2>/dev/null; then
  expected=$(awk '{print $1}' "${tmp}.sha256")
  actual=$(sha256sum "$tmp" | awk '{print $1}')
  [ "$expected" = "$actual" ] || { echo "checksum mismatch" >&2; exit 1; }
fi
mkdir -p "$DEST"
install -m 0755 "$tmp" "$DEST/harness"
ln -sf harness "$DEST/lrf"
ln -sf harness "$DEST/LRF" 2>/dev/null || true
echo "Installed $DEST/harness (alias: lrf)"
case ":$PATH:" in
  *":$DEST:"*) ;;
  *) echo "Add $DEST to PATH to run: lrf" ;;
esac
