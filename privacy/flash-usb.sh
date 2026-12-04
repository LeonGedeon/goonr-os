#!/bin/bash
# Flash the GoonR OS privacy ISO to a USB stick, append an encrypted
# persistence partition, and format it.
#
#   sudo ./flash-usb.sh /dev/sdX
#
# WARNING: this wipes the ENTIRE device. It refuses to run if any
# partition of the target is mounted, and it asks you to type the exact
# device path after showing lsblk (not just "ERASE").
set -euo pipefail

# The checkout root is the parent of this script's directory, wherever the
# repository was cloned.
WORKSPACE=$(realpath "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/..")
ISO_DIR=${WORKSPACE}/iso/xfce
PERSIST_LABEL=${PERSIST_LABEL:-GOONROS_PERSIST}
# ext4 labels are limited to 16 bytes, so the filesystem label is fixed
# instead of derived from PERSIST_LABEL (GOONROS_PERSIST_FS would not fit).
PERSIST_FS_LABEL=${PERSIST_FS_LABEL:-GOONROS_FS}
MAPPER=${MAPPER:-goonros_persist}
# Optional key file for unattended testing. Its bytes are used verbatim as the
# passphrase, so do not add a trailing newline. Real use should prompt instead.
LUKS_KEYFILE=${LUKS_KEYFILE:-}

die() { echo "ERROR: $*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run this as root (sudo $0 $*)"
[[ $# -eq 1 ]] || die "usage: $0 /dev/sdX"
DEV=$1
[[ -b $DEV ]] || die "$DEV is not a block device"

ISO=${ISO:-$(ls -1t "${ISO_DIR}"/goonros-xfce-dinit-*-x86_64.iso 2>/dev/null | head -n1 || true)}
[[ -n ${ISO:-} && -f $ISO ]] || die "no ISO found in $ISO_DIR (set ISO=/path/to.iso)"

[[ $(lsblk -dno TYPE "$DEV") =~ ^(disk|loop)$ ]] || \
    die "$DEV is not a whole disk (or loop device)"

# Refuse if anything on the target is mounted or in use.
if lsblk -nrpo MOUNTPOINT "$DEV" 2>/dev/null | grep -q '[^[:space:]]'; then
    die "a partition on $DEV is mounted; unmount it first"
fi
if swapon --show=NAME --noheadings 2>/dev/null | grep -q "^$DEV"; then
    die "a swap partition on $DEV is active; swapoff it first"
fi

# Never wipe the disk that holds the running root filesystem.
ROOT_SRC=$(findmnt -n -o SOURCE / 2>/dev/null || true)
ROOT_DISK=''
if [[ -n $ROOT_SRC ]]; then
    ROOT_PK=$(lsblk -no PKNAME "$ROOT_SRC" 2>/dev/null | head -n1 || true)
    [[ -n $ROOT_PK ]] && ROOT_DISK="/dev/$ROOT_PK"
fi
if [[ -n $ROOT_DISK && $DEV == "$ROOT_DISK" ]]; then
    die "refusing to erase $DEV: it contains the running root filesystem"
fi

ISO_BYTES=$(stat -c%s "$ISO")
DEV_BYTES=$(blockdev --getsize64 "$DEV")
(( DEV_BYTES > ISO_BYTES + 512*1024*1024 )) || \
    die "$DEV is too small for $ISO plus persistence (need >512 MiB free after the ISO)"

# First partition sector, rounded up to 1 MiB and placed after the ISO image.
START=$(( (ISO_BYTES + 1048575) / 1048576 * 2048 ))

echo "==> Target device"
lsblk -o NAME,SIZE,TYPE,TRAN,RM,MOUNTPOINT,FSTYPE,LABEL,MODEL "$DEV"
echo
echo "ISO:        $ISO ($(numfmt --to=iec "$ISO_BYTES"))"
echo "Device:     $DEV ($(lsblk -dno MODEL "$DEV" | sed 's/ *$//'), $(numfmt --to=iec "$DEV_BYTES"))"
echo "Persist:    partition 3, starting at sector $START"
echo "LUKS label: $PERSIST_LABEL   filesystem label: $PERSIST_FS_LABEL"
echo

RM=$(lsblk -dno RM "$DEV" 2>/dev/null | tr -d '[:space:]')
TRAN=$(lsblk -dno TRAN "$DEV" 2>/dev/null | tr -d '[:space:]')
if [[ $RM != 1 || $TRAN != usb ]]; then
    echo "!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!"
    echo "WARNING: $DEV does not look like a removable USB device"
    echo "         (RM=${RM:-?}, TRAN=${TRAN:-none})."
    echo "         Double-check that this is not an internal disk."
    echo "!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!"
    echo
fi

echo "This will ERASE EVERYTHING on $DEV."
read -r -p "Type the device path ($DEV) to continue: " answer
[[ $answer == "$DEV" ]] || die "aborted"

echo "==> Writing ISO to $DEV"
dd if="$ISO" of="$DEV" bs=4M conv=fsync status=progress
sync

echo "==> Re-reading partition table"
blockdev --rereadpt "$DEV" 2>/dev/null || true
partprobe "$DEV" 2>/dev/null || true

LAST_END=$(sfdisk -d "$DEV" | sed -n 's/.*start= *\([0-9][0-9]*\), size= *\([0-9][0-9]*\).*/\1 \2/p' \
    | awk '{end=$1+$2; if (end>m) m=end} END {print m+0}')
(( LAST_END > 0 )) || die "could not parse the partition table of $DEV"
(( START > LAST_END )) || die "computed start ($START) is not after the last partition ($LAST_END)"

echo "==> Appending persistence partition (start=$START)"
echo "start=$START, type=83" | sfdisk --append --force "$DEV"
sync
blockdev --rereadpt "$DEV" 2>/dev/null || true
partprobe "$DEV" 2>/dev/null || true

case "$DEV" in
    *[0-9]) PART="${DEV}p3" ;;
    *)      PART="${DEV}3" ;;
esac
for _ in $(seq 1 15); do
    [[ -b $PART ]] && break
    sleep 1
done
[[ -b $PART ]] || die "partition $PART did not appear"

# When the new ISO is smaller than the old one, the previous persistence
# partition starts *inside* the new p3.  Its LUKS header would then survive in
# plaintext inside the new (encrypted) data area.  Zero the leading region so
# the old header/keyslots are gone even if the old passphrase is known.
WIPE_HEAD_MIB=${WIPE_HEAD_MIB:-256}
echo "==> Clearing the first ${WIPE_HEAD_MIB} MiB of $PART (stale signatures/headers)"
dd if=/dev/zero of="$PART" bs=1M count="$WIPE_HEAD_MIB" conv=fsync status=none

echo "==> Wiping old signatures on $PART"
wipefs -a "$PART" >/dev/null

echo "==> Creating LUKS2 container on $PART"
luks_args=(
    --type luks2
    --label "$PERSIST_LABEL"
    --cipher aes-xts-plain64
    --key-size 512
    --hash sha512
    --pbkdf argon2id
    --pbkdf-memory 262144
    --iter-time 2000
)
if [[ -n $LUKS_KEYFILE ]]; then
    [[ -r $LUKS_KEYFILE ]] || die "cannot read LUKS_KEYFILE=$LUKS_KEYFILE"
    echo "    (using key file $LUKS_KEYFILE instead of a passphrase prompt)"
    luks_args+=(--key-file "$LUKS_KEYFILE")
else
    echo "    (you will be asked for the persistence passphrase twice)"
fi
cryptsetup luksFormat "${luks_args[@]}" "$PART"

echo "==> Formatting the unlocked filesystem"
if [[ -n $LUKS_KEYFILE ]]; then
    cryptsetup open --key-file "$LUKS_KEYFILE" "$PART" "$MAPPER"
else
    cryptsetup open "$PART" "$MAPPER"
fi
mkfs.ext4 -L "$PERSIST_FS_LABEL" -m 1 \
    -E lazy_itable_init=0,lazy_journal_init=0 \
    "/dev/mapper/$MAPPER"
cryptsetup close "$MAPPER"

sync
echo
echo "==> Done."
sfdisk -l "$DEV" || true
echo
echo "Boot the USB. At startup you will be prompted:"
echo "  'Encrypted persistent storage found on ...'"
echo "Enter the passphrase to unlock full persistence, or press Enter"
echo "to boot a normal live session without accessing saved data."
