# Project knowledge

## What this is

A **GoonR OS** (Arch-family) **xfce + dinit** live ISO (built with `artools`/`buildiso`) turned
into a USB privacy system:

- full-system persistence on a LUKS2-encrypted partition (`GOONROS_PERSIST`),
  mounted as the overlay upperdir; no passphrase → volatile RAM session;
- Tor (`tor-dinit`) and I2P (`i2pd`) with an optional nftables "system mode"
  that transparently forces TCP/DNS through Tor;
- a patched live-root initramfs hook that unlocks the encrypted overlay at boot.

Upstream repository: `/home/leongedeon/artools-workspace` (this repo).

## Layout

| Path | Contents |
|---|---|
| `privacy/` | Everything bespoke: initramfs hook (`initcpio/artix`, `initcpio/install-artix`), `artools-lib.patch`, `buildiso.patch`, build/flash scripts, `vconsole.conf`, tests |
| `privacy/build-privacy.sh` | Canonical ISO builder (incremental; verifies the result) |
| `privacy/flash-usb.sh` | Writes ISO to USB, appends p3, LUKS2 + ext4 |
| `privacy/tests/` | Flash and QEMU harness (see `privacy/tests/README.md`) |
| `iso-profiles/xfce/` | Live profile: `profile.yaml` (packages, dinit services) + `root-overlay/` (the actual privacy config/scripts) and `live-overlay/` |
| `iso-profiles/common/`, `base/` | Shared artools profiles |
| `iso/xfce/*.iso` | Build output, gitignored |
| `rebuild-xfce-no-calamares.sh` | Thin root-checked wrapper around `privacy/build-privacy.sh` |

Key runtime files installed from `iso-profiles/xfce/root-overlay/`:
`/usr/local/bin/privacy-mode` (apply/set/get/status/flush),
`/usr/local/bin/privacy-settings` (zenity UI), `/etc/privacy/privacy.conf`,
`/etc/dinit.d/privacy-net`, `/etc/dinit.d/connmand`,
`/etc/connman/main.conf`, `/etc/tor/torrc`, `/etc/sudoers.d/20-privacy`.

The two browser launchers also come from the same overlay:

- `/usr/local/bin/librewolf-i2p` (menu/desktop name "LibreWolf (I2P)")
  starts LibreWolf with an isolated profile at
  `${XDG_DATA_HOME:-~/.local/share}/librewolf-i2p/profile`, seeded from
  `/usr/share/goonr/librewolf-i2p/user.js` only when the profile has no
  `user.js`, so persistence is never overwritten. Since LibreWolf ignores
  per-profile policies, the launcher builds a private app tree in
  `~/.local/share/librewolf-i2p/app`: a copy of the executable plus symlinks
  to `/usr/lib/librewolf`, with its own `distribution/policies.json`
  (I2P Search default/only search engine, clearnet engine removal, homepage and
  WebsiteFilter). All traffic goes to i2pd's HTTP proxy `127.0.0.1:4444`;
  loopback bypass except `127.0.0.1:7070`, direct fallback, HTTP/3, WebRTC
  and DNS prefetch are disabled, and the launcher refuses to start unless I2P
  is enabled and i2pd's `:4444` listener is up. The default/only engine is
  I2P Search at `6tsr6ywacpcbec7ladmoenskxljz5lkkw6y2bsfplaiyb2whawmq.b32.i2p`
  (`/search?q=`). Legwork and i2pfind are currently dead; i2pfind's jump and
  b32 checks return "host is down". `/usr/local/bin/i2p-browser` is a
  compatibility wrapper. Menu entry:
  `/usr/share/applications/librewolf-i2p.desktop`.
- `/usr/local/bin/torbrowser-privacy` starts the bundle that
  `torbrowser-launcher` 0.3.9 installs **per user** at
  `~/.local/share/torbrowser/tbb/x86_64/tor-browser/start-tor-browser.desktop`
  (not `/opt/tor-browser`), and falls back to `torbrowser-launcher` when the
  bundle is absent. In `TOR_MODE=system` it reuses system tor
  (`TOR_SKIP_LAUNCH=1`, SOCKS `127.0.0.1:9050`) instead of Tor-over-Tor.
- `I2P_DIRECT_IN_SYSTEM_MODE=no` is the default and must stay that way: system
  mode stops i2pd, so the I2P browser refuses to start instead of browsing
  clearnet through the Tor path.

## Privacy widget

`/usr/local/bin/goonr-privacy-widget` is the GTK3 desktop card (autostarted)
that mirrors the /e/ Advanced Privacy toggles. It is UI only: every toggle is
confirmed by reading `privacy-mode status` / `get`.

- Config: `${XDG_CONFIG_HOME:-~/.config}/goonr/privacy-widget.json` with
  `x`, `y`, `width`, `height`, `palette`, `mode` (`auto|light|dark`),
  `style` (`solid|glass|compact`), `opacity` (60-100) and `locked`.
- Palettes live in `/usr/share/goonr/widget/palette.json`; order is blue,
  onion, ember, terminal, frost, rose, white, grey, oled. `white` is
  light-only, `grey` and `oled` are dark-only, so the mode control is
  disabled for them. `widget.css` contains layout only; colours are injected
  as `@define-color` from the palette and the Customize swatch classes are
  generated in Python from the same file.
- The header's Customize button and the right-click menu expose the same
  state: move/resize handles, S (340x420) / M (404x500) / L (480x600)
  presets, palette, mode, style, opacity, lock, reset and hide. Opacity is
  applied with `set_opacity()` only when the screen is composited; the slider
  is hidden otherwise.
- Development / screenshots (never touches the host config):
  `GOONR_WIDGET_MOCK=1`, `GOONR_WIDGET_ASSETS=<dir>`,
  `GOONR_WIDGET_CONFIG=/tmp/...`, `GOONR_WIDGET_PALETTE=<key>`,
  `GOONR_WIDGET_THEME=light|dark`, `GOONR_WIDGET_FOCUS=1`,
  `GOONR_WIDGET_SCREENSHOT=/tmp/x.png`, `GOONR_WIDGET_OPEN_CITY=1`,
  `GOONR_WIDGET_OPEN_CUSTOMIZE=1`. On a Wayland host, add
  `GDK_BACKEND=x11` if X11 screenshots/popovers are needed.

## Installer (`installer/`)

GTK 3 USB installer in C for Linux (AppImage) and Windows (.exe); see
`installer/README.md`. It writes the ISO verbatim except MBR slots 3/4 (the
first 4 MiB go last), plus a blank p3 (type 0x83, persistence) and a 1 MiB
p4 (type 0xda) with a `GOONR-LIVECFG 1` text block: user, `$6$` password hash,
autologin, `persist=setup|none` and a random id. It then reads everything
back and compares it.

- ISO side: `goonr-liveuser` (dinit boot service, `before = artix-live`)
  renames `goonros`, sets the user + root password via `chpasswd -e`, and
  rewrites `/etc/artools/live.conf` (artix-live sources it, so only validated
  values go in) and LightDM autologin. It applies once per id, tracked in
  `/var/lib/goonr/liveuser.applied`. `goonr-liveuser --check FILE` only
  validates a block.
- First boot with `persist=setup`: `/run/goonr/persist-setup` names the blank
  partition, and the autostarted zenity `goonr-persist-setup` runs
  `goonr-persist-format` (no args, sudoers `21-goonr-persist`). The passphrase
  is typed under `setxkbmap sk`, the same layout as the initramfs prompt
  (sk-qwertz), and limited to letters/digits/spaces. LUKS cannot be created
  from Windows, which is why this step lives in the ISO.
- Linux privilege split: the GUI is unprivileged; the static
  `goonr-flash-helper` runs via pkexec (fallback `sudo -A` with
  `goonr-installer --askpass`). It is copied out of the AppImage first
  because root cannot read a FUSE mount.
- Tests: `cd installer && make test` (image files, no root),
  `REAL_ISO=... GUI=1 make test`, `python3 tests/qemu-liveuser-test.py`.
- Windows build: llvm-mingw + MSYS2 UCRT64 GTK, cached in
  `~/.cache/goonr-installer`. Under Wine, DirectWrite drops glyphs, so the
  exe forces `PANGOCAIRO_BACKEND=fc` (bundled `etc/fonts`).

## Desktop look (dark)

- GTK theme is `Adwaita-dark`, which ships with `gtk3` (already an xfce4
  dependency), so no theme package is added. Set in the skel
  `~/.config/xfce4/xfconf/xfce-perchannel-xml/xsettings.xml`, plus
  `~/.config/gtk-3.0/settings.ini` and `~/.config/gtk-4.0/settings.ini`
  (`gtk-application-prefer-dark-theme`, which is what GTK4/libadwaita apps
  such as OnlySearch read; they ignore XSETTINGS).
- xfwm4 decorations are bitmaps and are *not* themed by the GTK theme. The
  bundled themes are either light (`Default`) or use symbolic `.xpm` colours
  that xfwm4 resolves to its built-in Xfce blue (`Default-4.6`), so the skel
  `.../xfwm4.xml` selects `GoonR-Dark`: flat literal-colour artwork in
  `usr/share/themes/GoonR-Dark/xfwm4/`, generated by
  `python3 tools/make-xfwm-theme.py` (PNG only, no `.xpm`).
- Both panels carry `dark-mode=true`; the top status bar starts with the
  droplet launcher (panel plugin 24 -> `launcher-24/goonr-droplet.desktop`,
  `Exec=xfce4-popup-whiskermenu`). Its icon is the plain white droplet
  `iso-profiles/xfce/logo1.png` (trimmed, centred on a square canvas, Lanczos)
  in `/usr/share/icons/hicolor/{16,24,32,48,64,128,256}/apps/goonr-droplet.png`
  (not the GRUB `logo.png`, which is the USB-stick droplet).
- The LightDM greeter also uses `Adwaita-dark`
  (`etc/lightdm/lightdm-gtk-greeter.conf`).

## Commands

Build (must run as **root** on an Arch-family host with artools installed):

```bash
SUDO_ASKPASS=/tmp/opencode/askpass.sh sudo -A privacy/build-privacy.sh
FORCE_FULL=1 SUDO_ASKPASS=/tmp/opencode/askpass.sh sudo -A privacy/build-privacy.sh
```

`bootfs` (initramfs) is always rebuilt. `rootfs`/`livefs` are reused unless the
SHA-256 of `iso-profiles/xfce` + `iso-profiles/common` changed (state in
`/var/lib/artools/buildiso/xfce/artix/privacy-profile.sha256`); `FORCE_FULL=1`
forces a full rebuild.

Flash a stick (wipes the whole device; prompts for the device path):

```bash
sudo privacy/flash-usb.sh /dev/sdX
# LUKS_KEYFILE=/path/to/key for unattended runs (bytes = passphrase, no newline)
# WIPE_HEAD_MIB=256 overrides the pre-format zeroing of p3
```

Tests (details and prerequisites in `privacy/tests/README.md`):

```bash
sudo privacy/tests/test-flash.sh                     # loop-backed flash test
sudo privacy/tests/qemu-test.py write verify wrong skip   # PASS=testpass123
python3 privacy/tests/qemu-plain-test.py build write verify reject  # unprivileged
python3 privacy/tests/qemu-privacy-test.py           # unprivileged Tor/I2P test
python3 privacy/tests/qemu-browser-test.py           # unprivileged browser launch test
```

There is no package manager, linter or unit-test suite; the scripts are bash and
the tests are Python/bash harnesses driven by QEMU.

## Persistence design (the parts that bite)

- Labels: LUKS2 `GOONROS_PERSIST`, ext4 `GOONROS_FS`, mapper
  `goonros_persist`; overlay lives at `/run/artix/cowspace`, upperdir
  `persistent_artix/overlayfs/upper`.
- `cow_directory` is pinned to `persistent_artix` (not `persistent_${label}`)
  so monthly ISO rebuilds keep data. Tradeoff: old upper layers shadow newer
  lower files; the hook warns when the ISO label changes.
- Wrong/empty passphrase (3 tries) or any persistent-storage mount failure →
  tmpfs overlay, plain live boot. The hook accepts an **unencrypted** partition
  only if it is ext4, and prints a warning.
- Boot args: `persist=0`, `persist_label=`, `persist_device=`,
  `persist_mapper=`, `persist_tries=`, `cow_label=`, `cow_directory=`.
- Passphrase is never stored; losing it loses the persisted data.
- Keymap is `sk-qwertz` (`privacy/vconsole.conf`), applied to the LUKS prompt
  and the console. Prefer ASCII passphrases.

## Tor/I2P system mode

- `TOR_MODE=browsers|system|off`, `I2P=on|off`,
  `I2P_DIRECT_IN_SYSTEM_MODE=yes|no` in `/etc/privacy/privacy.conf`;
  `privacy-mode apply` happens at boot via `privacy-net` (`before = connmand`).
- System mode: nftables `inet privacy` DNATs all IPv4 TCP to Tor TransPort and
  DNS (v4+v6) to Tor DNSPort, output policy drop. Use `dnat ... to 127.0.0.1`
  — `redirect to :port` targets the egress interface address, but Tor listens
  on loopback only.
- `connmand` runs `--nodnsproxy` on purpose: its DNS proxy could not receive
  the loopback-delivered DNAT reply, causing cached SERVFAILs.
- Failure is **fail-open for connectivity** by design: if `nft` cannot load,
  `privacy-mode` tries a panic ruleset, logs `FATAL: cannot install firewall
  rules`, exits 1, and `connmand` still starts. `privacy-mode status` shows
  `firewall: none`.
- System mode does not tunnel UDP, blocks the LAN and IPv6, and is not a Tails
  replacement.

## Known issues / gotchas

- **Shutdown is not a clean unmount.** After a normal desktop poweroff, p3
  ext4 shows `needs_recovery`/`orphan_present`; the boot-time mount replays the
  journal and `e2fsck -fn` is clean afterwards. Never mount p3 with `noload`.
  `/usr/lib/dinit/shutdown-hook` is the only teardown path; `privacy/artix_shutdown`
  is not installed in the initramfs and does not run.
- Scripts hardcode `WORKSPACE=/home/leongedeon/artools-workspace`. Moving the
  checkout requires editing `build-privacy.sh` and `flash-usb.sh`.
- `/tmp/opencode` is a tmpfs scratch dir (patched artools lib, extracted
  initramfs, test images) and disappears on reboot; the scripts recreate it.
- `privacy/artools-lib.patch` is applied to a **temporary copy** of
  `/usr/share/artools/lib` passed via `LIBDIR`; the system library is never
  modified. It is dry-run first, so upstream artools drift fails the build with
  a clear error instead of a half-patched build.
- The build verifies the initramfs contents (`hooks/artix`, `cryptsetup`,
  `dm-crypt`, `13-dm-disk.rules`, `keymap.bin`), byte-compares `hooks/artix`,
  and fails on dangling `/etc/dinit.d` symlinks in livefs/rootfs. Do not drop
  those checks.
- `flash-usb.sh` appends MBR p3 *after* the ISO. It zeroes 256 MiB of p3 before
  `luksFormat` so a stale LUKS header from a previous, larger ISO cannot survive
  in plaintext inside the new container.
- dinit-only image: no openrc/runit/s6 packages, no Calamares, no gremlins or
  chaotic-aur repositories. Keep it that way in `profile.yaml`.
- The live user is `goonros`/`goonros` with passwordless sudo (stock live
  behaviour). On a first persistent boot, `passwd` + disabling LightDM
  autologin are the suggested hardening steps; `privacy-mode` alone is allowed
  passwordless via `/etc/sudoers.d/20-privacy` (mode 0440, validate with
  `visudo -c`).
- Live session package changes require a rootfs/livefs rebuild (profile hash),
  not just the initramfs rebuild.

## Repo conventions

- Shell: bash with `set -euo pipefail` for scripts; `privacy-mode` is POSIX
  `sh` (it runs early and in minimal environments).
- Comments in the scripts explain *why* a workaround exists (keymap, dnat,
  zeroing, no `launch_interactive_shell`); preserve them.
- Git tracks `privacy/`, `iso-profiles/`, `rebuild-xfce-no-calamares.sh`.
  `iso/`, `iso-profiles.git/`, `iso-profiles.bak/`, `__pycache__/` are ignored.
- `privacy/README.md` is the long-form design/verification log (with ISO
  hashes); update it when behaviour or verification results change.
