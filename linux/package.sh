#!/usr/bin/env bash
# Wraps the bundle PyInstaller made (build/linux/dist/tide) for every
# distro: an AppImage, a .deb, an .rpm and a .tar.gz, all in
# build/linux/out. Needs nfpm and appimagetool on PATH (CI fetches both).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
bundle="$root/build/linux/dist/tide"
out="$root/build/linux/out"
arch="${TIDE_ARCH:-$(uname -m)}"
version="${TIDE_VERSION:-$(python3 -c 'import tomllib;print(tomllib.load(open("'"$root"'/pyproject.toml","rb"))["project"]["version"])')}"
[ -x "$bundle/tide" ] || { echo "no bundle at $bundle: run pyinstaller first" >&2; exit 1; }
rm -rf "$out"
mkdir -p "$out"

# tarball: unpack anywhere and run ./tide/tide
tar -C "$(dirname "$bundle")" -cf - tide | zstd -q -T0 -19 -o "$out/tide-$version-linux-$arch.tar.zst"

# .deb and .rpm
case "$arch" in x86_64) deb_arch=amd64 ;; aarch64) deb_arch=arm64 ;; *) deb_arch=$arch ;; esac
export TIDE_VERSION="$version" TIDE_BUNDLE="$bundle" TIDE_ROOT="$root"
NFPM_ARCH="$deb_arch" nfpm package --config "$root/linux/nfpm.yaml" --packager deb --target "$out/"
NFPM_ARCH="$arch" nfpm package --config "$root/linux/nfpm.yaml" --packager rpm --target "$out/"

# AppImage
appdir="$root/build/linux/AppDir"
rm -rf "$appdir"
mkdir -p "$appdir"
cp -a "$bundle" "$appdir/tide"
install -m755 "$root/linux/AppRun" "$appdir/AppRun"
cp "$root/tide.desktop" "$appdir/tide.desktop"
cp "$root/assets/icon-256.png" "$appdir/tide.png"
ln -s tide.png "$appdir/.DirIcon"
ARCH="$arch" appimagetool --no-appstream "$appdir" "$out/tide-$version-$arch.AppImage"

ls -la "$out"
