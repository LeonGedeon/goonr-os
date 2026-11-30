# GoonR OS Installer

A small GTK 3 program that puts GoonR OS on a USB stick, for Linux
(`GoonR-OS-Installer-x86_64.AppImage`) and Windows (`GoonR-OS-Installer.exe`).
You choose the ISO, the stick, the live user's **name and password**, whether
to log in automatically, and whether to add **encrypted persistence**.

## What it writes

```
| ISO image (byte for byte) | p3: persistence (rest of stick) | p4: settings, 1 MiB |
   p1 iso9660, p2 EFI         type 0x83, left blank             type 0xda, raw block
```

- The ISO is written verbatim, except partition slots 3/4 of its MBR. Its first
  4 MiB, which hold the partition table, are written **last**. A flash that is
  interrupted or cancelled therefore leaves a stick that does not boot, never
  a half-written one that does.
- Before writing, the old partition table and the last MiB (a backup GPT) are
  zeroed. The first 256 MiB of the persistence partition are zeroed too, so a
  LUKS header from an earlier install cannot survive (same reason as in
  `privacy/flash-usb.sh`).
- p3 starts on the first MiB after the ISO, exactly as `flash-usb.sh` does it.
- The settings partition holds one 4 KiB text block (`GOONR-LIVECFG 1`): a
  random install id, the user name, the password as a **SHA-512 crypt hash**
  (`$6$`, the `/etc/shadow` format, never plaintext), `autologin`, and
  `persist=setup|none`.
- Everything is **read back and compared** at the end (whole ISO region,
  settings block, persistence head). The read-back bypasses the OS cache:
  `O_DIRECT` on Linux, `FILE_FLAG_NO_BUFFERING` on Windows.

## What happens on the stick

- `goonr-liveuser` (dinit boot service, before `artix-live` and LightDM) finds
  the settings block on the boot disk, validates every field (it is never
  sourced), renames `goonros`, sets the password for the user and root,
  updates `/etc/artools/live.conf` and LightDM autologin, and fixes
  `/home/goonros` paths in the skel config. On a persistent session it runs
  once per install id, so a later `passwd` is not overwritten.
- If persistence was chosen, p3 is blank and flagged. On the first boot,
  `goonr-persist-setup` asks for a passphrase. It temporarily switches the
  keyboard to Slovak QWERTZ, the layout the boot prompt uses, and accepts
  letters, digits and spaces only. Then `goonr-persist-format` creates LUKS2
  (aes-xts-plain64, 512-bit key, argon2id 256 MiB) plus ext4 with the usual
  labels. Reboot, and the initramfs hook unlocks it as before.
  This step lives on the stick because Windows cannot create LUKS volumes;
  Linux and Windows installs therefore behave the same.

## Safety checks

- Only removable or USB disks are listed and accepted, never the disk that
  holds the running system (Linux: `/`, `/usr`, `/boot`..., a live
  `/run/artix` medium; Windows: the Windows, system and page-file volumes).
  The privileged side checks this again; it does not trust the GUI.
- It refuses a disk that holds the ISO file itself, a disk whose size changed
  since you picked it, and disks with open device-mapper/LUKS or swap. Mounted
  stick partitions are unmounted (Linux) or locked and dismounted (Windows).
  If that fails, nothing is written.
- Linux: the GUI runs unprivileged. Only the small static
  `goonr-flash-helper` runs as root (via `pkexec`, falling back to `sudo -A`
  with a GTK password dialog). It receives only the password hash.
- Windows: the `.exe` asks for administrator rights (UAC) because raw disk
  access needs them.

## Building

```bash
make && make test          # native build + unprivileged tests (image files only)
REAL_ISO=../iso/xfce/goonros-xfce-dinit-YYYYMMDD-x86_64.iso GUI=1 make test
python3 tests/qemu-liveuser-test.py   # boots an installer-written image 3x in QEMU
./build-appimage.sh        # dist/GoonR-OS-Installer-x86_64.AppImage (ubuntu:22.04 in docker)
./build-windows.sh         # dist/GoonR-OS-Installer.exe (llvm-mingw + MSYS2 GTK, wine)
```

Toolchains and the MSYS2 runtime are cached in `~/.cache/goonr-installer`.
The AppImage needs glibc ≥ 2.35 (Ubuntu 22.04, Debian 12, Fedora 36 or newer).
The Windows build renders text with pango's FreeType/fontconfig backend
(`PANGOCAIRO_BACKEND=fc`), which reads the Windows font folder. The bundled
`etc/fonts` config is needed for that.

Test hooks (they only ever target a regular image file):
`GOONR_INSTALLER_TEST_TARGET=<file>` adds an image file as a target;
`GOONR_INSTALLER_AUTORUN=1` with `GOONR_TEST_{ISO,USER,PASSWORD,AUTOLOGIN,PERSIST}`
flashes it without dialogs; `GOONR_INSTALLER_SCREENSHOT=<png>` saves the window.

## Limits

- The ISO must contain `goonr-liveuser`, i.e. be built from this repository
  after the installer was added. On an older ISO the stick still boots, but as
  `goonros`/`goonros`, and the persistence partition stays empty.
- MBR only (the hybrid ISO is MBR), so at most 2 TiB of the stick is used.
- Sticks with 4096-byte logical sectors are refused (the hybrid ISO assumes 512).
- The `.exe` is not code-signed, so Windows SmartScreen warns on first start.
