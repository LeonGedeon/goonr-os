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
plus an appended p3; `ext4.img` and `ext2.img`, both labelled `GOONROS_PERSIST`)
and boots the ISO kernel/initramfs with `init=/bin/sh`. It needs no root, loop
devices or LUKS mapper. It verifies:

- ext4 on p3 is accepted with the unencrypted warning, used as the overlay
  upper, and a marker survives a reboot;
- ext2 on p3 (same label) is refused and the system falls back to the tmpfs
  overlay with no marker visible.

Delete the directory afterwards (the images take ~2 × 2.5 GiB).

## Privacy net (Tor/I2P + nftables) test, unprivileged

```bash
python3 privacy/tests/qemu-privacy-test.py
```

Boots the ISO with `init=/bin/sh`, writes `TOR_MODE=system` into
`/etc/privacy/privacy.conf`, adds a serial getty on ttyS0 (agettty 115200) and
execs dinit, so `privacy-net` applies the firewall before `connmand` — the real
boot path. Then it logs in as `goonros`/`goonros` over ttyS0 and checks:

- `privacy-net` applied system mode at boot and logged it;
- the `inet privacy` table exists, tor listens only on loopback
  (`127.0.0.1`/`[::1]` on `9040`/`9050`/`5353`, nothing on `0.0.0.0`);
- `connmand` runs with `--nodnsproxy`, writes a `nameserver` line into
  `/etc/resolv.conf`, and nothing listens on `:53`;
- DNS and transparent TCP go through tor: `getent hosts torproject.org` and
  `https://check.torproject.org/api/ip` report `"IsTor":true`;
- leaks are blocked: IPv6 curl, ICMP to 8.8.8.8 and the LAN gateway fail;
- `privacy-mode set TOR_MODE browsers` removes the table and allows direct
  traffic; back to `system` re-applies it;
- `I2P_DIRECT_IN_SYSTEM_MODE=yes` adds the i2pd skuid exception and starts
  i2pd, `no` stops it again;
- with `/usr/bin/nft` made non-executable, `privacy-net` fails, logs
  `FATAL: cannot install firewall rules`, but `connmand` stays started and the
  network still works;
- `privacy-settings` (with a fake `zenity` on `PATH`) writes the config;
- file modes: `privacy-mode`/`privacy-settings` 0755, config/torrc/service
  0644, `/etc/sudoers.d/20-privacy` 0440 and valid per `visudo -c`.

No root, loop devices or persistence partition needed. Kernel/initramfs are
extracted from the newest `iso/xfce/goonros-xfce-dinit-*.iso` into
`/tmp/opencode/privacy-test/`; set `ISO=` to pick another image. The full
serial transcript is written to `/tmp/opencode/privacy-test.log`.

## Browser launch test, unprivileged

```bash
python3 privacy/tests/qemu-browser-test.py
```

Boots the ISO with the default `TOR_MODE=browsers` / `I2P=on` config and the
normal dinit path, then:

- waits for i2pd and its `127.0.0.1:4444` HTTP proxy;
- starts the real LibreWolf headless with
  `librewolf-i2p --headless --screenshot`, proving the launcher, the private
  app tree and the I2P profile work; checks that `user.js` was seeded in
  `~/.local/share/librewolf-i2p/profile` and that a later launch preserves a
  user edit instead of overwriting it;
- checks the profile pins HTTP/HTTPS to `127.0.0.1:4444`, clears
  `no_proxies_on`, disables direct fallback, HTTP/3, WebRTC and DNS prefetch,
  and that the app-tree policies name I2P Search, use `/search?q=` and block
  clearnet;
- renders I2P Search in the real app tree with a fresh profile and a
  headless screenshot, then requests it directly through the proxy and checks
  for result blocks; the fresh profile avoids the stale lock left by the
  timed-out clearnet check. An upstream outage is reported but does not fail
  the suite, because the destination is outside our control;
- runs `torbrowser-privacy` against a stub at the exact per-user path used by
  `torbrowser-launcher` 0.3.9
  (`~/.local/share/torbrowser/tbb/<arch>/tor-browser/start-tor-browser.desktop`);
  in `system` mode it must export `TOR_SKIP_LAUNCH=1` and
  `TOR_SOCKS_HOST/PORT=127.0.0.1/9050`;
- removes the stub and checks the fallback to `torbrowser-launcher`;
- switches to system mode and checks that `librewolf-i2p` refuses to start
  when i2pd is stopped.

The actual Tor Browser bundle is not downloaded by the test (that is
`torbrowser-launcher`'s first-run job), so the Tor side uses a stub that records
its arguments and environment.  LibreWolf is launched for real.  Transcript:
`/tmp/opencode/browser-test.log`.

## LUKS prompt on the VGA console, not only on serial (root)

```bash
sudo privacy/tests/qemu-vga-prompt-test.py
```

Two phases on one throw-away image (ISO + LUKS2 `GOONROS_PERSIST` p3, as the real
stick):

- **REPRO** boots the ISO kernel with the cmdline that was on the flashed stick
  (`... console=ttyS0,115200`, no `console=tty0`) and a serial port that is
  present but never answers (`-serial file:`). The hook asks for the passphrase
  on ttyS0 (visible in the serial log) and blocks forever: the VGA screen shows
  nothing after the firmware. This is exactly what a physical PC with a 16550A
  and no serial connector does.
- **FIXED** boots the same image through the ISO's own GRUB menu, so the cmdline
  really comes from `/boot/grub/kernels.cfg` inside the built ISO. The prompt
  must be readable on the 1024x768 text console, the passphrase typed with
  monitor `sendkey` must unlock p3, and `/boot/grub/kernels.cfg` must keep
  `console=ttyS0` for kernel debugging.

The screendumps are decoded by exact PSF 8x16 glyph matching (no OCR) and kept
in `/tmp/opencode/vga-prompt/{repro,fixed}/`. Note: the exact matching only
holds for the Linux console font; the firmware/SeaBIOS screen in the REPRO phase
uses a different font, so there it is only used to look for the *absence* of a
string — the real REPRO evidence is the frozen screen plus the serial log.
Host-side confirmation: the LUKS container is re-opened and
`persistent_artix/overlayfs/upper` must exist.
`MENU_DOWN=n` overrides the number of Down presses used to pick the boot entry
(the default is 3, i.e. `From Stick/HDD`, which shares its cmdline with
`From CD/DVD/ISO`).

### Why the console order matters

The **last** `console=` on the kernel command line becomes `/dev/console`. The
initramfs hook writes its prompts to stdout and reads the passphrase with
`read -s`, both of which are `/dev/console`. So `console=ttyS0` alone sends the
prompt to a port nobody is looking at, and on a machine whose UART has no
connector the `read` never returns. Always keep `console=tty0` **last**:

```
for kopt in x86_64 $kopts @kopts@ console=ttyS0,115200 console=tty0; do
```

Serial then still receives kernel `printk` (useful for debugging), but the
hook's own messages and dinit output go to the VGA console only.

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

## Advanced Privacy widget backends, unprivileged

```bash
python3 privacy/tests/qemu-widget-test.py
```

Same boot method as the privacy-net test, but the config is edited to
`TRACKER_BLOCK=on GEO=on GEO_CITY=zurich` before dinit starts, so
`privacy-net` has to start `goonr-dnsblock` and write the fake-location files
on the real boot path. Every check is an assertion and the run ends with
`>>> WIDGET TEST PASSED <<<` or `FAILED`:

- W1 `dnsblock: running` and the `inet goonr_dnsblock` table after boot;
- W2 `example.com` resolves, `doubleclick.net` and its subdomains do not;
- W3 `/var/lib/goonr/dnsblock/state.json` counts the blocks per program;
- W4 `/etc/goonr/librewolf-geo.cfg` and `/etc/geolocation` carry Zurich,
  DoH is locked off, and the session autostart linked `~/.librewolf/librewolf.overrides.cfg`;
- W5 geoclue is installed with only the static source enabled;
- W6 the widget's `RealBackend` (run as `goonros`, via `sudo -n`) reads
  tracker on / dnsblock running / Zurich / a non-zero counter;
- W7 `TOR_MODE=system` with the blocker: `"IsTor":true`, trackers still
  blocked, both nft tables present;
- W8 `GEO=off` deletes `/etc/geolocation` and disables geolocation;
- W9 `TRACKER_BLOCK=off` stops the blocker, removes the redirect and the DoH
  lock, and tracker names resolve again;
- W10 file modes.

Log: `/tmp/opencode/widget-test.log`.
