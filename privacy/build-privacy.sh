#!/bin/bash
# Rebuild the Artix xfce ISO with the privacy persistence initramfs hook.
#
# This uses a temporary patched copy of the artools shell library (LIBDIR) so
# the system package /usr/share/artools/lib is not modified.  The bootfs
# (initramfs) is always regenerated; rootfs/livefs are reused unless the
# profile package/overlay inputs changed.
set -euo pipefail

WORKSPACE=/home/leongedeon/artools-workspace
PROFILE=xfce
INITSYS=dinit
BUILD_ROOT=/var/lib/artools/buildiso/${PROFILE}/artix
ISO_DIR=${WORKSPACE}/iso/${PROFILE}
INITRAMFS=/var/lib/artools/buildiso/${PROFILE}/iso/boot/initramfs-x86_64.img
TMP_DIR=/tmp/opencode
EXTRACT_DIR=${TMP_DIR}/initramfs-extract
PATCHED_LIB=${TMP_DIR}/artools-lib

# Never delete a build tree that still has overlayfs/tmpfs mounts underneath it:
# `rm -rf` would then delete the mounted data.  (Seen after an interrupted build.)
if findmnt -rno TARGET | grep -q "^${BUILD_ROOT}"; then
    echo "ERROR: leftover artools mounts under ${BUILD_ROOT}:" >&2
    findmnt -rno TARGET,SOURCE | grep "^${BUILD_ROOT}" >&2
    echo "       unmount them before rebuilding." >&2
    exit 1
fi

# The test harness and temporary patched library live here.  Create it before
# anything writes into it; /tmp/opencode is tmpfs and disappears on reboot.
mkdir -p "${TMP_DIR}"

export PRIVACY_DIR=${WORKSPACE}/privacy

echo "==> Checking privacy hook files"
for f in "${PRIVACY_DIR}/initcpio/artix" \
         "${PRIVACY_DIR}/initcpio/install-artix" \
         "${PRIVACY_DIR}/vconsole.conf" \
         "${PRIVACY_DIR}/artools-lib.patch"; do
    [[ -f $f ]] || { echo "ERROR: missing $f" >&2; exit 1; }
done

# Package/profile changes only take effect when rootfs/livefs are rebuilt.
# Keep a checksum of the profile inputs and force a full chroot rebuild when
# they changed (or when no state file exists yet).
profile_checksum() {
    {
        find -L "${WORKSPACE}/iso-profiles/xfce" \
                "${WORKSPACE}/iso-profiles/common" \
                -type f -print0 2>/dev/null | sort -z | xargs -0 sha256sum
    } | sha256sum | awk '{print $1}'
}

STATE_FILE=${BUILD_ROOT}/privacy-profile.sha256
CURRENT_SUM=$(profile_checksum)
if [[ ${FORCE_FULL:-0} == 1 ]] || \
   [[ ! -f $STATE_FILE ]] || \
   [[ $(cat "$STATE_FILE") != "$CURRENT_SUM" ]]; then
    echo "==> Profile changed (or no prior build state); forcing rootfs/livefs rebuild"
    rm -rf "${BUILD_ROOT}/rootfs" "${BUILD_ROOT}/rootfs.lock" \
           "${BUILD_ROOT}/livefs" "${BUILD_ROOT}/livefs.lock"
    # make_grub() is skipped while grub.lock exists, but the ISO's
    # /boot/grub/*.cfg is copied from the livefs (artix-grub-live templates,
    # shadowed by our live-overlay).  Without this the ISO keeps the previous
    # kernels.cfg and livefs-only changes (e.g. console=ttyS0) never appear.
    rm -f "${BUILD_ROOT}/grub.lock"
else
    echo "==> Profile unchanged; reusing rootfs/livefs"
fi

echo "==> Preparing a patched copy of the system artools library"
rm -rf "${PATCHED_LIB}"
cp -a /usr/share/artools/lib "${PATCHED_LIB}"
if ! patch --dry-run -p1 -d "${PATCHED_LIB}" \
        < "${PRIVACY_DIR}/artools-lib.patch" >/dev/null; then
    echo "ERROR: privacy/artools-lib.patch does not apply to /usr/share/artools/lib." >&2
    echo "       artools changed upstream; refresh the patch before rebuilding." >&2
    exit 1
fi
patch -p1 -d "${PATCHED_LIB}" < "${PRIVACY_DIR}/artools-lib.patch"
export LIBDIR=${PATCHED_LIB}

echo "==> Forcing bootfs (initramfs) rebuild"
rm -f "${BUILD_ROOT}/bootfs.lock"
rm -rf "${BUILD_ROOT}/bootfs"

echo "==> Disk space before build"
df -h /

echo "==> Building ${PROFILE} ISO (init: ${INITSYS})"
echo "    LIBDIR=${LIBDIR}"
echo "    PRIVACY_DIR=${PRIVACY_DIR}"
buildiso -p "${PROFILE}" -i "${INITSYS}" -c
printf '%s\n' "${CURRENT_SUM}" > "${STATE_FILE}"

echo "==> Verifying the generated initramfs"
lsinitcpio -l "$INITRAMFS" > "${TMP_DIR}/initramfs-list.txt"
status=0
# ext4 is builtin in the Artix kernel (CONFIG_EXT4_FS=y), so no ext4.ko.
for pat in 'hooks/artix' 'usr/bin/cryptsetup' 'dm-crypt' '13-dm-disk.rules' \
           'keymap.bin'; do
    if grep -q "$pat" "${TMP_DIR}/initramfs-list.txt"; then
        echo "  ok: $pat"
    else
        echo "  MISSING: $pat"
        status=1
    fi
done

echo "==> Verifying the privacy hook text inside the initramfs"
rm -rf "$EXTRACT_DIR"
mkdir -p "$EXTRACT_DIR"
(
    cd "$EXTRACT_DIR"
    lsinitcpio -x --cpio "$INITRAMFS" >/dev/null
)
if cmp -s "$EXTRACT_DIR/hooks/artix" "${PRIVACY_DIR}/initcpio/artix"; then
    echo "  ok: hooks/artix matches the privacy hook"
else
    echo "  ERROR: hooks/artix does not match ${PRIVACY_DIR}/initcpio/artix"
    status=1
fi
rm -rf "$EXTRACT_DIR"

echo "==> Verifying dinit service symlinks inside the ISO"
# A dangling /etc/dinit.d/boot.d entry makes dinit print
# "Ignoring unresolved dependency ..." and silently skips that service.
# The livefs overlay only carries the boot.d links; the service definitions
# usually live in the rootfs, so both trees are checked against each other.
ISO_FILE=$(ls -1t "${ISO_DIR}"/*.iso | head -1)
for img in livefs rootfs; do
    rm -rf "${TMP_DIR}/iso-${img}" "${TMP_DIR}/sq-${img}"
    mkdir -p "${TMP_DIR}/iso-${img}"
    bsdtar -xf "${ISO_FILE}" -C "${TMP_DIR}/iso-${img}" "LiveOS/${img}.img"
    SQ="${TMP_DIR}/iso-${img}/LiveOS/${img}.img"
    unsquashfs -q -f -d "${TMP_DIR}/sq-${img}" "$SQ" etc/dinit.d >/dev/null
    if unsquashfs -l "$SQ" 2>/dev/null | grep -qx 'squashfs-root/usr/lib/dinit.d'; then
        unsquashfs -q -f -d "${TMP_DIR}/sq-${img}" "$SQ" usr/lib/dinit.d >/dev/null
    fi
    rm -rf "${TMP_DIR}/iso-${img}"
done

if ! dangling=$(python3 - "${TMP_DIR}/sq-livefs" "${TMP_DIR}/sq-rootfs" <<'PY'
import os, sys

roots = sys.argv[1:]
bad = []
for root in roots:
    for dirpath, dirnames, files in os.walk(os.path.join(root, "etc/dinit.d")):
        for name in dirnames + files:
            path = os.path.join(dirpath, name)
            if not os.path.islink(path):
                continue
            target = os.readlink(path)
            if target.startswith("/"):
                candidates = [os.path.join(r, target.lstrip("/")) for r in roots]
            else:
                candidates = [os.path.join(dirpath, target)]
            if not any(os.path.exists(os.path.normpath(c)) for c in candidates):
                bad.append("%s: %s -> %s" % (os.path.basename(root),
                                             os.path.relpath(path, root), target))
print("\n".join(bad))
sys.exit(1 if bad else 0)
PY
); then
    echo "  ERROR: dangling dinit symlinks in the ISO:"
    echo "$dangling" | sed 's/^/    /'
    status=1
else
    echo "  ok: no dangling dinit service symlinks"
fi
rm -rf "${TMP_DIR}/sq-livefs" "${TMP_DIR}/sq-rootfs"

echo "==> ISO"
ls -lh "${ISO_DIR}"
sha256sum "${ISO_DIR}"/*.iso | tee "${TMP_DIR}/privacy-iso.sha256"

echo "==> Disk space after build"
df -h /

exit "$status"
