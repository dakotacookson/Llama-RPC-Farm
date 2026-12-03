#!/bin/sh
set -eu

DIR="${FARM_TLS_DIR:-$HOME/.config/llama-farm/tls}"
HOST="${FARM_TLS_HOST:-$(hostname 2>/dev/null || echo farm)}"
IP="${FARM_TLS_IP:-}"
EXTRA="${FARM_TLS_EXTRA_SANS:-}"
mkdir -p "$DIR"
chmod 700 "$DIR"

if [ ! -f "$DIR/ca.key" ] || [ ! -f "$DIR/ca.crt" ]; then
  echo "Generating local Llama Farm CA in $DIR"
  openssl genrsa -out "$DIR/ca.key" 4096
  openssl req -x509 -new -nodes -key "$DIR/ca.key" -sha256 -days 3650 \
    -subj "/CN=Llama Farm Local CA/O=Llama RPC Farm" \
    -out "$DIR/ca.crt"
fi

if [ ! -f "$DIR/server.key" ] || [ "${FARM_TLS_FORCE:-0}" = "1" ]; then
  echo "Generating farm server certificate in $DIR"
  openssl genrsa -out "$DIR/server.key" 4096
  openssl req -new -key "$DIR/server.key" -out "$DIR/server.csr" \
    -subj "/CN=$HOST/O=Llama RPC Farm"
  SAN="DNS:localhost,DNS:$HOST,IP:127.0.0.1"
  if [ -n "$IP" ]; then SAN="$SAN,IP:$IP"; fi
  if [ -n "$EXTRA" ]; then SAN="$SAN,$EXTRA"; fi
  cat > "$DIR/server.ext" <<EXT
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=$SAN
EXT
  openssl x509 -req -in "$DIR/server.csr" -CA "$DIR/ca.crt" -CAkey "$DIR/ca.key" \
    -CAcreateserial -out "$DIR/server.crt" -days 825 -sha256 -extfile "$DIR/server.ext"
  rm -f "$DIR/server.csr"
fi

chmod 600 "$DIR/ca.key" "$DIR/server.key"
chmod 644 "$DIR/ca.crt" "$DIR/server.crt"
PIN=$(openssl x509 -in "$DIR/server.crt" -noout -fingerprint -sha256 | sed 's/^.*=//')
cat > "$DIR/farm.env" <<ENV
export FARM_TLS_CERT="$DIR/server.crt"
export FARM_TLS_KEY="$DIR/server.key"
export FARM_TLS_CA="$DIR/ca.crt"
export FARM_TLS_PIN="$PIN"
ENV
chmod 600 "$DIR/farm.env"

echo
echo "CA certificate: $DIR/ca.crt"
echo "Server cert:    $DIR/server.crt"
echo "Server key:     $DIR/server.key"
echo "Certificate SHA-256 pin: $PIN"
echo
echo "Apply to the farm environment:"
echo "  . $DIR/farm.env"
echo "  restart the farm"
echo
echo "Connect clients with:"
echo "  lrf --url https://$HOST:8199 --pin-sha256 $PIN"
