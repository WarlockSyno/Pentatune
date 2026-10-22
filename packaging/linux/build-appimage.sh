#!/usr/bin/env bash
# Build Pentatune-VERSION-x86_64.AppImage from a PyInstaller one-folder build.
# Usage: build-appimage.sh DIST_DIR VERSION OUT_DIR
#   DIST_DIR  the PyInstaller output folder (contains the `pentatune` executable)
#   VERSION   e.g. 0.1.0
#   OUT_DIR   where the .AppImage is written (created if missing)
# Needs only bash, coreutils, sed and curl or wget. No sudo, no FUSE.
set -euo pipefail

APPIMAGETOOL_VERSION="1.9.1"
APPIMAGETOOL_URL="https://github.com/AppImage/appimagetool/releases/download/${APPIMAGETOOL_VERSION}/appimagetool-x86_64.AppImage"
APPIMAGETOOL_SHA256="ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"

if [ "$#" -ne 3 ]; then
    echo "usage: $0 DIST_DIR VERSION OUT_DIR" >&2
    exit 2
fi
DIST_DIR=$(cd "$1" && pwd)
VERSION=$2
mkdir -p "$3"
OUT_DIR=$(cd "$3" && pwd)

case "$VERSION" in
    *[!0-9A-Za-z.+~_-]* | "") echo "bad VERSION: $VERSION" >&2; exit 2 ;;
esac
[ -f "$DIST_DIR/pentatune" ] && [ -x "$DIST_DIR/pentatune" ] || { echo "no executable file $DIST_DIR/pentatune" >&2; exit 1; }

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO_ROOT=$(cd "$SCRIPT_DIR/../.." && pwd)
PNG="$REPO_ROOT/packaging/pentatune.png"
SVG="$REPO_ROOT/src/tsmec/app/assets/pentatune.svg"
METAINFO="$SCRIPT_DIR/io.github.WarlockSyno.Pentatune.metainfo.xml"
# THIRD_PARTY_LICENSES.txt is written by the PyInstaller spec (scripts/gen_third_party_licenses.py)
THIRD_PARTY="${PENTATUNE_LICENSES_DIR:-$REPO_ROOT/build/licenses}/THIRD_PARTY_LICENSES.txt"
for f in "$PNG" "$SVG" "$METAINFO" "$REPO_ROOT/LICENSE" "$REPO_ROOT/NOTICE" "$THIRD_PARTY"; do
    [ -f "$f" ] || { echo "missing $f" >&2; exit 1; }
done

CACHE_DIR="${PENTATUNE_BUILD_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/pentatune-build}"
TOOL="$CACHE_DIR/appimagetool-${APPIMAGETOOL_VERSION}-x86_64.AppImage"

sha_ok() { [ -f "$1" ] && [ "$(sha256sum "$1" | cut -d' ' -f1)" = "$APPIMAGETOOL_SHA256" ]; }

if ! sha_ok "$TOOL"; then
    mkdir -p "$CACHE_DIR"
    echo "downloading appimagetool $APPIMAGETOOL_VERSION"
    rm -f "$TOOL.part"
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --retry 3 -o "$TOOL.part" "$APPIMAGETOOL_URL"
    else
        wget -q -O "$TOOL.part" "$APPIMAGETOOL_URL"
    fi
    mv "$TOOL.part" "$TOOL"
    if ! sha_ok "$TOOL"; then
        echo "appimagetool sha256 mismatch (expected $APPIMAGETOOL_SHA256)" >&2
        rm -f "$TOOL"
        exit 1
    fi
fi
chmod +x "$TOOL"

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
APPDIR="$WORK/Pentatune.AppDir"

mkdir -p "$APPDIR/usr/lib" "$APPDIR/usr/share/applications" "$APPDIR/usr/share/metainfo" \
    "$APPDIR/usr/share/icons/hicolor/256x256/apps" "$APPDIR/usr/share/icons/hicolor/scalable/apps"
cp -a "$DIST_DIR" "$APPDIR/usr/lib/pentatune"
mkdir -p "$APPDIR/usr/share/licenses/pentatune"
cp "$REPO_ROOT/LICENSE" "$REPO_ROOT/NOTICE" "$THIRD_PARTY" "$APPDIR/usr/share/licenses/pentatune/"

cat > "$APPDIR/AppRun" <<'RUN'
#!/bin/sh
HERE=$(dirname "$(readlink -f "$0")")
exec "$HERE/usr/lib/pentatune/pentatune" "$@"
RUN
chmod +x "$APPDIR/AppRun"

cat > "$APPDIR/io.github.WarlockSyno.Pentatune.desktop" <<'DESK'
[Desktop Entry]
Type=Application
Name=Pentatune
GenericName=ECU tuning suite
Comment=Tuning suite for T-SMEC (Dodge SMEC) calibrations
Exec=pentatune %f
Icon=pentatune
Terminal=false
Categories=Development;
StartupWMClass=pentatune
DESK
cp "$APPDIR/io.github.WarlockSyno.Pentatune.desktop" "$APPDIR/usr/share/applications/io.github.WarlockSyno.Pentatune.desktop"

cp "$PNG" "$APPDIR/pentatune.png"
cp "$PNG" "$APPDIR/.DirIcon"
cp "$PNG" "$APPDIR/usr/share/icons/hicolor/256x256/apps/pentatune.png"
cp "$SVG" "$APPDIR/usr/share/icons/hicolor/scalable/apps/pentatune.svg"
sed "s|<release version=\"[^\"]*\"|<release version=\"$VERSION\"|" "$METAINFO" \
    > "$APPDIR/usr/share/metainfo/io.github.WarlockSyno.Pentatune.appdata.xml"

mkdir -p "$OUT_DIR"
OUT="$OUT_DIR/Pentatune-$VERSION-x86_64.AppImage"
rm -f "$OUT"
# Validate the metainfo ourselves, offline: appimagetool's own check also tests
# that URLs are reachable, which fails while the repository is private.
if command -v appstreamcli >/dev/null 2>&1; then
    appstreamcli validate --no-net \
        "$APPDIR/usr/share/metainfo/io.github.WarlockSyno.Pentatune.appdata.xml" \
        || echo "warning: metainfo validation reported problems (see above)" >&2
fi
# APPIMAGE_EXTRACT_AND_RUN lets appimagetool itself run without FUSE.
ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN=1 "$TOOL" --no-appstream --comp zstd "$APPDIR" "$OUT"
chmod +x "$OUT"
echo "built $OUT ($(du -h "$OUT" | cut -f1))"
