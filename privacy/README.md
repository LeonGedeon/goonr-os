# GoonR OS privacy USB — encrypted persistent storage

This directory contains the changes that turn the GoonR OS xfce (dinit) live ISO
into a USB privacy system with **full-system persistence on an encrypted LUKS2
partition**.

## How it works

- The writable overlay of the live root is placed on an ext4 filesystem inside a
  LUKS2 container labelled `GOONROS_PERSIST`.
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
  so a new monthly ISO label (`GOONROS_YYYYMM`) does not make existing data look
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
| `initcpio/artix` | Patched live-root initramfs hook (unlock + safe overlay persistence) |
| `initcpio/install-artix` | Patched mkinitcpio install hook (cryptsetup, dm-crypt, crypto modules) |
| `artix_shutdown` | Reference shutdown implementation (no longer installed in initramfs; dinit's shutdown-hook handles teardown) |
| `vconsole.conf` | Initramfs/runtime keymap (`sk-qwertz`) |
| `artools-lib.patch` | artools library changes (hook install, userspawn, goonros GRUB theme + EFI label); applied to a temporary copy at build time |
| `buildiso.patch` | ISO name (`goonros-*`) and volume label (`GOONROS_YYYYMM`); applied to a temporary copy of `/usr/bin/buildiso` |
| `build-privacy.sh` | Incremental ISO rebuild (bootfs; rootfs/livefs on profile change) + verification |
| `flash-usb.sh` | Writes the ISO, appends partition 3, creates LUKS2 + ext4 |
| `tests/` | Flash and QEMU test harness |

`/usr/share/artools/lib` and `/usr/bin/buildiso` are **not** modified. The build
script passes the patched library copy through `LIBDIR` (which `buildiso`
honours) and runs the patched `buildiso` copy from `/tmp/opencode`.

## Naming (GoonR OS rebrand)

| What | Value | Where |
|---|---|---|
| Display text | `GoonR OS` | os-release, issue, motd, GRUB titles, docs |
| Lowercase identifier | `goonros` | live user, hostname prefix, ISO filename, mapper |
| ISO volume label | `GOONROS_YYYYMM` | `buildiso.patch` (`iso_label`) |
| EFI FAT label | `GOONROS_EFI` | `artools-lib.patch` (`grub.sh`) |
| LUKS2 label | `GOONROS_PERSIST` | `initcpio/artix` + `flash-usb.sh` + tests |
| inner ext4 label | `GOONROS_FS` | `flash-usb.sh` + tests (ext4 caps labels at 16 bytes) |
| GRUB theme dir | `/usr/share/grub/themes/goonros` | `root-overlay`, `variable.cfg`, `grub.sh` |

Deliberately **not** renamed (functional): `artix-*` package names, the
`hooks/artix` / `install-artix` initramfs hook name, `ARTIX_GNUPG_FD`,
`/run/artix`, `persistent_artix`, `artixdevice`/`artix_mount_handler`,
`dm_snap_prefix=artix`, the `[system]`/`[world]`/`[galaxy]`/`[universe]`/
`[omniverse]` repos and every `artixlinux.org` URL.

> **Existing sticks must be re-flashed** after this rename: a stick created
> before it carries `ARTIX_PERSIST`/`ARTIX_PERSIST_FS`, which the hook no
> longer looks for. Override with `persist_label=ARTIX_PERSIST` at boot if the
> old data must be read, and re-run `privacy/flash-usb.sh` to migrate.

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

Output: `iso/xfce/goonros-xfce-dinit-<YYYYMMDD>-x86_64.iso`, volume label
`GOONROS_<YYYYMM>`. The build verifies the result itself: the volume id must
equal the GRUB `label=` argument, `boot/grub/themes/goonros/theme.txt` must be
inside the ISO, `hooks/artix` in the initramfs must be byte-identical to
`privacy/initcpio/artix`, and no `/etc/dinit.d` symlink may dangle.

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
8. LUKS2-formats partition 3 (label `GOONROS_PERSIST`, argon2id, 256 MiB memory)
   and asks for the passphrase;
9. creates ext4 (label `GOONROS_FS`) inside it.

At boot, entering the passphrase gives full persistence; pressing Enter or
failing three times gives a normal volatile live session.

`LUKS_KEYFILE=/path/to/file` can replace the interactive prompt (used by the
tests). The file bytes are the passphrase verbatim — no trailing newline.

## Persistence directory (deliberate choice)

`cow_directory` is pinned to `persistent_artix`, **not**
`persistent_${label}`. This keeps data across ISO rebuilds whose label changes
from `GOONROS_202611` to `GOONROS_202612`, etc.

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

- The live session still autologins as `goonros` / `goonros`, and `wheel` has
  passwordless sudo (stock live behaviour). LUKS is the protection for data at
  rest; once the stick is unlocked, the running session is effectively trusted.
  For a second factor, change the user password on the first persistent boot
  (`passwd`) and disable LightDM autologin
  (`/etc/lightdm/lightdm.conf`, remove `autologin-user=goonros`); both changes
  persist in the encrypted overlay.
- The live user can run `privacy-mode` without a password through
  `/etc/sudoers.d/20-privacy` (`%wheel` NOPASSWD for that one binary only), so
  the GUI keeps working after the live user sets a password. The file is
  `0440 root:root`, as sudoers requires.

## Privacy net (Tor / I2P)

Tor (`tor-dinit`), i2pd (`i2pd-dinit`), nftables and zenity are installed. The
network manager is still connman; tor/i2pd are started by dinit.

| Path | Purpose |
|---|---|
| `/etc/privacy/privacy.conf` | `TOR_MODE=browsers\|system\|off`, `I2P=on\|off`, `I2P_DIRECT_IN_SYSTEM_MODE=yes\|no` |
| `/usr/local/bin/privacy-mode` | apply / set / get / status / flush |
| `/usr/local/bin/privacy-settings` | zenity front end for the same settings |
| `/etc/dinit.d/privacy-net` | applies the config at boot, `before = connmand`, `before = network.target`, `logfile = /var/log/dinit/privacy-net.log` |
| `/etc/dinit.d/connmand` | overrides `connman-dinit`: runs `/usr/bin/connmand -n --nodnsproxy` (see DNS below) |
| `/etc/connman/main.conf` | `EnableOnlineCheck=false`, `ResolvConf=/etc/resolv.conf` |
| `/etc/tor/torrc` | tor runs as `User tor` with `DataDirectory /var/lib/tor`, `SocksPort 127.0.0.1:9050`, `TransPort 127.0.0.1:9040`, `DNSPort 127.0.0.1:5353` and `DNSPort [::1]:5353` |

Modes:

- `browsers` (default): no firewall rules; tor and i2pd are available for the
  bundled browsers (`9050` for Tor, i2pd's HTTP proxy).
- `system`: an `inet privacy` nftables table redirects all IPv4 TCP to tor's
  TransPort and all (IPv4 and IPv6) DNS to tor's DNSPort, and the output hook
  has `policy drop`. Only loopback, `skuid tor` (43), DHCP (68→67) and, when
  `I2P_DIRECT_IN_SYSTEM_MODE=yes`, `skuid i2pd` are allowed. Everything else —
  IPv6, ICMP, UDP, the LAN — is dropped, so a broken tor cannot leak: traffic
  fails instead of going out directly.
- `off`: services stopped, firewall removed.

connmand runs with `--nodnsproxy`, so `/etc/resolv.conf` contains the
DHCP-provided nameserver(s) and every application sends DNS queries itself. In
system mode those queries are DNAT'd to tor's loopback DNSPort before they can
leave the machine, so they are still forced through tor. IPv6 nameservers are
covered by the `[::1]:5353` DNSPort.

Details that are easy to get wrong:

- nftables' `redirect to :port` rewrites the destination to an address of the
  **egress interface**, not to loopback, while tor listens on `127.0.0.1` /
  `[::1]` only. The rules therefore use `dnat ip to 127.0.0.1:9040` /
  `:5353` (and `dnat ip6 to [::1]:5353`), which keeps tor off the network and
  still gives it the original destination via conntrack
  (`SO_ORIGINAL_DST`).
- connmand's own DNS proxy had to be disabled: it forwards application
  queries from its own upstream socket, and the DNAT'd reply arrives over
  `lo`, which that socket does not accept. Every lookup then failed with
  SERVFAIL and was cached, even after tor had bootstrapped. With
  `--nodnsproxy` the application talks to the DHCP nameserver directly, the
  firewall DNATs it to tor, and the reply is delivered to the application's
  own (unbound) socket.
- If the ruleset cannot be loaded, `privacy-mode` installs a panic ruleset
  (drop all output except loopback) and exits non-zero. `privacy-net` uses
  ordering-only `before = connmand`, so a failed firewall does **not** keep
  connmand from starting: the machine stays reachable, the failure is logged,
  and `privacy-mode status` shows `firewall: none`.

System mode is not a Tails replacement: UDP is simply dropped (no
UDP-over-Tor), LAN access is gone, and non-Tor browsers are still
fingerprintable.

## Browsers

Both browser launchers live in the xfce root overlay.

### I2P browser (LibreWolf profile)

`/usr/local/bin/librewolf-i2p` (menu and desktop entry "LibreWolf (I2P)"),
`/usr/share/goonr/librewolf-i2p/{user.js,policies.json}`, and
`/usr/share/applications/librewolf-i2p.desktop`.

- Dedicated writable profile at
  `${XDG_DATA_HOME:-~/.local/share}/librewolf-i2p/profile`, completely separate
  from the normal `~/.librewolf` profile. `user.js` is seeded from the
  read-only template only on first launch (or after a deliberate reset); a
  later boot never overwrites the user's file, so encrypted persistence works.
- LibreWolf ignores per-profile `distribution/policies.json`, so the launcher
  builds a small private application tree in
  `${XDG_DATA_HOME:-~/.local/share}/librewolf-i2p/app`: the executable is
  copied (Gecko resolves its application directory from `/proc/self/exe`) and
  every other entry is a symlink to `/usr/lib/librewolf`. Its own
  `distribution/policies.json` makes I2P Search the default and only search
  engine, removes/hides the clearnet engines, sets the homepage and blocks
  clearnet with `WebsiteFilter` while allowing `.i2p` and loopback. Normal
  LibreWolf is untouched.
- I2P Search is the I2P mirror of `i2psearch.com`:
  `http://6tsr6ywacpcbec7ladmoenskxljz5lkkw6y2bsfplaiyb2whawmq.b32.i2p/`,
  searched through
  `http://6tsr6ywacpcbec7ladmoenskxljz5lkkw6y2bsfplaiyb2whawmq.b32.i2p/search?q={searchTerms}`
  (the live page's form is `GET /search` with input `q`). It returns real
  results through i2pd. Legwork (HTTP 503) and i2pfind (dead since 2011 per
  stats.i2p, and its b32 returns "Host is down") are not usable.
- HTTP, HTTPS and FTP use the proxy `127.0.0.1:4444` (i2pd's HTTP proxy).
  `network.proxy.no_proxies_on="localhost, 127.0.0.1, [::1]"` plus
  `network.proxy.allow_hijacking_localhost=false` bypasses the proxy only for
  loopback (the console); `network.proxy.failover_direct=false` fails requests
  instead of going direct when the proxy is down.
- HTTP/3 and Alt-Svc, preconnect, DNS prefetch, DoH, WebRTC and geolocation are
  off; permanent private browsing, no telemetry, no safe-browsing lookups.
- Refuses to start (zenity error) unless I2P is enabled in
  `/etc/privacy/privacy.conf` and `i2pd` is running with `127.0.0.1:4444`
  listening; it tries `privacy-mode apply` first.
- `/usr/local/bin/i2p-browser` remains as a thin compatibility wrapper.
- This is deliberately **not** a separate artools profile: `build-privacy.sh`
  hardcodes `PROFILE=xfce`, so a second profile directory would never be built.
  The earlier `iso-profiles/i2p-browser/` stub was removed for that reason; it
  claimed to configure the browsers but was never wired into the build.

### Tor Browser

`/usr/local/bin/torbrowser-privacy` starts the bundle that
`torbrowser-launcher` 0.3.9 actually installs:

```
${XDG_DATA_HOME:-~/.local/share}/torbrowser/tbb/<arch>/tor-browser/start-tor-browser.desktop
```

It does **not** use `/opt/tor-browser` (the old path never existed). If the
bundle is not installed, the wrapper execs `torbrowser-launcher`, which
downloads, verifies and starts it. In `TOR_MODE=system` it exports
`TOR_SKIP_LAUNCH=1` and `TOR_SOCKS_HOST/PORT=127.0.0.1/9050`, so Tor Browser
reuses system tor instead of starting a second tor.

`I2P_DIRECT_IN_SYSTEM_MODE` stays `no` in `/etc/privacy/privacy.conf`: in
system mode i2pd is stopped and its traffic is dropped, so the I2P browser
refuses to start instead of falling back to clearnet.

## Verified

Earlier build (2026-11-07) on a 2.5 GiB loop image (`/tmp/opencode/testusb.img`),
flashed by `flash-usb.sh`, then booted in QEMU (`-enable-kvm`, virtio disk,
serial console) with the ISO kernel/initramfs and the stock cmdline
`label=GOONROS_202611 overlay=livefs`:

| Scenario | Result |
|---|---|
| Correct passphrase | `cryptsetup` unlocks `GOONROS_PERSIST`; `/dev/mapper/goonros_persist` mounted rw at `/run/artix/cowspace`; overlay upper on the encrypted partition |
| Reboot, correct passphrase | `/root/qemu-persist-marker` still present (`persisted-across-reboot`) |
| Three wrong passphrases | `Too many failed attempts; booting without persistent storage.` → tmpfs cowspace (256M), marker invisible, system boots |
| Enter (empty passphrase) | `No passphrase entered; booting without persistent storage.` → tmpfs cowspace, marker invisible |

The flash test also verified: partition 3 appended at sector 3409920 (after the
ISO), LUKS2 label `GOONROS_PERSIST`, ext4 label `GOONROS_FS`, and a marker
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
  KMS): lightdm autologins `goonros` and the X session is live at ~10 s.
  `Ctrl+Alt+F2` shows a text VT (3 colours) and `Ctrl+Alt+F7` returns to the
  graphical session, which proves an X server owns VT7.

### Stick test (2026-11-08, ISO rebuilt 22:52 from commit e37e4a2)

Flashed with `flash-usb.sh`, booted in QEMU as a raw disk, unlocked, wrote
`/root/shutdown-marker`, normal XFCE poweroff, then checked from the host:

- Hook engaged: `persistent_artix/` with `iso_label` = `GOONROS_202611`;
  `Last mounted on: /run/artix/cowspace`.
- Marker `ok` present after poweroff and one rw mount (journal replay).
- Poweroff is **not** a clean unmount: `needs_recovery` and `orphan_present`
  were still set, and the unreplayed fs looked empty (12 files) until the
  journal was replayed. After replay `e2fsck -fn` is clean (205 files).
  Boot-time mount replays the journal, so no data is lost, but never mount p3
  with `noload`. ISO SHA-256 (22:52 build):
  `d555448b5abef995fcabc94e4cb9ca55e8949c56a23d860ca6794decab2c7b16`; the 21:46
  hash above belongs to the previous build.

### Privacy net system mode (2026-11-09 00:36)

ISO `goonros-xfce-dinit-20261109-x86_64.iso`, SHA-256
`45b3c7a52af0736d41d3f26036bb23fe5bcae426ba144efd88eb76dd6bd6e2d8`.
`python3 privacy/tests/qemu-privacy-test.py` boots it with `TOR_MODE=system`
from the first second and passes end to end:

- `connmand` runs as `/usr/bin/connmand -n --nodnsproxy`; `/etc/resolv.conf`
  is written by it (`nameserver 10.0.2.3` in QEMU) and nothing listens on
  `:53`.
- tor listens only on loopback, including both `127.0.0.1:5353` and
  `[::1]:5353`; no listener is bound to `0.0.0.0`.
- `getent hosts torproject.org` works and
  `https://check.torproject.org/api/ip` returns `"IsTor":true`;
  `curl http://ifconfig.me/ip` returns the exit IP as well, so transparent TCP
  is proxied.
- `browsers` mode removes the table and returns the host address; going back
  to `system` re-applies it. `I2P_DIRECT_IN_SYSTEM_MODE` adds/removes the
  i2pd skuid and starts/stops i2pd.
- With `/usr/bin/nft` non-executable, `privacy-net` logs
  `FATAL: cannot install firewall rules`, exits 1, `connmand` keeps running
  and `http://example.com` still returns 200 (fail-open, as designed).
- File modes: `privacy-mode`/`privacy-settings` 0755,
  config/torrc/`privacy-net`/`connmand`/`main.conf` 0644,
  `/etc/sudoers.d/20-privacy` 0440 and `visudo -c` clean.

The DNS fix matters: connmand's local proxy could not receive the
loopback-delivered DNAT reply, so every lookup failed with SERVFAIL and was
cached after boot, even though tor was bootstrapped. `--nodnsproxy` with
`ResolvConf=/etc/resolv.conf` plus the IPv4/IPv6 DNSPort DNAT resolves it.
The same run also covers the harness change that resends its command marker
when the emulated UART drops it, and `build-privacy.sh` now verifies the newest
ISO (`ls -1t`) instead of the alphabetically first one.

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
  (installed packages, `/etc`, `/home/goonros`, …) persists.
- The ISO's built-in `label=GOONROS_YYYYMM` and `overlay=livefs` arguments are
  unchanged.
