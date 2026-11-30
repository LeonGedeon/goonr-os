#!/bin/bash
# Cross-builds the Windows installer on Linux:
#   dist/GoonR-OS-Installer.exe   single self-extracting, elevated .exe
#
# Toolchain: llvm-mingw (UCRT) + the MSYS2 UCRT64 GTK 3 runtime, both kept in
# ~/.cache/goonr-installer (override with GOONR_BUILD_CACHE).  Needs: curl,
# zstd, bsdtar, python3, glib-compile-resources, glib-compile-schemas,
# gtk-update-icon-cache, and wine (only to generate the pixbuf loader cache).
set -euo pipefail
cd "$(dirname "$0")"
ROOT=$PWD

CACHE=${GOONR_BUILD_CACHE:-$HOME/.cache/goonr-installer}
LLVM_VER=20261117
LLVM=$CACHE/llvm-mingw-${LLVM_VER}-ucrt-ubuntu-22.04-x86_64
SYS=$CACHE/msys2-ucrt64
U=$SYS/ucrt64
W=$ROOT/build/win
B=$W/bundle
mkdir -p "$CACHE" dist

if [[ ! -x $LLVM/bin/x86_64-w64-mingw32-clang ]]; then
    echo "==> Fetching llvm-mingw $LLVM_VER"
    tarball=llvm-mingw-${LLVM_VER}-ucrt-ubuntu-22.04-x86_64.tar.xz
    curl -fL --retry 3 -o "$CACHE/$tarball" \
        "https://github.com/mstorsjo/llvm-mingw/releases/download/${LLVM_VER}/${tarball}"
    tar -xf "$CACHE/$tarball" -C "$CACHE"
    rm -f "$CACHE/$tarball"
fi
CC=$LLVM/bin/x86_64-w64-mingw32-clang
WINDRES=$LLVM/bin/x86_64-w64-mingw32-windres
OBJDUMP=$LLVM/bin/llvm-objdump

echo "==> MSYS2 UCRT64 runtime"
python3 -I tools/msys2-fetch.py "$SYS" gtk3 adwaita-icon-theme zlib

PKGCONF=(env PKG_CONFIG_LIBDIR="$U/lib/pkgconfig" PKG_CONFIG_SYSROOT_DIR="$SYS" PKG_CONFIG_PATH= pkg-config)
GTK_FLAGS=$("${PKGCONF[@]}" --cflags --libs gtk+-3.0)

rm -rf "$W"
mkdir -p "$B/bin" "$B/etc/gtk-3.0" "$B/share/glib-2.0/schemas" "$B/share/icons" \
         "$B/lib/gdk-pixbuf-2.0/2.10.0/loaders"

echo "==> Compiling"
glib-compile-resources --sourcedir=data --generate-source --target="$W/resources.c" data/goonr-installer.gresource.xml
(cd data/win && "$WINDRES" app.rc -O coff -o "$W/app.res.o")
CFLAGS=(-O2 -std=c11 -Wall -Wextra -Werror -Wno-unused-parameter -D_WIN32_WINNT=0x0A00 -DWINVER=0x0A00)
# shellcheck disable=SC2086
"$CC" "${CFLAGS[@]}" -mwindows -o "$B/bin/goonr-installer.exe" \
    src/main.c src/flashcore.c src/bdev_win.c src/win_disk.c src/crypt_sha512.c \
    src/devices_common.c src/devices_win.c "$W/resources.c" "$W/app.res.o" \
    $GTK_FLAGS -lbcrypt
"$CC" "${CFLAGS[@]}" -municode -mwindows -static -o "$W/sfx-stub.exe" \
    src/sfx_stub.c "$W/app.res.o" -I"$U/include" "$U/lib/libz.a"

echo "==> Collecting DLLs"
cp "$U"/lib/gdk-pixbuf-2.0/2.10.0/loaders/{libpixbufloader-png.dll,pixbufloader_svg.dll,libpixbufloader-ico.dll} \
   "$B/lib/gdk-pixbuf-2.0/2.10.0/loaders/"
python3 -I - "$OBJDUMP" "$U/bin" "$B/bin" "$B/bin/goonr-installer.exe" "$B"/lib/gdk-pixbuf-2.0/2.10.0/loaders/*.dll <<'PY'
import os, shutil, subprocess, sys
objdump, src, dst, *roots = sys.argv[1:]
avail = {f.lower(): f for f in os.listdir(src) if f.lower().endswith(".dll")}
seen, todo = set(), list(roots)
while todo:
    f = todo.pop()
    out = subprocess.run([objdump, "-p", f], check=True, capture_output=True, text=True).stdout
    for line in out.splitlines():
        line = line.strip()
        if not line.startswith("DLL Name:"):
            continue
        dll = line.split(":", 1)[1].strip().lower()
        if dll in seen or dll not in avail:
            continue          # system DLL (kernel32, ucrt api sets, ...)
        seen.add(dll)
        target = os.path.join(dst, avail[dll])
        shutil.copy2(os.path.join(src, avail[dll]), target)
        todo.append(target)
print("  %d runtime DLLs" % len(seen))
PY
# The stub must not need anything but Windows itself.
if "$OBJDUMP" -p "$W/sfx-stub.exe" | grep 'DLL Name' | grep -viE 'kernel32|user32|shell32|api-ms-win|advapi32|ucrtbase|msvcrt'; then
    echo "ERROR: sfx stub has unexpected DLL dependencies" >&2
    exit 1
fi

echo "==> GTK data"
glib-compile-schemas --targetdir="$B/share/glib-2.0/schemas" "$U/share/glib-2.0/schemas"
for t in Adwaita AdwaitaLegacy hicolor; do
    cp -r "$U/share/icons/$t" "$B/share/icons/"
    gtk-update-icon-cache -q -f -t "$B/share/icons/$t"
done
cp -r "$U/etc/fonts" "$B/etc/"     # pango's fontconfig backend, see main.c
cat > "$B/etc/gtk-3.0/settings.ini" <<'EOF'
[Settings]
gtk-theme-name=Adwaita
gtk-icon-theme-name=Adwaita
gtk-application-prefer-dark-theme=1
gtk-font-name=Segoe UI 10
EOF

# gdk-pixbuf resolves relative loader paths against the installation root,
# so the cache is generated once (under wine) and made relative.
echo "==> Pixbuf loader cache"
export WINEPREFIX=$CACHE/wineprefix WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml="
cp "$U/bin/gdk-pixbuf-query-loaders.exe" "$B/bin/"
(cd "$B/bin" && wine ./gdk-pixbuf-query-loaders.exe ../lib/gdk-pixbuf-2.0/2.10.0/loaders/*.dll) \
    2>/dev/null | tr -d '\r' > "$W/loaders.raw"
rm -f "$B/bin/gdk-pixbuf-query-loaders.exe"
python3 -I - "$W/loaders.raw" "$B/lib/gdk-pixbuf-2.0/2.10.0/loaders.cache" <<'PY'
import re, sys
raw, out = sys.argv[1], sys.argv[2]
lines, n = [], 0
for line in open(raw).read().splitlines():
    # Module lines are the only ones ending in .dll"; keep just the file name.
    m = re.match(r'^"(.*[\\/])?([^\\/"]+\.dll)"$', line)
    if m:
        line = '"lib\\\\gdk-pixbuf-2.0\\\\2.10.0\\\\loaders\\\\%s"' % m.group(2)
        n += 1
    lines.append(line)
text = "\n".join(lines) + "\n"
if n != 3 or '"png"' not in text or '"svg"' not in text:
    sys.exit("loader cache looks wrong:\n" + open(raw).read())
open(out, "w").write(text)
PY

echo "==> Packing"
python3 -I tools/make-sfx.py "$W/sfx-stub.exe" "$B" dist/GoonR-OS-Installer.exe
sha256sum dist/GoonR-OS-Installer.exe
