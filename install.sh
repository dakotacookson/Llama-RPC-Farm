#!/usr/bin/env bash
# install.sh — one-shot installer for Llama RPC Farm.
#
# - ensures a suitable Python 3.11+ (downloads a local build via uv if the
#   system python is too old or missing — no sudo needed)
# - creates .venv in the project root
# - installs everything from requirements.txt
#
# Safe to re-run; idempotent.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$SCRIPT_DIR/.venv"
REQ="$SCRIPT_DIR/requirements.txt"
UV_DIR="$SCRIPT_DIR/.uv-bin"
MIN_MINOR=11   # we need >= 3.11

log() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
die() { printf '\n\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- options
TLS_MODE="${FARM_TLS:-}"
TLS_IP="${FARM_TLS_IP:-}"
while [ "$#" -gt 0 ]; do
  case "$1" in
    --tls) TLS_MODE=1 ;;
    --no-tls) TLS_MODE=0 ;;
    --tls-ip)
      TLS_MODE=1
      [ "$#" -ge 2 ] || die "--tls-ip needs an IP address"
      TLS_IP="$2"; shift ;;
    -h|--help)
      cat <<'HELP'
Usage: ./install.sh [--tls] [--tls-ip IP] [--no-tls]
  --tls         generate a local CA/certificate and enable HTTPS
  --tls-ip IP   include a LAN IP in the certificate
HELP
      exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
  shift
done
if [ -z "$TLS_MODE" ] && [ -t 0 ]; then
  printf '\nEnable local HTTPS with a private CA? [y/N] '
  read -r answer || answer=""
  case "$answer" in
    y|Y|yes|YES) TLS_MODE=1 ;;
    *) TLS_MODE=0 ;;
  esac
fi

python_ok() {
  # $1 = python binary; succeeds if version >= 3.$MIN_MINOR
  local v
  v="$("$1" -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")' 2>/dev/null)" || return 1
  local major minor
  major="${v%%.*}"; minor="${v##*.}"
  [ "$major" -eq 3 ] && [ "$minor" -ge "$MIN_MINOR" ]
}

# ---------------------------------------------------------------- python
PY=""
for cand in python3 python3.13 python3.12 python3.11 python; do
  if command -v "$cand" >/dev/null 2>&1 && python_ok "$(command -v "$cand")"; then
    PY="$(command -v "$cand")"
    break
  fi
done

if [ -z "$PY" ]; then
  log "No Python >= 3.$MIN_MINOR found — downloading a local build with uv"
  mkdir -p "$UV_DIR"
  UV="$UV_DIR/uv"
  if [ ! -x "$UV" ]; then
    ARCH="$(uname -m)"
    case "$(uname -s)/$ARCH" in
      Linux/x86_64)  UV_ARCH="x86_64-unknown-linux-gnu" ;;
      Linux/aarch64|Linux/arm64) UV_ARCH="aarch64-unknown-linux-gnu" ;;
      Darwin/x86_64) UV_ARCH="x86_64-apple-darwin" ;;
      Darwin/arm64|Darwin/aarch64) UV_ARCH="aarch64-apple-darwin" ;;
      *) die "unsupported platform/arch: $(uname -s) $ARCH" ;;
    esac
    curl -fSL --retry 3 -o "$UV.tar.gz" \
      "https://github.com/astral-sh/uv/releases/latest/download/uv-$UV_ARCH.tar.gz"
    tar -xzf "$UV.tar.gz" -C "$UV_DIR" --strip-components=1
    rm -f "$UV.tar.gz"
  fi
  "$UV" python install 3.12
  "$UV" venv --python 3.12 "$VENV_DIR"
  PY="$VENV_DIR/bin/python"
else
  log "Using Python: $PY ($("$PY" -V 2>&1))"
fi

# ---------------------------------------------------------------- venv
# Create the venv only when missing (idempotent). Prefer uv when it is
# already on PATH, but use the interpreter we actually selected rather
# than hardcoding a version: forcing `--python 3.12` here would download
# another Python on machines that already have a suitable 3.11+.
if [ ! -x "$VENV_DIR/bin/python" ] && [ ! -x "$VENV_DIR/Scripts/python.exe" ]; then
  if command -v uv >/dev/null 2>&1; then
    log "Creating virtualenv at $VENV_DIR (uv)"
    uv venv --python "$PY" "$VENV_DIR"
  else
    log "Creating virtualenv at $VENV_DIR"
    "$PY" -m venv "$VENV_DIR"
  fi
fi

VENV_PY="$VENV_DIR/bin/python"
if [ -x "$VENV_DIR/Scripts/python.exe" ]; then VENV_PY="$VENV_DIR/Scripts/python.exe"; fi

if command -v uv >/dev/null 2>&1; then
  log "Installing requirements (uv)"
  uv pip install --python "$VENV_PY" -r "$REQ"
else
  # pip bootstrap (venvs created by uv-managed pythons may lack it)
  "$VENV_PY" -m pip --version >/dev/null 2>&1 ||
    "$VENV_PY" -m ensurepip >/dev/null 2>&1 || true

  log "Installing requirements"
  "$VENV_PY" -m pip install --upgrade pip -q
  "$VENV_PY" -m pip install -r "$REQ"
fi

# Put farmctl on PATH for source installs. A wrapper (not a symlink) keeps
# working even if the repo is moved after install.
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
mkdir -p "$BIN_DIR"
cat > "$BIN_DIR/farmctl" <<EOF
#!/usr/bin/env bash
if [ -f "$SCRIPT_DIR/config/runtime.env" ]; then
  set -a
  . "$SCRIPT_DIR/config/runtime.env"
  set +a
fi
exec "$VENV_PY" "$SCRIPT_DIR/src/farmctl.py" "\$@"
EOF
chmod +x "$BIN_DIR/farmctl"
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) log "NOTE: add $BIN_DIR to PATH to run 'farmctl' without ./" ;;
esac

if [ "$TLS_MODE" = "1" ]; then
  log "Generating local HTTPS certificate"
  FARM_TLS_IP="$TLS_IP" "$SCRIPT_DIR/scripts/farm-tls.sh"
  mkdir -p "$SCRIPT_DIR/config"
  touch "$SCRIPT_DIR/config/runtime.env"
  if ! grep -q 'llama-farm/tls/farm.env' "$SCRIPT_DIR/config/runtime.env" 2>/dev/null; then
    printf '\n. %s/.config/llama-farm/tls/farm.env\n' "$HOME" >> "$SCRIPT_DIR/config/runtime.env"
  fi
fi

log "Done."
echo
echo "Next steps:"
echo "  $SCRIPT_DIR/run.sh          # start the web UI (background, survives logout)"
echo "  farmctl status              # headless CLI over the same API"
if [ "$TLS_MODE" = "1" ]; then
  echo "  https://127.0.0.1:8199"
else
  echo "  http://127.0.0.1:8199"
fi
