# Privacy USB test harness

These scripts used to live in `/tmp/opencode` (tmpfs) and disappeared on
reboot. They now live with the project.

## Prerequisites

- Run as root (the loop image and LUKS devices need it).
- `qemu-system-x86_64`, KVM, `cryptsetup`, `xorriso`, `sfdisk`, `blkid`.
- A recent ISO in `iso/xfce/` (or set `ISO=/path/to.iso`).
- `/tmp/opencode` must exist; `build-privacy.sh` and the tests create it.

## Flash test (loop image, no real USB)

```bash
sudo privacy/tests/test-flash.sh
```

This creates a 2.5 GiB image under `/tmp/opencode/usbtest`, runs
`privacy/flash-usb.sh` against the loop device, and verifies the LUKS and ext4
labels plus a marker surviving close/re-open. The new flash script asks you to
type the device path; the test pipes `/dev/loopN` automatically.

## QEMU persistence scenarios

```bash
sudo privacy/tests/qemu-test.py write verify wrong skip
```

The script extracts the kernel, microcode and initramfs from the ISO if needed.
`write` unlocks persistence and writes a marker, `verify` reboots and checks it,
`wrong` enters three bad passphrases, `skip` presses Enter. All four should
finish without an interactive root shell.

Test passphrase: `testpass123` (or set `PASS=...`). The test key file is
`/tmp/opencode/luks-test.key` and must not have a trailing newline.

## Plain ext4 gate (unprivileged)

```bash
python3 privacy/tests/qemu-plain-test.py build write verify reject
```

This creates disk-backed images in `/var/tmp/opencode/persist-plain` (ISO bytes
plus an appended p3; `ext4.img` and `ext2.img`, both labelled `ARTIX_PERSIST`)
and boots the ISO kernel/initramfs with `init=/bin/sh`. It needs no root, loop
devices or LUKS mapper. It verifies:

- ext4 on p3 is accepted with the unencrypted warning, used as the overlay
  upper, and a marker survives a reboot;
- ext2 on p3 (same label) is refused and the system falls back to the tmpfs
  overlay with no marker visible.

Delete the directory afterwards (the images take ~2 × 2.5 GiB).

## Shutdown test (still required on real hardware)

The old verification only used `init=/bin/sh`, so it never exercised dinit's
normal shutdown path. On the real stick:

1. Boot, unlock persistence, log in to the desktop.
2. Create a marker, e.g. `echo ok | sudo tee /root/shutdown-marker`.
3. Shut down normally from the desktop menu (or `sudo dinitctl shutdown`).
4. Confirm the machine powers off without dropping to an emergency/root shell.
5. Boot again, unlock, and confirm the marker is still present.

Status (2026-11-07 QEMU desktop poweroff): the hook engaged and the marker
survived, but ext4 on p3 still showed `needs_recovery` and `orphan_present`
afterwards (journal replay needed on the next mount). `privacy/artix_shutdown`
is not installed in the initramfs (see `../README.md`), so dinit's
`/usr/lib/dinit/shutdown-hook` is the only teardown path. After the shutdown,
run `dumpe2fs -h` on the unlocked p3, then mount it rw once, unmount it and
run `e2fsck -fn`; it must come back clean. If a real shutdown leaves the
mapper busy or the marker missing, capture the console log.
