#!/bin/bash
# Rebuild the GoonR OS xfce (dinit) live ISO.
#
# This used to delete buildiso/.../livefs itself and call buildiso directly.
# Run without root that printed hundreds of "Permission denied" errors; run on
# a tree with leftover artools mounts it could delete mounted data.  It is now
# a thin, safe wrapper around privacy/build-privacy.sh, which is the canonical
# builder (it hashes the profile, reuses rootfs/livefs when unchanged, always
# rebuilds the privacy initramfs, and verifies the result).
#
# Run as root:
#   sudo ./rebuild-xfce-no-calamares.sh
# Force a full rootfs+livefs rebuild:
#   sudo FORCE_FULL=1 ./rebuild-xfce-no-calamares.sh

set -euo pipefail

WORKSPACE=/home/leongedeon/artools-workspace
BUILD_ROOT=/var/lib/artools/buildiso

if [[ $EUID -ne 0 ]]; then
    echo "ERROR: buildiso must run as root. Re-run with: sudo $0" >&2
    exit 1
fi

if findmnt -rno TARGET | grep -q "^${BUILD_ROOT}"; then
    echo "ERROR: leftover artools mounts under ${BUILD_ROOT}:" >&2
    findmnt -rno TARGET,SOURCE | grep "^${BUILD_ROOT}" >&2
    echo "       unmount them before rebuilding." >&2
    exit 1
fi

exec "${WORKSPACE}/privacy/build-privacy.sh" "$@"
