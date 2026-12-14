# Shared by test-installer.sh and test-appimage.sh (sourced, bash).
PASS=0 FAIL=0
ok()   { PASS=$((PASS + 1)); echo "  ok: $*"; }
bad()  { FAIL=$((FAIL + 1)); echo "  FAIL: $*"; }
LIVEUSER=../iso-profiles/xfce/root-overlay/usr/local/bin/goonr-liveuser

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

check_gui_image() { # check_gui_image ISO IMAGE: what the autorun below must have written
    local r c h salt
    if r=$(check_layout "$1" "$2" 1); then ok "GUI layout"; else bad "GUI layout: $r"; fi
    c=$(bash "$LIVEUSER" --check "$2.cfg") || true
    h=$(sed -n 's/^hash=//p' <<<"$c"); salt=$(cut -d'$' -f3 <<<"$h")
    grep -qx 'user=tester' <<<"$c" && grep -qx 'autologin=0' <<<"$c" && ok "GUI wrote user/autologin" || bad "GUI cfg: $c"
    [ "$h" = "$(openssl passwd -6 -salt "$salt" 'secret pass')" ] && ok "GUI hash is the password's" || bad "GUI hash $h"
}
