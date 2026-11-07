#!/bin/bash
# Rebuild the Artix xfce (dinit) live ISO.
#
# Current xfce profile changes:
#   - calamares-extensions removed (no installer)
#   - live-overlay/usr/bin/desktop-items overridden so the artix-docs PDFs
#     and the generated README.txt are NOT placed on the live desktop
#
# Reuses the existing rootfs/boot/grub caches and only forces a livefs
# rebuild, so this is a fast incremental rebuild.
#
# Run as root, e.g.:
#   sudo ./rebuild-xfce-no-calamares.sh

set -euo pipefail

BUILD_ROOT=/var/lib/artools/buildiso
PROFILE=xfce
INITSYS=dinit

echo "==> Forcing livefs rebuild"
rm -rf "$BUILD_ROOT/$PROFILE/artix/livefs"
rm -f  "$BUILD_ROOT/$PROFILE/artix/livefs.lock"

echo "==> Disk space before build"
df -h /

echo "==> Building $PROFILE ISO (init: $INITSYS)"
buildiso -p "$PROFILE" -i "$INITSYS" -c

echo "==> Result"
ls -lh "/home/leongedeon/artools-workspace/iso/$PROFILE/"
