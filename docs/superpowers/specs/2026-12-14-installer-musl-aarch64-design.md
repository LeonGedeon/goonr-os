# Installer: musl and aarch64 support

Status: single-AppImage approach approved 2026-12-14; aarch64 added in the same reply.

## Intent

One Linux download that works on glibc and musl distros (Alpine, Void musl),
because picking between libc builds is inconvenient. Also run on aarch64.

## Goals

- `GoonR-OS-Installer-x86_64.AppImage` runs on glibc and musl hosts.
- `GoonR-OS-Installer-aarch64.AppImage` does the same on ARM. It is a second
  file because an AppImage is an ELF program for one CPU type.
- Hosts that work today keep using their own glibc and the same libraries.

## Non-goals

- A musl-based or aarch64 GoonR OS. The ISO stays x86_64, so a stick written on
  an ARM machine boots x86_64 PCs only. The README says so.
- Windows on ARM; changes to what is written to the stick.

## Approaches

1. **Bundle glibc as a fallback (chosen).** One file per CPU, current build kept.
   Costs some size and a second start path.
2. Separate Alpine-built AppImage: native musl, but two files to choose from and
   two builds to maintain.
3. Fully static GTK 3: no fallback needed, but fragile (pixbuf loaders, GIO).

## Design

- `usr/lib/compat/` holds the glibc loader, glibc, and every library that
  linuxdeploy leaves to the host (X11, xcb, fontconfig, freetype, harfbuzz,
  fribidi, wayland-client, libstdc++, libgcc_s, zlib, gpg-error) plus their
  dependencies, and the `C.utf8` locale.
- The bundled glibc comes from Ubuntu 24.04, newer than the 22.04 build base:
  before 2.36, `ld.so program` breaks `getauxval()` on aarch64 (bug 23293).
- The MIME cache is bundled too; OpenGL and host GTK/GIO plugins are off in
  fallback mode, because they load host libraries that do not fit.
- AppRun runs `goonr-installer --probe` with the host's glibc. If that fails, it
  starts the program through the bundled loader. `GOONR_INSTALLER_COMPAT=1`
  forces the fallback for testing and bug reports.
- AppRun no longer exports `LD_LIBRARY_PATH` to host tools such as `sed`.
- Under the bundled loader `/proc/self/exe` is the loader, so AppRun passes the
  program path in `GOONR_INSTALLER_BIN`.
- Elevation stays pkexec, then `sudo -A`. With neither, nothing is written and
  the message says to run the installer as root (for example with `doas`).
- aarch64 is built by the same script in an arm64 ubuntu:22.04 container through
  QEMU user emulation.

## Left to the builder

File layout inside `compat/`, container details, and test wrapper structure.
