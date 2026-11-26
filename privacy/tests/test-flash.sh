#!/bin/bash
# Test the USB flashing script against a loop-backed image stored in tmpfs.
set -euo pipefail

TMPFS=/tmp/opencode/usbtest
IMG=$TMPFS/testusb.img
KEY=/tmp/opencode/luks-test.key
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
WORKSPACE=$(cd "$HERE/../.." && pwd)
ISO=${ISO:-$(ls -1t "${WORKSPACE}"/iso/xfce/goonros-xfce-dinit-*-x86_64.iso 2>/dev/null | head -n1 || true)}
FLASH=${WORKSPACE}/privacy/flash-usb.sh

[[ -n ${ISO:-} && -f $ISO ]] || { echo "ERROR: no ISO found (set ISO=...)" >&2; exit 1; }

mkdir -p /tmp/opencode

cleanup() {
    cryptsetup close testopen 2>/dev/null || true
    umount /tmp/opencode/testmnt 2>/dev/null || true
    [[ -n ${LOOP:-} ]] && losetup -d "$LOOP" 2>/dev/null || true
}
trap cleanup EXIT

mkdir -p "$TMPFS"
mountpoint -q "$TMPFS" || mount -t tmpfs -o size=2700M,mode=0755 tmpfs "$TMPFS"

rm -f "$IMG"
truncate -s 2500M "$IMG"
# No trailing newline: cryptsetup uses the key-file bytes verbatim.
printf 'testpass123' > "$KEY"
chmod 600 "$KEY"

LOOP=$(losetup -fP --show "$IMG")
echo "==> loop device: $LOOP"
# re-trap now that LOOP exists
trap cleanup EXIT

echo "==> running flash-usb.sh"
printf '%s\n' "$LOOP" | ISO="$ISO" LUKS_KEYFILE="$KEY" bash "$FLASH" "$LOOP"

echo "==> verifying partition table"
sfdisk -d "$LOOP"

PART="${LOOP}p3"
echo "==> verifying LUKS label"
blkid "$PART"

echo "==> verifying unlock + filesystem"
cryptsetup open --key-file "$KEY" "$PART" testopen
blkid /dev/mapper/testopen
mkdir -p /tmp/opencode/testmnt
mount /dev/mapper/testopen /tmp/opencode/testmnt
df -h /tmp/opencode/testmnt
touch /tmp/opencode/testmnt/persist-marker
sync
umount /tmp/opencode/testmnt
cryptsetup close testopen

echo "==> verifying persistence marker survives a re-open"
cryptsetup open --key-file "$KEY" "$PART" testopen
mount /dev/mapper/testopen /tmp/opencode/testmnt
ls -la /tmp/opencode/testmnt
umount /tmp/opencode/testmnt
cryptsetup close testopen

losetup -d "$LOOP"
LOOP=""
trap - EXIT
echo "==> test image kept at $IMG for QEMU"
