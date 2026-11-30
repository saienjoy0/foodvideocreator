#!/usr/bin/env bash
# Run from the v11 checkout on the user's Mac. Requires user authorization.
set -euo pipefail
cd "$(cd "$(dirname "$0")/.." && pwd)"
CHECKOUT="$PWD"
ROOT="${TIC_V11_HOME:-$HOME/.tic-v11}"
ASSETS="${1:-}"
if [[ -z "$ASSETS" || ! -d "$ASSETS" ]]; then
  echo "Usage: bash scripts/tic_v11_mac_setup.sh /path/to/v11/resources" >&2
  exit 2
fi
ASSETS="$(cd "$ASSETS" && pwd)"
if ! command -v brew >/dev/null; then
  echo "Homebrew is required. Install it from https://brew.sh/ and rerun." >&2
  exit 2
fi
for name in 09_QA.txt production_config.json REF_01_サムネ一覧.webp REF_02_理想フォント.webp; do
  [[ -f "$ASSETS/$name" ]] || { echo "Missing resource: $name" >&2; exit 2; }
done
# User launches this script explicitly; installs dependencies but never edits main.
brew install ffmpeg tesseract tesseract-lang gh fontconfig python@3.12 python-tk@3.12
PY="$(brew --prefix python@3.12)/bin/python3.12"
umask 077
mkdir -p "$ROOT"
"$PY" -m venv "$ROOT/venv"
"$ROOT/venv/bin/python" -m pip install -e "$CHECKOUT[v11]"
FONT_DIR="$HOME/Library/Fonts"
mkdir -p "$FONT_DIR"
FONT="$FONT_DIR/NotoSansCJK-Bold.ttc"
if [[ ! -s "$FONT" ]]; then
  curl --fail --location --silent --show-error \
    https://raw.githubusercontent.com/notofonts/noto-cjk/main/Sans/OTC/NotoSansCJK-Bold.ttc \
    -o "$FONT.partial"
  mv "$FONT.partial" "$FONT"
fi
export FVC_FONT_PATH="$FONT"
"$ROOT/venv/bin/python" -c 'from foodvideocreator.fonts import find_font_face; find_font_face()'
if ! gh auth status --hostname github.com >/dev/null 2>&1; then
  gh auth login --hostname github.com --web
fi
"$ROOT/venv/bin/python" -m foodvideocreator.v11_runtime --root "$ROOT" setup
if [[ -z "${GEMINI_API_KEY:-}" ]]; then
  printf 'Gemini API key (input hidden, not stored): '
  read -r -s GEMINI_API_KEY
  printf '\n'
  export GEMINI_API_KEY
fi
[[ -n "$GEMINI_API_KEY" ]] || { echo "Gemini API key required." >&2; exit 2; }
exec "$ROOT/venv/bin/python" -m foodvideocreator.v11_desktop --root "$ROOT" --assets "$ASSETS" --checkout "$CHECKOUT"
