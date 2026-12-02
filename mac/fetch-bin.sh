#!/usr/bin/env bash
# Puts the programs tide calls into build/mac/bin:
#   ffmpeg  beat maps and audio fx: Homebrew's, the same build libmpv
#           links against, so the two share one set of ffmpeg libraries
#   deno    the JS runtime yt-dlp needs for YouTube
# and records where Homebrew's libmpv is (build/mac/libmpv.path). Their
# Homebrew libraries come along through PyInstaller, which copies every
# library they link to into the app and points them at the copies.
# Needs Homebrew with mpv installed (brew install mpv).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
arch="${TIDE_ARCH:-$(uname -m)}"
bin="$root/build/mac/bin"
tmp="$root/build/mac/download"
rm -rf "$bin"
mkdir -p "$bin" "$tmp"
case "$arch" in
  arm64)  dn=aarch64-apple-darwin ;;
  x86_64) dn=x86_64-apple-darwin ;;
  *) echo "no builds for $arch" >&2; exit 1 ;;
esac
brew_prefix="$(brew --prefix)"
lib="$(brew --prefix mpv)/lib/libmpv.2.dylib"
[ -f "$lib" ] || { echo "no libmpv at $lib: brew install mpv" >&2; exit 1; }
echo "$lib" > "$root/build/mac/libmpv.path"
ff="$(brew --prefix ffmpeg)/bin/ffmpeg"
[ -x "$ff" ] || ff="$brew_prefix/bin/ffmpeg"
cp "$ff" "$bin/ffmpeg"
chmod 755 "$bin/ffmpeg"
curl -fsSL -o "$tmp/deno.zip" \
  "https://github.com/denoland/deno/releases/latest/download/deno-$dn.zip"
python3 -c "import zipfile,sys; zipfile.ZipFile(sys.argv[1]).extract('deno', sys.argv[2])" "$tmp/deno.zip" "$bin"
chmod 755 "$bin/deno"
for f in ffmpeg deno; do
  [ -x "$bin/$f" ] || { echo "$f missing after download" >&2; exit 1; }
  file "$bin/$f"
done
otool -L "$lib" | head -5
ls -la "$bin"
