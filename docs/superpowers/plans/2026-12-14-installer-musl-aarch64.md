# Installer musl + aarch64 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One AppImage per CPU type (x86_64, aarch64) that runs on both glibc and musl distros.

**Architecture:** The AppImage gains a fallback runtime in `usr/lib/compat` (glibc, its loader, and the libraries linuxdeploy leaves to the host). AppRun probes the normal start path and uses the fallback only if the probe fails. `build-appimage.sh` takes the target CPU from `ARCH`.

**Tech Stack:** C11, GTK 3, POSIX sh/bash, Docker, linuxdeploy, appimagetool, QEMU user emulation.

**Spec:** `docs/superpowers/specs/2026-12-14-installer-musl-aarch64-design.md`

## Global Constraints

- Build base stays `ubuntu:22.04` (glibc 2.35).
- Output names: `dist/GoonR-OS-Installer-x86_64.AppImage`, `dist/GoonR-OS-Installer-aarch64.AppImage`.
- AppRun must work with busybox `sh`, `sed`, `mktemp`, `readlink`.
- `goonr-flash-helper` stays static. No change to the on-stick format.
- Tests write to regular image files only, never to a block device.
- Commits only with the user's approval; do not push.

## Review Focus

- ISO path with non-ASCII letters on a musl host (`Obrázky/`): flashes normally. Task 3.
- glibc older than 2.35 (Debian 11): the fallback starts, not a loader error. Task 3.
- Host `LD_PRELOAD` or `LD_LIBRARY_PATH` set: neither breaks the fallback. Task 3.
- Neither pkexec nor sudo installed: clear message, nothing written. Task 1.
- Host without FUSE (common on Alpine): `--appimage-extract-and-run` works and is documented. Tasks 3 and 5.

---

### Task 1: Program changes for the fallback path

**Files:** Modify `installer/src/main.c`, `installer/tests/test-installer.sh`

**Interfaces:**
- Produces: `goonr-installer --probe` prints `GOONR-PROBE OK` and exits 0 before GTK starts; env `GOONR_INSTALLER_BIN` overrides the path from `self_exe()`.

- [ ] **Step 1: Write failing tests** in `test-installer.sh`: `env -u DISPLAY -u WAYLAND_DISPLAY build/goonr-installer --probe` outputs exactly `GOONR-PROBE OK` with status 0.
- [ ] **Step 2: Run `make test`.** Expected: only the probe test fails.
- [ ] **Step 3: Implement.** Handle `--probe` beside `--askpass` in `main()`. `self_exe()` returns `GOONR_INSTALLER_BIN` if it is set and executable, else the `/proc/self/exe` link. Add `static gboolean have_elevation(void)` (pkexec or sudo in PATH); when it is false in `start_job()` for a real device, set `job_error` to: `Neither pkexec nor sudo is installed; nothing was written.\n\nRun the installer as root instead, for example with doas.` and call `job_done_ui()`.
- [ ] **Step 4: Run `GUI=1 make test`.** Expected: `failed: 0`. Check the no-elevation message once by hand with a `PATH` that has neither program. That check stops before any helper starts.
- [ ] **Step 5: Commit** (if approved).

### Task 2: Bundle the fallback and select it in AppRun

**Files:** Create `installer/data/AppRun`; modify `installer/build-appimage.sh`

**Interfaces:**
- Consumes: `--probe` and `GOONR_INSTALLER_BIN` from Task 1.
- Produces: `usr/lib/compat/ld.so` (the loader), `usr/lib/compat/*.so*`, `usr/lib/compat/locale/C.utf8`; env `GOONR_INSTALLER_COMPAT=1` forces the fallback.

- [ ] **Step 1: Add a build check that fails now:** after bundling, run `compat/ld.so --library-path compat:usr/lib --list` on the program and each pixbuf loader. The build fails on `not found` or on any library resolved outside the AppDir.
- [ ] **Step 2: Collect the fallback.** After linuxdeploy, follow `NEEDED` entries recursively from everything in the AppDir. Copy each library not in `usr/lib` into `compat/`, then the loader as `ld.so` and `/usr/lib/locale/C.utf8`.
- [ ] **Step 3: Move AppRun to `data/AppRun`** and apply these rules:
  - Set `LD_LIBRARY_PATH` only on the probe and program commands, never by `export`.
  - Run the probe with `LD_BIND_NOW=1`, output discarded.
  - Fallback: unset `LD_PRELOAD` and `LD_LIBRARY_PATH`, set `LOCPATH` and `LC_ALL=C.UTF-8`, then run `ld.so --library-path compat:usr/lib usr/bin/goonr-installer "$@"`.
  - Set `GOONR_INSTALLER_BIN` in both modes; keep the pixbuf cache cleanup and exit status.
- [ ] **Step 4: Build and run `--probe` on the host,** normally and with `GOONR_INSTALLER_COMPAT=1`. Expected: `GOONR-PROBE OK` twice. Record the size change.
- [ ] **Step 5: Commit** (if approved).

### Task 3: Distro tests

**Files:** Create `installer/tests/test-appimage.sh`; modify `installer/tests/test-installer.sh`, `installer/Makefile`

**Interfaces:**
- Consumes: the AppImage from Task 2.
- Produces: `INSTALLER=<command>` override for the GUI section of `test-installer.sh`; `make test-appimage ARCH=x86_64|aarch64`.

- [ ] **Step 1: Write the tests.** For each container, under Xvfb with a font installed, use the existing autorun hooks to flash a synthetic ISO into an image file. Assert `AUTORUN OK` and the existing layout, user, autologin and hash checks.

| Container | Expected start path |
|---|---|
| `alpine` (current stable) | fallback |
| `ghcr.io/void-linux/void-musl-full` | fallback |
| `debian:11` | fallback |
| `ubuntu:22.04` | host glibc |
| `ubuntu:24.04` | host glibc |

- [ ] **Step 2: Add the Review Focus cases on Alpine:** ISO under `Obrázky/`; `LD_PRELOAD=/nonexistent.so LD_LIBRARY_PATH=/lib`; every Alpine run uses `--appimage-extract-and-run`.
- [ ] **Step 3: Run the old AppImage on Alpine first.** Expected: it fails to start. This proves the test detects the problem.
- [ ] **Step 4: Run `make test-appimage ARCH=x86_64`.** Expected: all rows pass.
- [ ] **Step 5: Commit** (if approved).

### Task 4: aarch64 build

**Files:** Modify `installer/build-appimage.sh`

**Interfaces:**
- Produces: `ARCH=aarch64 ./build-appimage.sh`; `ARCH` defaults to `x86_64`.

- [ ] **Step 1: Enable ARM emulation** (needs the user's approval: a privileged container registers a kernel handler, lost on reboot): `docker run --privileged --rm tonistiigi/binfmt --install arm64`. Check: `docker run --rm --platform linux/arm64 ubuntu:22.04 uname -m` prints `aarch64`. The script itself only detects missing emulation and prints this command.
- [ ] **Step 2: Parameterize the script:** `--platform` (`linux/amd64`, `linux/arm64`), tool downloads, output name, and a per-CPU `build/` directory so x86_64 and ARM objects never mix. If emulation rejects the AppImage tools because of their `AI\x02` header bytes, zero bytes 8-10 in a cached copy used only for building.
- [ ] **Step 3: Build.** Expected: `file` reports `ARM aarch64` for the AppImage, program, helper and `ld.so`.
- [ ] **Step 4: Run `make test-appimage ARCH=aarch64`** on Alpine and ubuntu:22.04, then rebuild and retest x86_64. Expected: all pass.
- [ ] **Step 5: Commit** (if approved).

### Task 5: Documentation

**Files:** Modify `installer/README.md`, `README.md`

- [ ] **Step 1: Update** the download names, build and test commands, and the old "needs glibc ≥ 2.35" text. Document `GOONR_INSTALLER_COMPAT`, `--appimage-extract-and-run`, the pkexec/sudo requirement or running as root, and that the stick boots x86_64 PCs only.
- [ ] **Step 2: Run every documented build and test command once.** Expected: each works as written.
- [ ] **Step 3: Commit** (if approved), then add a session note to the Obsidian vault.

## Not covered by these tests

Elevation through a real polkit agent on musl, writing to a physical stick from a
musl host, and real ARM hardware. The final report must say so.
