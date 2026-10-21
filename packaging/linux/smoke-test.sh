#!/usr/bin/env bash
# Headless smoke test. Usage: smoke-test.sh appimage|flatpak PACKAGE_FILE
# Checks: `cli --help` exits 0 and prints usage; the GUI stays alive 8 s with
# QT_QPA_PLATFORM=offscreen (timeout exit 124 = still running = pass).
# No display needed. The flatpak mode installs --user and uninstalls on exit.
set -uo pipefail

APP_ID="io.github.WarlockSyno.Pentatune"
if [ "$#" -ne 2 ]; then
    echo "usage: $0 appimage|flatpak PACKAGE_FILE" >&2
    exit 2
fi
MODE=$1
PKG=$(readlink -f "$2")
[ -f "$PKG" ] || { echo "no such file: $PKG" >&2; exit 2; }

ERR=$(mktemp)
OUTF=$(mktemp)
# shellcheck disable=SC2329  # invoked via trap
cleanup() {
    rm -f "$ERR" "$OUTF"
    if [ "$MODE" = flatpak ]; then
        flatpak kill "$APP_ID" >/dev/null 2>&1 || true
        flatpak uninstall --user -y "$APP_ID" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

case "$MODE" in
    appimage)
        chmod +x "$PKG"
        export APPIMAGE_EXTRACT_AND_RUN=1
        run_cli() { "$PKG" cli --help; }
        run_gui() { QT_QPA_PLATFORM=offscreen timeout 8 "$PKG"; }
        ;;
    flatpak)
        flatpak install --user -y --noninteractive --bundle "$PKG" || { echo "FAIL: install"; exit 1; }
        run_cli() { flatpak run "$APP_ID" cli --help; }
        run_gui() { timeout 8 flatpak run --env=QT_QPA_PLATFORM=offscreen "$APP_ID"; }
        ;;
    *) echo "unknown mode $MODE" >&2; exit 2 ;;
esac

fail=0
run_cli >"$OUTF" 2>"$ERR"
rc=$?
echo "cli --help: exit $rc"
head -n 5 "$OUTF"
if [ "$rc" -ne 0 ] || ! grep -qi 'usage' "$OUTF"; then
    echo "FAIL: cli --help"; cat "$ERR"; fail=1
fi

run_gui >"$OUTF" 2>"$ERR"
rc=$?
echo "gui offscreen 8s: exit $rc (124 = still running when timeout killed it)"
if [ "$rc" -ne 124 ]; then
    echo "FAIL: gui exited early"; cat "$OUTF"; cat "$ERR"; fail=1
fi

if [ "$fail" -eq 0 ]; then echo "PASS: $MODE"; fi
exit "$fail"
