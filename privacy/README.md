# Artix privacy USB — encrypted persistent storage

This directory contains the changes that turn the Artix xfce (dinit) live ISO
into a USB privacy system with **full-system persistence on an encrypted LUKS2
partition**.

## How it works

- The writable overlay of the live root is placed on an ext4 filesystem inside a
  LUKS2 container labelled `ARTIX_PERSIST`.
- At boot the initramfs finds that container (preferably on the same physical
  disk as the live medium), prompts for a passphrase and unlocks it.
- If the passphrase is skipped or wrong three times, the system boots normally
  using a RAM overlay, so no persisted data is exposed or modified.
- The stock Artix `.cow` / dm-snapshot persistence path is not used: for these
  SquashFS ISOs it never engaged, and it would have limited persistence to a
  fixed-size sparse file. This setup uses the whole partition instead.

Boot flow:

1. `bootfs` initramfs is generated with a patched `/etc/initcpio/hooks/artix`
   (from `privacy/initcpio/artix`) and its install hook.
2. The hook unlocks the LUKS volume and mounts it at `/run/artix/cowspace`.
3. Overlayfs uses `…/persistent_artix/overlayfs/upper` as the upperdir and
   `…/work` as the workdir, so every change (packages, configs, home files)
   is written to the encrypted partition.

## Pre-flash hardening (2026-11-07)

These are deliberate changes made before writing the image to a physical stick:

- **LUKS safety:** if `cryptsetup isLuks` fails, the partition is *only* used
  when `blkid` reports the filesystem type as `ext4`. A corrupted LUKS header,
  or an attacker-supplied non-LUKS partition with the persistence label, falls
  back to the volatile tmpfs session. Persistent-storage mount failures also
  fall back to tmpfs instead of opening `launch_interactive_shell`.
- **Stable overlay directory:** `cow_directory` is pinned to `persistent_artix`
  so a new monthly ISO label (`ARTIX_YYYYMM`) does not make existing data look
  lost. The tradeoff is that an old upper layer can shadow files from a newer
  lower layer; the hook prints a warning when the ISO label changes. Use
  `cow_directory=<name>` to keep overlays side by side.
- **Keymap:** the initramfs gets `/etc/vconsole.conf` with `KEYMAP=sk-qwertz`
  (`privacy/vconsole.conf`). The existing mkinitcpio `keymap` hook now applies
  the Slovak QWERTZ layout to the LUKS prompt instead of defaulting to US.
- **Repositories:** `system-gremlins`, `world-gremlins`, `galaxy-gremlins`,
  `lib32-gremlins` and `chaotic-aur` are removed from the profile's
  `pacman.conf`. Only stable Artix repositories remain.
- **Package/service trimming:** `cupsd`, `bluetoothd`, `hexchat`,
  `broadcom-wl`, `virtualbox-guest-utils`, `nbd`, `mkinitcpio-nfs-utils`,
  `networkmanager-dinit` and the unused openrc/runit/s6 package blocks are
  gone. The image is dinit-only.
- **Shutdown teardown:** dinit's `/usr/lib/dinit/shutdown-hook` handles
  overlay unmount and LUKS mapper close on normal poweroff (it runs
  `umount -r -a`, `mount -n -o remount,ro /`, `sync`, `cryptsetup remaining
  stop`). `privacy/artix_shutdown` is **not installed in the initramfs**:
  the initramfs ends with `exec ... switch_root /sysroot "$init"` and never
  reaches its `/shutdown` script on a normal boot. The QEMU desktop poweroff
  left p3 dirty. **Unresolved (likely cause, not yet confirmed):** `umount -r
  -a` cannot unmount the ext4 under
  `/run/artix/cowspace` while the root overlay uses it as upperdir, so it is
  only remounted read-only and `cryptsetup remaining stop` cannot close the
  mapper. Check the state after a QEMU desktop poweroff with `dumpe2fs -h` on
  the unlocked p3 before trusting day-to-day persistence.
- **Stale container cleanup:** `flash-usb.sh` zeroes the first 256 MiB of the
  new p3 before `luksFormat`. When the new ISO is smaller than the previous
  one, the old p3 starts inside the new p3; without this its LUKS header would
  survive in plaintext inside the new data area.
- **Artools library:** only `privacy/artools-lib.patch` is kept (it patches
  `iso/initcpio.sh` for the hook/keymap and `iso/services.sh` for the
  `userspawn` boot.d link, and was regenerated with `diff -u` against the stock
  files on 2026-11-07 after a hand-edited version corrupted it); the build
  script copies `/usr/share/artools/lib` to `/tmp/opencode/artools-lib`,
  dry-runs the patch (failing clearly on upstream drift), then builds with the
  patched copy via `LIBDIR`. The full library is no longer vendored.
- **Tests:** the harness now lives in `privacy/tests/` (not tmpfs).

## Files

| Path | Purpose |
|---|---|
| `initcpio/artix` | Patched Artix initramfs hook (unlock + safe overlay persistence) |
| `initcpio/install-artix` | Patched mkinitcpio install hook (cryptsetup, dm-crypt, crypto modules) |
| `artix_shutdown` | Reference shutdown implementation (no longer installed in initramfs; dinit's shutdown-hook handles teardown) |
| `vconsole.conf` | Initramfs/runtime keymap (`sk-qwertz`) |
| `artools-lib.patch` | The only artools change; applied to a temporary copy at build time |
| `build-privacy.sh` | Incremental ISO rebuild (bootfs; rootfs/livefs on profile change) + verification |
| `flash-usb.sh` | Writes the ISO, appends partition 3, creates LUKS2 + ext4 |
| `tests/` | Flash and QEMU test harness |

`/usr/share/artools/lib` is **not** modified. The build script passes the
patched temporary copy through `LIBDIR`, which `buildiso` honours.

## Build

```bash
SUDO_ASKPASS=/tmp/opencode/askpass.sh sudo -A \
  /home/leongedeon/artools-workspace/privacy/build-privacy.sh
```

`bootfs` (initramfs) is always rebuilt. `rootfs` and `livefs` are reused only
when the profile inputs are unchanged: the script hashes `iso-profiles/xfce`
and `iso-profiles/common` into
`/var/lib/artools/buildiso/xfce/artix/privacy-profile.sha256` and removes
`rootfs`/`livefs` when the hash differs (or when no state file exists). This
makes package/profile edits take effect without a manual clean. Set
`FORCE_FULL=1` to force a full rebuild explicitly:

```bash
FORCE_FULL=1 SUDO_ASKPASS=/tmp/opencode/askpass.sh sudo -A \
  /home/leongedeon/artools-workspace/privacy/build-privacy.sh
```

## Version control

`/home/leongedeon/artools-workspace` is a git repository. Tracked:
`privacy/`, `iso-profiles/`, `rebuild-xfce-no-calamares.sh`. Ignored: `iso/`,
`iso-profiles.git/` (upstream reference clone), `iso-profiles.bak/`,
`__pycache__/`.

## Flash a USB stick

```bash
sudo /home/leongedeon/artools-workspace/privacy/flash-usb.sh /dev/sdX
```

The script:

1. shows `lsblk` for the target before doing anything;
2. warns if the device is not removable or not on the USB transport;
3. refuses the disk that contains the running root filesystem, mounted
   partitions and active swap;
4. asks you to type the exact device path (not `ERASE`);
5. `dd`s the ISO to the whole device (keeps the ISO's MBR/UEFI boot code);
6. appends MBR partition 3 right after the ISO;
7. zeroes the first 256 MiB of p3 (`WIPE_HEAD_MIB=` overrides). This removes a
   stale LUKS header from an older, larger ISO that would otherwise sit in
   plaintext inside the new container;
8. LUKS2-formats partition 3 (label `ARTIX_PERSIST`, argon2id, 256 MiB memory)
   and asks for the passphrase;
9. creates ext4 (label `ARTIX_PERSIST_FS`) inside it.

At boot, entering the passphrase gives full persistence; pressing Enter or
failing three times gives a normal volatile live session.

`LUKS_KEYFILE=/path/to/file` can replace the interactive prompt (used by the
tests). The file bytes are the passphrase verbatim — no trailing newline.

## Persistence directory (deliberate choice)

`cow_directory` is pinned to `persistent_artix`, **not**
`persistent_${label}`. This keeps data across ISO rebuilds whose label changes
from `ARTIX_202611` to `ARTIX_202612`, etc.

The cost is stale-file shadowing: the old upper layer is still layered over the
new lower layer, so an old binary or config can hide a newer one. The hook
stores the ISO label in `persistent_artix/iso_label` and prints a warning when
it changes. To start clean without deleting the old data, boot with
`cow_directory=persistent_artix_$(date +%Y%m)`; to reset, remove the
`overlayfs` directory after unlocking (or from another system).

## Keymap and passphrase

The initramfs uses `KEYMAP=sk-qwertz` from `privacy/vconsole.conf`, so the LUKS
prompt matches a Slovak QWERTZ keyboard (y/z swapped compared with US). Accented
characters are available, but an ASCII-only passphrase is still safer if you
ever have to type it on a different layout.

If you change the keymap, update `privacy/vconsole.conf`; the build copies it
into the initramfs, and the profile's `root-overlay/etc/vconsole.conf` symlink
uses the same file for the running console.

## Live user, sudo and Tor

- The live session still autologins as `artix` / `artix`, and `wheel` has
  passwordless sudo (stock live behaviour). LUKS is the protection for data at
  rest; once the stick is unlocked, the running session is effectively trusted.
  For a second factor, change the user password on the first persistent boot
  (`passwd`) and disable LightDM autologin
  (`/etc/lightdm/lightdm.conf`, remove `autologin-user=artix`); both changes
  persist in the encrypted overlay.
- Tor/i2pd are **not** installed in this image. The network manager is connman.
  If Tor is added later, do not let connman's DHCP DNS leak outside Tor: run
  Tor's DNSPort and point `/etc/resolv.conf` at it (or use a Tor-only network
  namespace). Decide the DNS path before enabling Tor/i2pd.

## Verified

Earlier build (2026-11-07) on a 2.5 GiB loop image (`/tmp/opencode/testusb.img`),
flashed by `flash-usb.sh`, then booted in QEMU (`-enable-kvm`, virtio disk,
serial console) with the ISO kernel/initramfs and the stock cmdline
`label=ARTIX_202611 overlay=livefs`:

| Scenario | Result |
|---|---|
| Correct passphrase | `cryptsetup` unlocks `ARTIX_PERSIST`; `/dev/mapper/artix_persist` mounted rw at `/run/artix/cowspace`; overlay upper on the encrypted partition |
| Reboot, correct passphrase | `/root/qemu-persist-marker` still present (`persisted-across-reboot`) |
| Three wrong passphrases | `Too many failed attempts; booting without persistent storage.` → tmpfs cowspace (256M), marker invisible, system boots |
| Enter (empty passphrase) | `No passphrase entered; booting without persistent storage.` → tmpfs cowspace, marker invisible |

The flash test also verified: partition 3 appended at sector 3409920 (after the
ISO), LUKS2 label `ARTIX_PERSIST`, ext4 label `ARTIX_PERSIST_FS`, and a marker
file surviving close/re-open.

### Hardened rebuild (2026-11-07 21:46)

SHA-256 `e4622f9d4150c25e76102e4f86d403e2e34bbb563912b31da55d779820d4190f`.

- `build-privacy.sh` exited 0; all initramfs checks printed `ok`
  (`hooks/artix`, `usr/bin/cryptsetup`, `dm-crypt`, `13-dm-disk.rules`,
  `keymap.bin`), and the hook copy matches `privacy/initcpio/artix`.
- New CI-style check: the build now fails if any symlink under
  `/etc/dinit.d` in `livefs` or `rootfs` is dangling (the livefs links are
  resolved against a union of both images).
- Fixed the dangling `dinit-user-spawn` entry: `userspawn` replaced that
  service (`userspawn-dinit` provides `init-userspawn`/`dinit-user-spawn`), so
  `privacy/artools-lib.patch` now links `/etc/dinit.d/userspawn` and tolerates
  a rootfs that already ships the entry. The `dinit` boot log no longer prints
  `Ignoring unresolved dependency 'dinit-user-spawn'`.
- `keymap.bin` is byte-identical to `loadkeys -b sk-qwertz` (and differs from
  the US map), so the LUKS prompt uses Slovak QWERTZ.
- Rootfs `/etc/vconsole.conf` contains `KEYMAP=sk-qwertz`.
- Rootfs `pacman.conf` repositories: `system`, `world`, `galaxy`, `universe`,
  `lib32`. No `*-gremlins`, no `chaotic-aur`.
- No `calamares`, `cupsd`, `bluetoothd`, `NetworkManager` or `hexchat`
  binaries. `livefs` `boot.d`: `acpid artix-live connmand cronie lightdm
  metalog pacman-init`; `rootfs` `boot.d` adds `logind` and `userspawn`; user
  `boot.d`: `dbus pipewire pipewire-pulse wireplumber`.
- `bluez-libs` and `libcups` remain only as dependency libraries; the inert
  Calamares config directories remain without the binary; `nfs-utils` remains
  from the shared base profile.
- `rootfs.img` and `livefs.img` md5 sidecars verified.
- Unprivileged plain-persistence gate (`qemu-plain-test.py`): ext4 on p3 is
  accepted with the unencrypted warning, becomes the overlay upper, and a
  marker survives a reboot; ext2 with the same label is refused and the system
  falls back to tmpfs with no marker.
- Graphical boot in QEMU (stock cmdline, no `console=` override, bochs-display
  KMS): lightdm autologins `artix` and the X session is live at ~10 s.
  `Ctrl+Alt+F2` shows a text VT (3 colours) and `Ctrl+Alt+F7` returns to the
  graphical session, which proves an X server owns VT7.

### Stick test (2026-11-08, ISO rebuilt 22:52 from commit e37e4a2)

Flashed with `flash-usb.sh`, booted in QEMU as a raw disk, unlocked, wrote
`/root/shutdown-marker`, normal XFCE poweroff, then checked from the host:

- Hook engaged: `persistent_artix/` with `iso_label` = `ARTIX_202611`;
  `Last mounted on: /run/artix/cowspace`.
- Marker `ok` present after poweroff and one rw mount (journal replay).
- Poweroff is **not** a clean unmount: `needs_recovery` and `orphan_present`
  were still set, and the unreplayed fs looked empty (12 files) until the
  journal was replayed. After replay `e2fsck -fn` is clean (205 files).
  Boot-time mount replays the journal, so no data is lost, but never mount p3
  with `noload`. ISO SHA-256 (22:52 build):
  `d555448b5abef995fcabc94e4cb9ca55e8949c56a23d860ca6794decab2c7b16`; the 21:46
  hash above belongs to the previous build.

**Still to verify on real hardware:** LUKS prompt/keymap with a passphrase that
  contains y/z, and the package trims on the physical machine.

Harness: `privacy/tests/test-flash.sh`, `privacy/tests/qemu-test.py`,
`privacy/tests/qemu-boot-check.py`, `privacy/tests/qemu-plain-test.py`.

## Notes

- Boot arguments understood by the hook: `persist=0` (disable), `persist_label=`,
  `persist_device=`, `persist_mapper=`, `persist_tries=`, `cow_label=`,
  `cow_directory=`.
- The hook accepts the **unencrypted** path only for an `ext4` filesystem and
  prints a warning. That mode gives no confidentiality.
- The LUKS passphrase is **not** stored anywhere. Losing it means losing the
  persisted data (the live ISO still boots).
- Because the overlay upper lives on the encrypted partition, the whole session
  (installed packages, `/etc`, `/home/artix`, …) persists.
- The ISO's built-in `label=ARTIX_YYYYMM` and `overlay=livefs` arguments are
  unchanged.
