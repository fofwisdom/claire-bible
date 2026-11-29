#!/usr/bin/env bash
set -euo pipefail

BIOME_VERSION="2.6.9"
DEST="${1:-.tools/biome}"

case "$(uname -s)" in
  Linux) ;;
  *) echo "Unsupported OS: $(uname -s) (Linux only)" >&2; exit 1 ;;
esac

case "$(uname -m)" in
  x86_64|amd64)
    ASSET="biome-linux-x64"
    EXPECTED_SHA256="5409e32eb17b47e0d1d9bbf213b749eba1f9c35d8b18fbd2ee55971157918a57"
    ;;
  aarch64|arm64)
    ASSET="biome-linux-arm64"
    EXPECTED_SHA256="df2dc6a7c8c0d094512e96e03318154d7412d7b405bc34dcf09a4508357cfdee"
    ;;
  *)
    echo "Unsupported architecture: $(uname -m)" >&2
    exit 1
    ;;
esac

URL="https://github.com/biomejs/biome/releases/download/%40biomejs/biome%40${BIOME_VERSION}/${ASSET}"

mkdir -p "$(dirname "$DEST")"
tmp_file="$(mktemp "${DEST}.tmp.XXXXXX")"
trap 'rm -f "$tmp_file"' EXIT

curl -fsSL "$URL" -o "$tmp_file"
echo "${EXPECTED_SHA256}  ${tmp_file}" | sha256sum -c - >/dev/null
chmod +x "$tmp_file"
mv "$tmp_file" "$DEST"
trap - EXIT

"$DEST" --version
