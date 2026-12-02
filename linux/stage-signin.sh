#!/usr/bin/env bash
# Puts what the sign-in window runs on the system's python into
# build/linux/signin: tide's signin_window.py and pywebview with its
# pure-python dependencies. No compiled code: the system's python can be
# any version from 3.9 up.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
out="$root/build/linux/signin"
python="${PYTHON:-python3}"
rm -rf "$out"
mkdir -p "$out"
"$python" -m pip install --quiet --no-compile --no-deps --target "$out" \
  "pywebview==6.2.1" "proxy_tools" "bottle" "typing_extensions"
cp "$root/src/tide/signin_window.py" "$out/"
rm -rf "$out"/bin "$out"/*.dist-info/RECORD
# pywebview's other platforms (windows, mac, qt, android) aren't needed
find "$out/webview/platforms" -maxdepth 1 -type f ! -name 'gtk.py' ! -name '__init__.py' -delete
find "$out/webview/platforms" -mindepth 1 -maxdepth 1 -type d -exec rm -rf {} +
find "$out" -name '*.so' -print -delete
du -sh "$out"
