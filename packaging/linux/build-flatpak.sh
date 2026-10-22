#!/usr/bin/env bash
# Build Pentatune-VERSION-x86_64.flatpak from a PyInstaller one-folder build.
# Usage: build-flatpak.sh DIST_DIR VERSION OUT_DIR
# Needs flatpak and flatpak-builder (or the org.flatpak.Builder flatpak) and
# network access to flathub for the KDE runtime/SDK (installed --user).
set -euo pipefail

APP_ID="io.github.WarlockSyno.Pentatune"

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
# THIRD_PARTY_LICENSES.txt is written by the PyInstaller spec (scripts/gen_third_party_licenses.py)
THIRD_PARTY="${PENTATUNE_LICENSES_DIR:-$REPO_ROOT/build/licenses}/THIRD_PARTY_LICENSES.txt"
for f in "$REPO_ROOT/LICENSE" "$REPO_ROOT/NOTICE" "$THIRD_PARTY"; do
    [ -f "$f" ] || { echo "missing $f (run pyinstaller first)" >&2; exit 1; }
done

if command -v flatpak-builder >/dev/null 2>&1; then
    BUILDER=(flatpak-builder)
else
    BUILDER=(flatpak run org.flatpak.Builder)
fi

flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo

# Work dir lives under OUT_DIR so it is also visible to the sandboxed builder.
WORK=$(mktemp -d -p "$OUT_DIR" .flatpak-work.XXXXXX)
trap 'rm -rf "$WORK"' EXIT
STAGE="$WORK/stage"
mkdir -p "$STAGE"

cp -a "$DIST_DIR" "$STAGE/pentatune"
cp "$SCRIPT_DIR/$APP_ID.desktop" "$STAGE/"
sed "s|<release version=\"[^\"]*\"|<release version=\"$VERSION\"|" \
    "$SCRIPT_DIR/$APP_ID.metainfo.xml" > "$STAGE/$APP_ID.metainfo.xml"
cp "$REPO_ROOT/packaging/pentatune.png" "$STAGE/icon-256.png"
cp "$REPO_ROOT/LICENSE" "$REPO_ROOT/NOTICE" "$THIRD_PARTY" "$STAGE/"
cp "$REPO_ROOT/src/tsmec/app/assets/pentatune.svg" "$STAGE/icon.svg"
cp "$SCRIPT_DIR/$APP_ID.yml" "$WORK/"

"${BUILDER[@]}" --user --force-clean --disable-rofiles-fuse \
    --install-deps-from=flathub \
    --state-dir="$WORK/state" --repo="$WORK/repo" \
    "$WORK/build" "$WORK/$APP_ID.yml"

OUT="$OUT_DIR/Pentatune-$VERSION-x86_64.flatpak"
rm -f "$OUT"
flatpak build-bundle \
    --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo \
    "$WORK/repo" "$OUT" "$APP_ID"

# Optional: keep the build tree for content inspection.
if [ -n "${KEEP_BUILD_FILES:-}" ]; then
    rm -rf "$KEEP_BUILD_FILES"
    cp -a "$WORK/build/files" "$KEEP_BUILD_FILES"
fi
echo "built $OUT ($(du -h "$OUT" | cut -f1))"
