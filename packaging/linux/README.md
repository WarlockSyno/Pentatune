# Linux packaging

Builds an AppImage and a Flatpak bundle from the PyInstaller one-folder output
(`dist/pentatune/`). Neither package is built from source here; both wrap that
folder, so build it first, on the oldest OS you want to support:

    pyinstaller packaging/tsmec.spec --noconfirm

## Files

| File | Purpose |
|---|---|
| `build-appimage.sh DIST_DIR VERSION OUT_DIR` | Writes `Pentatune-VERSION-x86_64.AppImage`. Downloads appimagetool 1.9.1 (pinned URL and sha256, cached in `~/.cache/pentatune-build`), runs it with `APPIMAGE_EXTRACT_AND_RUN=1` so no FUSE is needed. |
| `build-flatpak.sh DIST_DIR VERSION OUT_DIR` | Writes `Pentatune-VERSION-x86_64.flatpak`. Uses `flatpak-builder` if on PATH, else `flatpak run org.flatpak.Builder`. Installs the KDE runtime/SDK `--user` from flathub as needed. |
| `io.github.WarlockSyno.Pentatune.yml` | Flatpak manifest. |
| `io.github.WarlockSyno.Pentatune.desktop` | Flatpak desktop file (`Exec=pentatune`, app-id icon). |
| `io.github.WarlockSyno.Pentatune.metainfo.xml` | AppStream metainfo, shared by both packages. The `<release version>` is rewritten to VERSION at build time. |
| `smoke-test.sh appimage\|flatpak FILE` | Headless smoke test (see below). |

## Build

    packaging/linux/build-appimage.sh dist/pentatune 0.1.0 out
    packaging/linux/build-flatpak.sh  dist/pentatune 0.1.0 out

Set `KEEP_BUILD_FILES=/some/dir` to have build-flatpak.sh copy the final
`/app` tree there (for inspecting package contents).

## Smoke test

    packaging/linux/smoke-test.sh appimage out/Pentatune-0.1.0-x86_64.AppImage
    packaging/linux/smoke-test.sh flatpak  out/Pentatune-0.1.0-x86_64.flatpak

Each mode checks that `cli --help` exits 0 and prints usage, then starts the
GUI with `QT_QPA_PLATFORM=offscreen` under `timeout 8`; exit code 124 (still
running) is a pass, anything else prints the captured output and fails. No
display is needed. The flatpak mode installs the bundle with `--user` (needs the
flathub runtime reachable) and uninstalls it on exit.

## Design choices

- **Payload is the PyInstaller folder.** AppImage: `usr/lib/pentatune/`, started by `AppRun`.
  Flatpak: `/app/lib/pentatune/`, started by a wrapper `/app/bin/pentatune`.
  The manifest uses a `dir` source that the script stages, so no tarball hash is needed.
- **Strip is off in the Flatpak** (`build-options: strip: false`). Stripping
  would damage the archive PyInstaller appends to the executable.
- **Runtime: `org.kde.Platform//6.10`.** PyInstaller bundles its own Qt, so the
  runtime only has to supply what Qt's xcb and wayland plugins link against
  (libxcb-cursor, libxkbcommon(-x11), libEGL/GL, fontconfig, dbus, wayland
  client libs). Checked with `ldd` on the bundled `libqxcb.so` and
  `libqwayland.so` (27 system sonames): all are present in both KDE 6.10 and
  freedesktop 25.08, so the freedesktop runtime would also work. KDE was kept
  because it is a Qt-oriented runtime that carries those libraries by design,
  so it is less likely to lose one in a later release.
- **finish-args:** `x11`, `wayland`, `fallback-x11`, `ipc`, `dri` for display and
  GPU; `--filesystem=home` so tunes (.mpt, .tpl, .bin) can be opened and saved
  wherever the user keeps them; `--device=all` is deliberate: the FTDI
  Ostrich/logger cable shows up as `/dev/ttyUSB*` and appears only on hotplug,
  and Flatpak has no narrower permission for serial devices.
- **glibc matters.** PyInstaller copies host libraries (libglib, ...) into
  the folder. A folder built on a rolling distro (glibc 2.43) fails inside the
  Flatpak runtime ("GLIBC_2.43 not found"); one built on Ubuntu 22.04 (glibc
  2.35) works in both packages. Always build the folder on the oldest target.
  For the same reason a locally built AppImage proves the mechanics, not
  portability to old distributions.
- **AppStream.** appimagetool's built-in validator also checks that URLs are
  reachable, which fails for a private repository, so build-appimage.sh passes
  `--no-appstream` and runs `appstreamcli validate --no-net` itself when
  appstreamcli is installed.
