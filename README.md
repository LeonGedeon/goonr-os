# GoonR OS

A privacy-focused live USB system based on [Artix Linux](https://artixlinux.org)
(Xfce + dinit, no systemd), built with `artools`.

- **Encrypted persistence.** Your files, settings and installed programs live
  in a LUKS2 partition on the stick (AES-XTS, Argon2id). At boot, type the
  passphrase to unlock it, or press Enter for a fresh session that forgets
  everything.
- **Tor and I2P.** An optional system mode sends all TCP and DNS through Tor
  (nftables). The Tor Browser and a hardened LibreWolf for I2P are included.
- **Privacy widget.** A desktop card with tracker blocking, Tor/I2P toggles
  and a fake location.
- **Installer.** A GTK app for Linux and Windows writes the stick. You choose
  your own user name and password; the encrypted persistence is set up on
  the first boot.

## Install

1. Download the ISO and the installer for your system from
   [Releases](../../releases):
   - Linux: `GoonR-OS-Installer-x86_64.AppImage` (`chmod +x` it, then run it),
     on glibc and musl distros alike. If it cannot start because FUSE is
     missing (common on Alpine), add `--appimage-extract-and-run`. On an ARM computer use
     `GoonR-OS-Installer-aarch64.AppImage`; the stick it writes still boots
     x86_64 PCs only.
   - Windows: `GoonR-OS-Installer.exe` (SmartScreen warns because it is not
     signed: *More info → Run anyway*)
2. Pick the ISO, the USB stick (8 GB or more), and a user name and password,
   then click **Install**. Everything on the stick is erased.
3. Boot from the stick. On the first boot GoonR OS asks you to choose the
   passphrase for the encrypted persistence, then reboot.

Check the downloads against `SHA256SUMS` from the release.

Without the installer, write the ISO with `dd`. The stick then boots as
`goonros` / `goonros`. `privacy/flash-usb.sh` (Linux, root) also adds the
encrypted persistence.

## Repository layout

| Path | Contents |
|---|---|
| `iso-profiles/xfce/` | The GoonR OS profile: packages, services, and the `root-overlay/` that holds all the custom configuration and tools |
| `privacy/` | Initramfs persistence hook, artools patches, the ISO build script and QEMU tests ([details](privacy/README.md)) |
| `installer/` | The GTK USB installer for Linux and Windows ([details](installer/README.md)) |

Building the ISO needs an Artix/Arch host with `artools` and root:
`sudo privacy/build-privacy.sh`. The scripts work from any clone location:
they take the checkout root from their own path and pass it to `buildiso` as
`WORKSPACE_DIR`, so the profile is read from `iso-profiles/` and the ISO is
written to `iso/` inside the clone.

## Notes

- This is a live system, not Tails. System mode does not tunnel UDP, and
  the live user has passwordless `sudo`.
- If you forget the persistence passphrase, the data is gone; there is no
  recovery.

## License

GPL-3.0-or-later (see [LICENSE](LICENSE)). Based on Artix Linux
`iso-profiles` and `artools`. The bundled third-party software (GTK, Tor,
LibreWolf, …) keeps its own license.
