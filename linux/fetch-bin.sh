#!/usr/bin/env bash
# Downloads the programs tide calls into build/linux/bin:
#   ffmpeg  beat maps and audio fx (BtbN's FFmpeg-Builds, GPL, static)
#   deno    the JS runtime yt-dlp needs for YouTube
# libmpv is not here: it comes from the build machine (see tide.spec).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
arch="${TIDE_ARCH:-$(uname -m)}"
bin="$root/build/linux/bin"
tmp="$root/build/linux/download"
mkdir -p "$bin" "$tmp"
case "$arch" in
  x86_64)  ff=linux64; dn=x86_64-unknown-linux-gnu ;;
  aarch64) ff=linuxarm64; dn=aarch64-unknown-linux-gnu ;;
  *) echo "no builds for $arch" >&2; exit 1 ;;
esac
curl -fsSL -o "$tmp/ffmpeg.tar.xz" \
  "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-$ff-gpl.tar.xz"
tar -xJf "$tmp/ffmpeg.tar.xz" -C "$tmp" --wildcards '*/bin/ffmpeg'
find "$tmp" -path '*/bin/ffmpeg' -type f -exec install -m755 {} "$bin/ffmpeg" \;
curl -fsSL -o "$tmp/deno.zip" \
  "https://github.com/denoland/deno/releases/latest/download/deno-$dn.zip"
python3 -c "import zipfile,sys; zipfile.ZipFile(sys.argv[1]).extract('deno', sys.argv[2])" "$tmp/deno.zip" "$bin"
chmod 755 "$bin/deno"
for f in ffmpeg deno; do
  [ -x "$bin/$f" ] || { echo "$f missing after download" >&2; exit 1; }
done
ls -la "$bin"
