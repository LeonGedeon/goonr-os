#!/bin/bash
# Unprivileged tests for the GoonR OS installer (Linux build).
#
#   make test                      synthetic ISOs only
#   REAL_ISO=/path/x.iso make test also flashes the real ISO into an image
#   GUI=1 make test                also drives the GTK front end (needs $DISPLAY)
#
# Everything targets regular image files (test_file=1); no root, no disks.
set -euo pipefail
cd "$(dirname "$0")/.."

B=build
HELPER=${HELPER:-$B/goonr-flash-helper}
LIVEUSER=../iso-profiles/xfce/root-overlay/usr/local/bin/goonr-liveuser
T=$(mktemp -d "${TMPDIR:-/tmp}/goonr-installer-test.XXXXXX")
trap 'rm -rf "$T"' EXIT
PASS=0 FAIL=0
ok()   { PASS=$((PASS + 1)); echo "  ok: $*"; }
bad()  { FAIL=$((FAIL + 1)); echo "  FAIL: $*"; }

HASH='$6$abcdefghijklmnop$J/AWykHqo2Tx5UtavGnFc3ytI33la50JpzLTarSWVhkIXK6wOjNwwZjsrIw2UgmrER2EKrSHCeQyAINEEXAk1/'
ID=0123456789abcdef0123456789abcdef

mkiso() { # mkiso FILE MiB LABEL [slot3]
    python3 - "$@" <<'PY'
import os, struct, sys
path, mib, label = sys.argv[1], int(sys.argv[2]), sys.argv[3]
slot3 = len(sys.argv) > 4
size = mib * 1024 * 1024 - 6 * 2048          # deliberately not MiB aligned
with open(path, "wb") as f:
    f.write(os.urandom(size))
    f.seek(0)
    mbr = bytearray(os.urandom(446)) + bytearray(66)
    efi = 8192
    p1 = (64, size // 512 - 64 - efi)
    p2 = (size // 512 - efi, efi)
    def entry(boot, typ, start, n):
        return bytes([0x80 if boot else 0, 0, 0, 0, typ, 0, 0, 0]) + struct.pack("<II", start, n)
    mbr[446:462] = entry(True, 0x00, *p1)
    mbr[462:478] = entry(False, 0xef, *p2)
    if slot3:
        mbr[478:494] = entry(False, 0x83, size // 512, 2048)
    mbr[510:512] = b"\x55\xaa"
    f.write(mbr)
    f.seek(32768)
    pvd = bytearray(2048)
    pvd[0] = 1
    pvd[1:6] = b"CD001"
    pvd[6] = 1
    pvd[40:72] = label.encode().ljust(32, b" ")
    f.write(pvd)
PY
}

run_helper() { # run_helper ISO IMAGE PERSIST [extra lines]  -> prints output, returns status
    local iso=$1 img=$2 persist=$3; shift 3
    {
        printf 'iso=%s\ndevice=%s\nexpect_size=%s\npersist=%s\nautologin=1\nuser=leon\nhash=%s\nid=%s\ntest_file=1\n' \
            "$iso" "$img" "$(stat -c%s "$img")" "$persist" "$HASH" "$ID"
        for l in "$@"; do printf '%s\n' "$l"; done
        echo go
    } | "$HELPER"
}

check_layout() { # check_layout ISO IMAGE PERSIST AUTOLOGIN USER
    python3 - "$@" <<'PY'
import struct, sys
iso, img, persist = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
MiB = 1 << 20
isob = open(iso, "rb").read()
with open(img, "rb") as f:
    head = f.read(len(isob))
    f.seek(0, 2)
    disk = f.tell()
def ent(buf, i):
    e = buf[446 + 16 * i: 462 + 16 * i]
    return e[4], struct.unpack("<I", e[8:12])[0], struct.unpack("<I", e[12:16])[0], e
errs = []
# ISO region identical except MBR entries 3 and 4
if head[:478] != isob[:478] or head[510:] != isob[510:]:
    errs.append("ISO region differs from the ISO outside partition slots 3/4")
iso_end = max(s + n for t, s, n, e in (ent(isob, 0), ent(isob, 1)))
start = -(-max(len(isob) // 512, iso_end) // 2048) * 2048
end = (min(disk // 512, 0xffffffff) // 2048) * 2048
t3, s3, n3, e3 = ent(head, 2)
t4, s4, n4, e4 = ent(head, 3)
for i in (0, 1):
    if ent(head, i) != ent(isob, i):
        errs.append("ISO partition %d changed" % (i + 1))
if persist:
    want3 = (0x83, start, end - 2048 - start)
    want4 = (0xda, end - 2048, 2048)
    if (t3, s3, n3) != want3: errs.append("p3 %r != %r" % ((t3, s3, n3), want3))
    if (t4, s4, n4) != want4: errs.append("p4 %r != %r" % ((t4, s4, n4), want4))
    cfg = s4
else:
    if (t3, s3, n3) != (0xda, start, 2048): errs.append("p3 %r is not the config partition" % ((t3, s3, n3),))
    if e4 != bytes(16): errs.append("p4 not empty")
    cfg = s3
for e in (e3, e4):
    if e != bytes(16) and (e[0] != 0 or e[1:4] != b"\xfe\xff\xff" or e[5:8] != b"\xfe\xff\xff"):
        errs.append("bad CHS/boot fields in new entry")
with open(img, "rb") as f:
    f.seek(cfg * 512)
    block = f.read(MiB)
    open(img + ".cfg", "wb").write(block[:4096])
    if block[4096:] != bytes(MiB - 4096): errs.append("config partition not zero after the block")
    if persist:
        f.seek(s3 * 512)
        if f.read(256 * MiB) != bytes(256 * MiB): errs.append("persistence head not zeroed")
    f.seek(disk - MiB)
    tail = f.read(MiB)
    if not persist and tail != bytes(MiB): errs.append("last MiB (old backup GPT) not zeroed")
if errs:
    print("\n".join(errs)); sys.exit(1)
PY
}

echo "== build"
make -s all "$B/crypt_test"

echo "== sha512-crypt matches openssl"
for pw in 'goonros' 'x' 'heslo s medzerou' 'Ľščťžý€' "$(printf 'p%.0s' {1..150})" 'a:b$c\d'; do
    for salt in abcdefghijklmnop Q saltsalt; do
        if [ "$($B/crypt_test "$pw" "$salt")" = "$(openssl passwd -6 -salt "$salt" "$pw")" ]; then ok "crypt [$pw][$salt]"
        else bad "crypt [$pw][$salt]"; fi
    done
done
[ "$($B/crypt_test 'secret' 'abcdefghijklmnop')" = "$(openssl passwd -6 -salt abcdefghijklmnop secret)" ] || bad "fixture"
# Fixture hash used below is a real hash of "secret".
[ "$HASH" = "$(openssl passwd -6 -salt abcdefghijklmnop secret)" ] && ok "fixture hash" || bad "fixture hash"

echo "== synthetic ISO, persistence on"
mkiso "$T/a.iso" 80 GOONROS_202612
truncate -s 2G "$T/img"
head -c 4M /dev/urandom | dd of="$T/img" conv=notrunc status=none
head -c 1M /dev/urandom | dd of="$T/img" bs=1M seek=2047 conv=notrunc status=none   # fake backup GPT
out=$(run_helper "$T/a.iso" "$T/img" 1) && st=0 || st=$?
if [ $st = 0 ] && grep -qx OK <<<"$out"; then ok "helper OK"; else bad "helper failed: $(tail -n2 <<<"$out")"; fi
grep -q '^P 3 ' <<<"$out" && ok "verify stage ran" || bad "no verify progress"
if r=$(check_layout "$T/a.iso" "$T/img" 1); then ok "layout persist"; else bad "layout: $r"; fi
if c=$(bash "$LIVEUSER" --check "$T/img.cfg"); then
    grep -qx 'user=leon' <<<"$c" && grep -qx "hash=$HASH" <<<"$c" && grep -qx 'persist=setup' <<<"$c" &&
        grep -qx 'persist_part=3' <<<"$c" && grep -qx 'autologin=1' <<<"$c" && grep -qx "id=$ID" <<<"$c" &&
        ok "goonr-liveuser parses the block" || bad "parsed values: $c"
else bad "goonr-liveuser rejected the block: $c"; fi
sfdisk -d "$T/img" >/dev/null 2>&1 && ok "sfdisk reads the table" || bad "sfdisk cannot read the table"
sfdisk -d "$T/img" 2>/dev/null | sed 's/^/     /'

echo "== synthetic ISO, persistence off"
truncate -s 0 "$T/img"; truncate -s 300M "$T/img"
head -c 1M /dev/urandom | dd of="$T/img" bs=1M seek=299 conv=notrunc status=none
out=$(run_helper "$T/a.iso" "$T/img" 0) || true
grep -qx OK <<<"$out" && ok "helper OK" || bad "helper failed: $(tail -n2 <<<"$out")"
if r=$(check_layout "$T/a.iso" "$T/img" 0); then ok "layout no-persist"; else bad "layout: $r"; fi
c=$(bash "$LIVEUSER" --check "$T/img.cfg") && grep -qx 'persist=none' <<<"$c" && ok "persist=none parsed" || bad "persist=none: $c"

echo "== refusals"
truncate -s 0 "$T/img"; truncate -s 500M "$T/img"
out=$(run_helper "$T/a.iso" "$T/img" 1) || true
grep -q '^ERR the stick is too small' <<<"$out" && ok "too small for persistence" || bad "too small: $out"
cmp -s <(head -c 1M "$T/img") <(head -c 1M /dev/zero) && ok "nothing written when too small" || bad "image touched"
mkiso "$T/other.iso" 80 ARTIX_LIVE_2026
truncate -s 2G "$T/img"
out=$(run_helper "$T/other.iso" "$T/img" 1) || true
grep -q '^ERR this is not a GoonR OS ISO' <<<"$out" && ok "non-GoonR ISO refused" || bad "label: $out"
mkiso "$T/slot.iso" 80 GOONROS_X slot3
out=$(run_helper "$T/slot.iso" "$T/img" 1) || true
grep -q '^ERR MBR partition 3' <<<"$out" && ok "ISO with slot 3 used refused" || bad "slot3: $out"
out=$( { printf 'iso=%s\ndevice=%s\npersist=1\nautologin=1\nuser=Bad;rm\nhash=%s\nid=%s\ntest_file=1\ngo\n' "$T/a.iso" "$T/img" "$HASH" "$ID"; } | "$HELPER") || true
grep -q '^ERR invalid user name' <<<"$out" && ok "bad user name refused" || bad "user: $out"
out=$( { printf 'iso=%s\ndevice=%s\npersist=1\nautologin=1\nuser=leon\nhash=$1$x$y\nid=%s\ntest_file=1\ngo\n' "$T/a.iso" "$T/img" "$ID"; } | "$HELPER") || true
grep -q '^ERR invalid password hash' <<<"$out" && ok "bad hash refused" || bad "hash: $out"
out=$( { printf 'iso=%s\ndevice=%s\nexpect_size=123\npersist=1\nautologin=1\nuser=leon\nhash=%s\nid=%s\ntest_file=1\ngo\n' "$T/a.iso" "$T/img" "$HASH" "$ID"; } | "$HELPER") || true
grep -q "^ERR the stick's size changed" <<<"$out" && ok "size mismatch refused" || bad "size: $out"
out=$( { printf 'device=/dev/sda\nbogus=1\ngo\n'; } | "$HELPER") || true
grep -q '^ERR bad request field' <<<"$out" && ok "unknown field refused" || bad "field: $out"
out=$( { printf 'iso=%s\ndevice=/dev/sda\npersist=1\nautologin=1\nuser=leon\nhash=%s\nid=%s\ngo\n' "$T/a.iso" "$HASH" "$ID"; } | "$HELPER") || true
grep -q '^ERR ' <<<"$out" && ! grep -qx OK <<<"$out" && ok "real disk refused without root: $(grep '^ERR' <<<"$out" | head -1)" || bad "real disk: $out"

echo "== cancel"
truncate -s 0 "$T/img"; truncate -s 2G "$T/img"
out=$(python3 - "$HELPER" "$T/a.iso" "$T/img" "$HASH" "$ID" <<'PY'
import subprocess, sys, os
helper, iso, img, h, i = sys.argv[1:]
p = subprocess.Popen([helper], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
p.stdin.write(f"iso={iso}\ndevice={img}\npersist=1\nautologin=1\nuser=leon\nhash={h}\nid={i}\ntest_file=1\ngo\n")
p.stdin.flush()
lines = []
for line in p.stdout:
    lines.append(line.strip())
    if line.startswith("P 2 "):
        p.stdin.write("cancel\n"); p.stdin.flush()
p.wait()
print(lines[-1])
PY
)
[ "$out" = "ERR cancelled" ] && ok "cancel stops the job" || bad "cancel: $out"
python3 -c "import sys; d=open(sys.argv[1],'rb').read(512); sys.exit(0 if d[510:512]!=b'\x55\xaa' else 1)" "$T/img" &&
    ok "cancelled stick has no bootable MBR" || bad "cancelled stick still has an MBR"

echo "== goonr-liveuser rejects tampered blocks"
good=$(cat "$T/img.cfg" 2>/dev/null | tr -d '\000' || true)
tamper() { printf '%s' "$1" > "$T/t.cfg"; ! bash "$LIVEUSER" --check "$T/t.cfg" >/dev/null 2>&1; }
base="GOONR-LIVECFG 1
id=$ID
user=leon
hash=$HASH
autologin=1
persist=setup
persist_part=3
"
tamper "${base}" && ok "no end marker" || bad "no end marker accepted"
tamper "${base/user=leon/user=x\$(reboot)}end
" && ok "shell injection in user" || bad "injection accepted"
tamper "${base/hash=$HASH/hash=\$6\$x\$short}end
" && ok "short hash" || bad "short hash accepted"
tamper "${base/persist_part=3/persist_part=9}end
" && ok "bad partition number" || bad "bad partition accepted"
tamper "GOONR-LIVECFG 2
${base#*$'\n'}end
" && ok "wrong magic" || bad "wrong magic accepted"
printf '%send\n' "$base" > "$T/t.cfg"; bash "$LIVEUSER" --check "$T/t.cfg" >/dev/null && ok "control block accepted" || bad "control rejected"

if [ -n "${REAL_ISO:-}" ]; then
    echo "== real ISO: $REAL_ISO"
    truncate -s 0 "$T/img"; truncate -s 8G "$T/img"
    out=$(run_helper "$REAL_ISO" "$T/img" 1) || true
    grep -qx OK <<<"$out" && ok "helper OK" || bad "helper: $(tail -n2 <<<"$out")"
    if r=$(check_layout "$REAL_ISO" "$T/img" 1); then ok "layout"; else bad "layout: $r"; fi
    sfdisk -d "$T/img" | sed 's/^/     /'
    if [ -n "${KEEP_IMAGE:-}" ]; then cp --sparse=always "$T/img" "$KEEP_IMAGE"; echo "  kept image at $KEEP_IMAGE"; fi
fi

echo "== front end start-up hooks"
rc=0; out=$(env -u DISPLAY -u WAYLAND_DISPLAY "$B/goonr-installer" --probe 2>&1) || rc=$?
[ "$rc" = 0 ] && [ "$out" = "GOONR-PROBE OK" ] && ok "--probe works without a display" || bad "--probe: rc=$rc $out"

if [ -n "${GUI:-}" ]; then
    echo "== GTK front end (autorun against a test image)"
    truncate -s 0 "$T/img"; truncate -s 2G "$T/img"
    out=$(GOONR_INSTALLER_TEST_TARGET="$T/img" GOONR_INSTALLER_AUTORUN=1 GOONR_TEST_ISO="$T/a.iso" \
          GOONR_TEST_USER=tester GOONR_TEST_PASSWORD='secret pass' GOONR_TEST_AUTOLOGIN=0 GOONR_TEST_PERSIST=1 \
          timeout 120 "$B/goonr-installer" 2>&1) || true
    grep -q '^AUTORUN OK' <<<"$out" && ok "GUI flashed the image" || bad "GUI: $out"
    if r=$(check_layout "$T/a.iso" "$T/img" 1); then ok "GUI layout"; else bad "GUI layout: $r"; fi
    c=$(bash "$LIVEUSER" --check "$T/img.cfg") || true
    h=$(sed -n 's/^hash=//p' <<<"$c"); salt=$(cut -d'$' -f3 <<<"$h")
    grep -qx 'user=tester' <<<"$c" && grep -qx 'autologin=0' <<<"$c" && ok "GUI wrote user/autologin" || bad "GUI cfg: $c"
    [ "$h" = "$(openssl passwd -6 -salt "$salt" 'secret pass')" ] && ok "GUI hash is the password's" || bad "GUI hash $h"

    gui_run() { # gui_run VAR=VALUE... PROGRAM: autorun against a fresh image, prints output
        truncate -s 0 "$T/img"; truncate -s 2G "$T/img"
        env GOONR_INSTALLER_TEST_TARGET="$T/img" GOONR_INSTALLER_AUTORUN=1 GOONR_TEST_ISO="$T/a.iso" \
            GOONR_TEST_USER=tester GOONR_TEST_PASSWORD='secret pass' "$@" 2>&1 || true
    }
    # bwrap stays: some hosts' GTK loads icons through it.
    mkdir -p "$T/path"; ln -sf "$(command -v bwrap || echo /nonexistent)" "$T/path/bwrap"
    out=$(gui_run GOONR_TEST_ELEVATE=1 PATH="$T/path" /usr/bin/timeout 60 "$PWD/$B/goonr-installer")
    grep -q 'Neither pkexec nor sudo is installed' <<<"$out" && ok "missing pkexec and sudo is explained" || bad "no elevation: $out"
    python3 -c "import sys; sys.exit(any(open(sys.argv[1],'rb').read(1<<20)))" "$T/img" &&
        ok "nothing written without elevation" || bad "image written without elevation"
    # Under the AppImage's bundled loader /proc/self/exe is the loader, not us.
    mkdir -p "$T/elsewhere"; cp "$B/goonr-installer" "$T/elsewhere/"
    out=$(gui_run GOONR_INSTALLER_BIN="$PWD/$B/goonr-installer" timeout 120 "$T/elsewhere/goonr-installer")
    grep -q '^AUTORUN OK' <<<"$out" && ok "GOONR_INSTALLER_BIN locates the helper" || bad "GOONR_INSTALLER_BIN: $out"
fi

echo
echo "passed: $PASS  failed: $FAIL"
[ "$FAIL" = 0 ]
