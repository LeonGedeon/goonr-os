#!/bin/bash
# Starts the AppImage in containers of several distros (no network, no root,
# no FUSE, virtual display) and flashes a synthetic ISO into an image file.
#
#   ARCH=aarch64 tests/test-appimage.sh      default: x86_64
#   APPIMAGE_FILE=old.AppImage ...           test another file
#   ONLY=alpine ...                          one distro
set -euo pipefail
cd "$(dirname "$0")/.."
. tests/lib.sh
ARCH=${ARCH:-x86_64}
case $ARCH in x86_64) PLATFORM=linux/amd64 ;; aarch64) PLATFORM=linux/arm64 ;; *) echo "bad ARCH" >&2; exit 1 ;; esac
FILE=$(readlink -f "${APPIMAGE_FILE:-dist/GoonR-OS-Installer-$ARCH.AppImage}")
T=$(mktemp -d "${TMPDIR:-/tmp}/goonr-appimage-test.XXXXXX")
trap 'rm -rf "$T"' EXIT

if [[ $ARCH != "$(uname -m)" ]]; then
    # QEMU user emulation refuses ELF files with the AppImage marker in bytes
    # 8-10; real hardware does not care.  Test a copy without it.
    [[ $(dd if="$FILE" bs=1 skip=8 count=3 status=none | od -An -tx1 | tr -d ' ') == 414902 ]] &&
        ok "AppImage marker present" || bad "no AppImage marker in $FILE"
    cp "$FILE" "$T/emulated.AppImage"; FILE=$T/emulated.AppImage
    printf '\0\0\0' | dd of="$FILE" bs=1 seek=8 conv=notrunc status=none
fi

APT='RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends xvfb fonts-dejavu-core libgtk-3-0 >/dev/null || dpkg --configure -a || dpkg --configure -a'
image() { # image NAME: build the test image (cached by docker), prints its tag
    local tag=goonr-installer-test:$1-$ARCH
    case $1 in
        alpine)      printf 'FROM alpine:latest\nRUN apk add -q xvfb font-dejavu xdotool\n' ;;
        void-musl)   printf 'FROM ghcr.io/void-linux/void-musl-full:latest\nRUN xbps-install -Suy xbps && xbps-install -uy && xbps-install -y xorg-server-xvfb dejavu-fonts-ttf\n' ;;
        debian11)    # end of life: packages live in the archive now
                     printf 'FROM debian:11\nRUN sed -i s/deb.debian.org/archive.debian.org/ /etc/apt/sources.list\n%s\n' "$APT" ;;
        ubuntu22.04) printf 'FROM ubuntu:22.04\n%s\n' "$APT" ;;
        ubuntu24.04) printf 'FROM ubuntu:24.04\n%s\n' "${APT/libgtk-3-0/libgtk-3-0t64}" ;;
    esac | docker build -q --platform "$PLATFORM" -t "$tag" - >/dev/null || return 1
    echo "$tag"
}

# Runs inside the container.  Also records which loader ran the program.
cat > "$T/run.sh" <<'EOF'
#!/bin/sh
Xvfb :99 -screen 0 1280x900x24 -nolisten tcp >/dev/null 2>&1 &
export DISPLAY=:99 HOME=/tmp/home
mkdir -p "$HOME"
i=0; while [ ! -S /tmp/.X11-unix/X99 ] && [ $i -lt 100 ]; do sleep 0.2; i=$((i + 1)); done
( while sleep 0.2; do
    for p in /proc/[0-9]*; do
        # Under emulation exe is the emulator, so look at the arguments too.
        case "$(tr '\0' ' ' < "$p/cmdline" 2>/dev/null)" in
            *--probe*) ;;
            *compat/ld.so\ --library-path*) echo "PATH fallback" ;;
            *usr/bin/goonr-installer*) echo "PATH host" ;;
        esac
    done
  done > /tmp/path ) &
if [ -n "${FAKE_SUDO:-}" ]; then
    # Like sudo -A, without root: ask for the password, then run the helper.
    mkdir -p /tmp/bin
    cat > /tmp/bin/sudo <<'S'
#!/bin/sh
# There is no window manager: find the new window and focus it ourselves.
windows() { xdotool search --onlyvisible --name GoonR 2>/dev/null | sort; }
windows > /tmp/before
(
    while w=$(windows | grep -vxFf /tmp/before | tail -n 1); [ -z "$w" ]; do sleep 0.5; done
    sleep 1
    xdotool windowfocus "$w"; sleep 0.5
    xdotool key --delay 100 p w Return
) >/dev/null 2>&1 &
pw=$("$SUDO_ASKPASS" "Password:") || exit 1
echo "askpass=$pw" > /tmp/askpass
for helper; do :; done
exec "$helper"
S
    chmod +x /tmp/bin/sudo
    export PATH=/tmp/bin:$PATH
fi
/installer.AppImage --appimage-extract-and-run 2>&1
echo "EXIT $?"
sort -u /tmp/path
cat /tmp/askpass 2>/dev/null
EOF

mkiso "$T/a.iso" 80 GOONROS_202612
mkdir "$T/Obrázky"; cp "$T/a.iso" "$T/Obrázky/ľan š.iso"

try() { # try DISTRO PATH TITLE ISO [docker options]
    local distro=$1 want=$2 title=$3 iso=$4 tag out; shift 4
    [[ -z ${ONLY:-} || $ONLY == "$distro" ]] || return 0
    echo "== $distro: $title"
    tag=$(image "$distro") || { bad "cannot build the $distro test image"; return 0; }
    rm -f "$T/img" "$T/img.cfg"; truncate -s 2G "$T/img"
    out=$(docker run --rm --init --network none --platform "$PLATFORM" --user "$(id -u):$(id -g)" \
        -v "$FILE:/installer.AppImage:ro" -v "$T:$T" -e LANG=sk_SK.UTF-8 \
        -e GOONR_INSTALLER_TEST_TARGET="$T/img" -e GOONR_INSTALLER_AUTORUN=1 -e GOONR_TEST_ISO="$iso" \
        -e GOONR_TEST_USER=tester -e GOONR_TEST_PASSWORD='secret pass' -e GOONR_TEST_AUTOLOGIN=0 \
        -e GOONR_TEST_PERSIST=1 "$@" "$tag" timeout "${LIMIT:-600}" sh "$T/run.sh" 2>&1) || true
    if ! grep -q '^AUTORUN OK' <<<"$out"; then bad "did not flash: $(tail -n 15 <<<"$out")"; return 0; fi
    ok "flashed the image"
    grep -qx "PATH $want" <<<"$out" && ok "used the $want libraries" || bad "wanted $want: $(grep '^PATH' <<<"$out")"
    check_gui_image "$iso" "$T/img"
    LAST=$out
}

try alpine fallback "plain" "$T/a.iso"
try alpine fallback "non-ASCII ISO path" "$T/Obrázky/ľan š.iso"
try alpine fallback "host LD_PRELOAD and LD_LIBRARY_PATH" "$T/a.iso" -e LD_PRELOAD=/nonexistent.so -e LD_LIBRARY_PATH=/lib
LAST=
mkdir "$T/gio"; echo "not a library" > "$T/gio/libhost.so"; chmod 755 "$T/gio/libhost.so"
try alpine fallback "host GIO_EXTRA_MODULES" "$T/a.iso" -e GIO_EXTRA_MODULES="$T/gio"
[[ -z $LAST ]] || { grep -q 'libhost.so' <<<"$LAST" && bad "host GIO module was tried: $(grep libhost.so <<<"$LAST")" || ok "host GIO modules ignored"; }
LAST=
try alpine fallback "sudo password dialog" "$T/a.iso" -e GOONR_TEST_ELEVATE=1 -e FAKE_SUDO=1
[[ -z $LAST ]] || { grep -qx 'askpass=pw' <<<"$LAST" && ok "password reached sudo" || bad "askpass: $LAST"; }
if [[ $ARCH == x86_64 ]]; then
    try void-musl fallback "plain" "$T/a.iso"
    try debian11 fallback "glibc older than 2.35" "$T/a.iso"
    try ubuntu24.04 host "plain" "$T/a.iso"
    try ubuntu24.04 fallback "fallback forced" "$T/a.iso" -e GOONR_INSTALLER_COMPAT=1
fi
try ubuntu22.04 host "plain" "$T/a.iso"

echo
echo "passed: $PASS  failed: $FAIL"
[ "$FAIL" = 0 ] && [ "$PASS" -gt 0 ]
