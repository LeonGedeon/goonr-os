#!/bin/bash
# Rebuild the GoonR OS xfce ISO with the privacy persistence initramfs hook.
#
# This uses temporary patched copies of the artools shell library (LIBDIR) and
# of /usr/bin/buildiso so the system package is not modified.  The buildiso copy
# carries the GoonR OS ISO name/label (privacy/buildiso.patch); the library copy
# carries the privacy hook, the userspawn fix and the goonros GRUB theme/EFI
# label (privacy/artools-lib.patch).  The bootfs (initramfs) is always
# regenerated; rootfs/livefs are reused unless the profile package/overlay
# inputs changed.
set -euo pipefail

# The checkout root is the parent of this script's directory, wherever the
# repository was cloned.  buildiso reads the profile from
# ${WORKSPACE_DIR}/iso-profiles and writes to ${ISO_POOL}; both default to
# ~/artools-workspace, so point them at this checkout.
WORKSPACE=$(realpath "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/..")
export WORKSPACE_DIR=${WORKSPACE}
export ISO_POOL=${WORKSPACE}/iso

# --full forces a rootfs/livefs rebuild.  FORCE_FULL=1 still works when it
# reaches the script, but sudo's env_reset usually drops it.
for arg in "$@"; do
    case $arg in
        --full) FORCE_FULL=1 ;;
        *) echo "usage: $0 [--full]" >&2; exit 2 ;;
    esac
done
PROFILE=xfce
INITSYS=dinit
# artools hardcodes the per-profile work directory name; buildiso.patch only
# changes the ISO name/label, so this path intentionally still says artix.
BUILD_ROOT=/var/lib/artools/buildiso/${PROFILE}/artix
ISO_DIR=${WORKSPACE}/iso/${PROFILE}
INITRAMFS=/var/lib/artools/buildiso/${PROFILE}/iso/boot/initramfs-x86_64.img
TMP_DIR=/tmp/opencode
EXTRACT_DIR=${TMP_DIR}/initramfs-extract
PATCHED_LIB=${TMP_DIR}/artools-lib
PATCHED_BUILDISO_DIR=${TMP_DIR}/buildiso-patched
PATCHED_BUILDISO=${PATCHED_BUILDISO_DIR}/buildiso

# Never delete a build tree that still has overlayfs/tmpfs mounts underneath it:
# `rm -rf` would then delete the mounted data.  (Seen after an interrupted build.)
# Capture the list first: `findmnt | grep -q` under `set -o pipefail` can make
# findmnt die of SIGPIPE and the check would silently pass.
LEFTOVER_MOUNTS=$(findmnt -rno TARGET,SOURCE | grep -E "^${BUILD_ROOT}(/| )" || true)
if [[ -n ${LEFTOVER_MOUNTS} ]]; then
    echo "ERROR: leftover artools mounts under ${BUILD_ROOT}:" >&2
    echo "${LEFTOVER_MOUNTS}" >&2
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
         "${PRIVACY_DIR}/artools-lib.patch" \
         "${PRIVACY_DIR}/buildiso.patch"; do
    [[ -f $f ]] || { echo "ERROR: missing $f" >&2; exit 1; }
done

echo "==> Checking GoonR OS branding inputs"
for f in "${WORKSPACE}/iso-profiles/xfce/root-overlay/usr/lib/os-release" \
         "${WORKSPACE}/iso-profiles/xfce/root-overlay/etc/os-release" \
         "${WORKSPACE}/iso-profiles/xfce/live-overlay/usr/lib/os-release" \
         "${WORKSPACE}/iso-profiles/xfce/root-overlay/etc/lsb-release" \
         "${WORKSPACE}/iso-profiles/xfce/root-overlay/usr/share/goonros/logo.txt" \
         "${WORKSPACE}/iso-profiles/xfce/root-overlay/etc/xdg/fastfetch/config.jsonc" \
         "${WORKSPACE}/iso-profiles/xfce/root-overlay/etc/skel/.bashrc" \
         "${WORKSPACE}/iso-profiles/xfce/root-overlay/etc/skel/.config/fastfetch/config.jsonc" \
         "${WORKSPACE}/iso-profiles/xfce/live-overlay/usr/share/grub/cfg/variable.cfg" \
         "${WORKSPACE}/iso-profiles/xfce/root-overlay/usr/share/grub/themes/goonros/theme.txt"; do
    [[ -f $f ]] || { echo "ERROR: missing $f" >&2; exit 1; }
done

# GRUB's JPEG reader only handles baseline (SOF0).  A progressive background
# makes gfxmenu fail and fall back to the plain text menu (2026-11-14, and the
# file was re-saved as progressive again on 2026-11-28).
GRUB_BG="${WORKSPACE}/iso-profiles/xfce/root-overlay/usr/share/grub/themes/goonros/background.jpg"
if file -b "${GRUB_BG}" | grep -q progressive; then
    echo "ERROR: ${GRUB_BG} is a progressive JPEG; GRUB cannot load it." >&2
    echo "       fix: magick in.jpg -interlace none -type TrueColor ${GRUB_BG}" >&2
    exit 1
fi

# The two fastfetch configs must stay byte-identical (system default and skel).
cmp -s "${WORKSPACE}/iso-profiles/xfce/root-overlay/etc/xdg/fastfetch/config.jsonc" \
       "${WORKSPACE}/iso-profiles/xfce/root-overlay/etc/skel/.config/fastfetch/config.jsonc" \
    || { echo "ERROR: the system and skel fastfetch configs differ" >&2; exit 1; }

# Importing the extension-less Python tools (goonr-privacy-widget,
# goonr-dnsblock) with SourceFileLoader on the host writes a __pycache__ next to
# them.  Those .pyc files would ship in the ISO and change the profile checksum,
# so drop them before anything reads the overlay.
find "${WORKSPACE}/iso-profiles" -type d -name __pycache__ -prune \
     -exec rm -rf {} + 2>/dev/null || true

# Package/profile changes only take effect when rootfs/livefs are rebuilt.
# Keep a checksum of the profile inputs and force a full chroot rebuild when
# they changed (or when no state file exists yet).
profile_checksum() {
    {
        find -L "${WORKSPACE}/iso-profiles/xfce" \
                "${WORKSPACE}/iso-profiles/common" \
                -type f -print0 2>/dev/null | sort -z | xargs -0 sha256sum
        # The patches change rootfs/livefs/GRUB generation too (services.sh
        # userspawn fix, grub.sh theme/EFI label, buildiso ISO label).
        sha256sum "${PRIVACY_DIR}/artools-lib.patch" \
                  "${PRIVACY_DIR}/buildiso.patch"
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

echo "==> Preparing a patched copy of buildiso (GoonR OS ISO name and label)"
rm -rf "${PATCHED_BUILDISO_DIR}"
mkdir -p "${PATCHED_BUILDISO_DIR}"
cp /usr/bin/buildiso "${PATCHED_BUILDISO}"
if ! patch --dry-run -p1 -d "${PATCHED_BUILDISO_DIR}" \
        < "${PRIVACY_DIR}/buildiso.patch" >/dev/null; then
    echo "ERROR: privacy/buildiso.patch does not apply to /usr/bin/buildiso." >&2
    echo "       artools changed upstream; refresh the patch before rebuilding." >&2
    exit 1
fi
patch -p1 -d "${PATCHED_BUILDISO_DIR}" < "${PRIVACY_DIR}/buildiso.patch" >/dev/null
chmod +x "${PATCHED_BUILDISO}"

echo "==> Forcing bootfs (initramfs) rebuild"
rm -f "${BUILD_ROOT}/bootfs.lock"
rm -rf "${BUILD_ROOT}/bootfs"

echo "==> Disk space before build"
df -h /

echo "==> Building ${PROFILE} ISO (init: ${INITSYS})"
echo "    LIBDIR=${LIBDIR}"
echo "    PRIVACY_DIR=${PRIVACY_DIR}"
"${PATCHED_BUILDISO}" -p "${PROFILE}" -i "${INITSYS}" -c
printf '%s\n' "${CURRENT_SUM}" > "${STATE_FILE}"

echo "==> Verifying the generated initramfs"
lsinitcpio -l "$INITRAMFS" > "${TMP_DIR}/initramfs-list.txt"
status=0
# ext4 is builtin in the kernel (CONFIG_EXT4_FS=y), so no ext4.ko.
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
    # List once: `unsquashfs -l | grep -q` would make unsquashfs die of SIGPIPE
    # and, with `set -o pipefail`, silently report "not found".
    unsquashfs -l "$SQ" 2>/dev/null > "${TMP_DIR}/squashfs-${img}.list" || true
    if grep -qx 'squashfs-root/usr/lib/dinit.d' "${TMP_DIR}/squashfs-${img}.list"; then
        unsquashfs -q -f -d "${TMP_DIR}/sq-${img}" "$SQ" usr/lib/dinit.d >/dev/null
    fi
    rm -f "${TMP_DIR}/squashfs-${img}.list"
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

echo "==> Verifying GoonR OS branding and the live user's skel files"
# In an Artix rootfs /etc/os-release is a symlink to ../usr/lib/os-release
# (owned by `filesystem`), so the branded text has to live in
# usr/lib/os-release; the profile ships the /etc symlink as well so the
# overlay mirrors the installed layout.  The livefs upper layer is
# basestrapped *after* the rootfs overlay, so a `filesystem` (re)install there
# would shadow the branded file -- live-overlay/usr/lib/os-release is an
# identical copy for exactly that case.
brand_status=0
# Hide the file list from `set -o pipefail`: `grep -q` exits on the first
# match, unsquashfs then dies of SIGPIPE and the pipeline would report 141.
iso_has() { grep -qx "squashfs-root/$1" "${TMP_DIR}/brand-${img}.list"; }
iso_cat() { unsquashfs -cat "$SQ" "$1" 2>/dev/null || true; }
for img in rootfs livefs; do
    rm -rf "${TMP_DIR}/brand-${img}"
    mkdir -p "${TMP_DIR}/brand-${img}"
    bsdtar -xf "${ISO_FILE}" -C "${TMP_DIR}/brand-${img}" "LiveOS/${img}.img"
    SQ="${TMP_DIR}/brand-${img}/LiveOS/${img}.img"
    unsquashfs -l "$SQ" 2>/dev/null > "${TMP_DIR}/brand-${img}.list" || true

    if iso_has usr/lib/os-release; then
        if iso_cat usr/lib/os-release | grep -qx 'ID=goonros' &&
           iso_cat usr/lib/os-release | grep -qx 'PRETTY_NAME="GoonR OS"' &&
           iso_cat usr/lib/os-release | grep -qx 'ID_LIKE=arch'; then
            echo "  ok: ${img}: os-release is GoonR OS (ID=goonros, ID_LIKE=arch)"
        else
            echo "  ERROR: ${img}: usr/lib/os-release is not the GoonR OS one"
            brand_status=1
        fi
    elif [[ $img == rootfs ]]; then
        echo "  ERROR: rootfs: usr/lib/os-release is missing"
        brand_status=1
    else
        echo "  ok: livefs: no os-release override (rootfs branding applies)"
    fi

    if [[ $img == rootfs ]]; then
        if unsquashfs -ll "$SQ" etc/os-release 2>/dev/null \
                | grep -q '^l.*squashfs-root/etc/os-release -> ../usr/lib/os-release'; then
            echo "  ok: rootfs: /etc/os-release is a symlink to ../usr/lib/os-release"
        else
            echo "  ERROR: rootfs: /etc/os-release is not a symlink"
            brand_status=1
        fi
        for f in usr/share/goonros/logo.txt \
                 etc/xdg/fastfetch/config.jsonc \
                 etc/skel/.config/fastfetch/config.jsonc; do
            if iso_has "$f"; then
                echo "  ok: rootfs: $f"
            else
                echo "  ERROR: rootfs: missing $f"
                brand_status=1
            fi
        done
        if cmp -s <(iso_cat usr/share/goonros/logo.txt) \
                  "${WORKSPACE}/iso-profiles/xfce/root-overlay/usr/share/goonros/logo.txt"; then
            echo "  ok: rootfs: logo.txt matches the profile source"
        else
            echo "  ERROR: rootfs: logo.txt differs from the profile source"
            brand_status=1
        fi
        if iso_cat etc/skel/.bashrc | grep -q 'command -v fastfetch'; then
            echo "  ok: rootfs: skel .bashrc runs fastfetch on interactive shells"
        else
            echo "  ERROR: rootfs: skel .bashrc has no fastfetch snippet"
            brand_status=1
        fi
    fi

    # `useradd -m` copies /etc/skel into /home/${LIVEUSER} at build time, so
    # the files must show up in the livefs image (the writable upper layer).
    if [[ $img == livefs ]]; then
        for f in home/goonros/.bashrc \
                 home/goonros/.config/fastfetch/config.jsonc; do
            if iso_has "$f"; then
                echo "  ok: livefs: $f (skel reached the live user)"
            else
                echo "  ERROR: livefs: missing $f (skel did not reach the live user)"
                brand_status=1
            fi
        done
        if iso_cat home/goonros/.bashrc | grep -q 'command -v fastfetch'; then
            echo "  ok: livefs: live user's .bashrc runs fastfetch"
        else
            echo "  ERROR: livefs: live user's .bashrc has no fastfetch snippet"
            brand_status=1
        fi
    fi
    rm -rf "${TMP_DIR}/brand-${img}"
    rm -f "${TMP_DIR}/brand-${img}.list"
done
if (( brand_status != 0 )); then
    echo "  Branding verification FAILED"
    status=1
else
    echo "  ok: branding and skel propagation verified"
fi

echo "==> Verifying ISO label / boot parameters / GRUB theme consistency"
# The volume id, the kernel "label=" argument and the initramfs hook's
# /dev/disk/by-label lookup must all agree, or the live root cannot be found.
VOLID=$(blkid -p -o value -s LABEL "${ISO_FILE}" 2>/dev/null || true)
KLABEL=$(bsdtar -xOf "${ISO_FILE}" boot/grub/kernels.cfg 2>/dev/null \
    | sed -n 's/.*\(label=[A-Za-z0-9_]*\).*/\1/p' | head -n1 | cut -d= -f2)
THEME=$(bsdtar -xOf "${ISO_FILE}" boot/grub/variable.cfg 2>/dev/null \
    | sed -n 's|^grub_theme=||p' | head -n1)
echo "  volume id : ${VOLID:-<none>}"
echo "  grub label: ${KLABEL:-<none>}"
echo "  grub theme: ${THEME:-<none>}"
if [[ -n "${VOLID}" && "${VOLID}" == "${KLABEL}" ]]; then
    echo "  ok: ISO volume id matches the kernel label= parameter"
else
    echo "  ERROR: ISO volume id '${VOLID}' != kernel label= '${KLABEL}'"
    status=1
fi
if [[ -n "${THEME}" ]] && bsdtar -tf "${ISO_FILE}" "${THEME#/}" >/dev/null 2>&1; then
    echo "  ok: GRUB theme exists in the ISO (${THEME})"
else
    echo "  ERROR: GRUB theme '${THEME}' is missing from the ISO"
    status=1
fi

echo "==> ISO"
ls -lh "${ISO_DIR}"
sha256sum "${ISO_DIR}"/*.iso | tee "${TMP_DIR}/privacy-iso.sha256"

echo "==> Disk space after build"
df -h /

exit "$status"
