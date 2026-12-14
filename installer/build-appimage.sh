#!/bin/bash
# Builds dist/GoonR-OS-Installer-$ARCH.AppImage (ARCH=x86_64 or aarch64).
#
# By default the build runs in an ubuntu:22.04 container (docker).  The
# AppImage uses the host's glibc when that is >= 2.35 and otherwise (musl,
# older glibc) the copy bundled in usr/lib/compat; see data/AppRun.
# NATIVE=1 builds on the host instead (needs gtk3 headers, same CPU type).
set -euo pipefail
cd "$(dirname "$0")"
ROOT=$PWD
CACHE=${GOONR_BUILD_CACHE:-$HOME/.cache/goonr-installer}
export ARCH=${ARCH:-x86_64}
case $ARCH in
    x86_64)  PLATFORM=linux/amd64 ;;
    aarch64) PLATFORM=linux/arm64 ;;
    *) echo "ERROR: ARCH must be x86_64 or aarch64, not $ARCH" >&2; exit 1 ;;
esac
OUT=dist/GoonR-OS-Installer-$ARCH.AppImage
mkdir -p "$CACHE" dist

LINUXDEPLOY_URL=https://github.com/linuxdeploy/linuxdeploy/releases/download/1-alpha-20251107-1/linuxdeploy-$ARCH.AppImage
APPIMAGETOOL_URL=https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-$ARCH.AppImage
for t in linuxdeploy appimagetool; do
    f=$CACHE/$t-$ARCH.AppImage
    if [[ ! -x $f ]]; then
        url_var=${t^^}_URL
        curl -fL --retry 3 -o "$f.part" "${!url_var}"
        # QEMU user emulation refuses ELF files with the AppImage marker in bytes 8-10.
        printf '\0\0\0' | dd of="$f.part" bs=1 seek=8 conv=notrunc status=none
        chmod +x "$f.part"
        mv "$f.part" "$f"
    fi
done

if [[ -z ${IN_CONTAINER:-} && -z ${NATIVE:-} ]]; then
    if ! docker run --rm --platform "$PLATFORM" ubuntu:22.04 true; then
        echo "ERROR: cannot run $PLATFORM containers here.  For another CPU type, enable emulation first:" >&2
        echo "  docker run --privileged --rm tonistiigi/binfmt --install ${PLATFORM#linux/}" >&2
        exit 1
    fi
    IMAGE=goonr-installer-build:$ARCH
    echo "==> Preparing $IMAGE (ubuntu:22.04, $PLATFORM; slow the first time)"
    docker build --platform "$PLATFORM" -t "$IMAGE" - <<'EOF'
FROM ubuntu:24.04 AS glibc
RUN mkdir /opt/glibc && cd /usr/lib/*-linux-gnu && cp -L ld-linux-*.so.* /opt/glibc/ld.so && \
    cp -L libc.so.6 libm.so.6 libpthread.so.0 libdl.so.2 librt.so.1 libutil.so.1 libanl.so.1 \
        libresolv.so.2 libnss_files.so.2 libnss_dns.so.2 libnss_compat.so.2 /opt/glibc/ && \
    cp -r /usr/lib/locale/C.utf8 /opt/glibc/
FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive PKGSYSTEM_ENABLE_FSYNC=0
RUN echo force-unsafe-io > /etc/dpkg/dpkg.cfg.d/unsafe-io && apt-get update -qq && \
    apt-get install -y -qq --no-install-recommends build-essential pkg-config libgtk-3-dev \
        librsvg2-common libglib2.0-bin adwaita-icon-theme gtk-update-icon-cache file \
        ca-certificates curl squashfs-tools zsync >/dev/null || \
    dpkg --configure -a || dpkg --configure -a   # ldconfig can crash under QEMU
COPY --from=glibc /opt/glibc /opt/glibc
EOF
    echo "==> Building"
    docker run --rm --platform "$PLATFORM" --user "$(id -u):$(id -g)" \
        -e IN_CONTAINER=1 -e ARCH="$ARCH" -e HOME=/tmp \
        -v "$ROOT:/src" -v "$CACHE:/cache" -e GOONR_BUILD_CACHE=/cache \
        "$IMAGE" /src/build-appimage.sh
    sha256sum "$OUT"
    exit 0
fi

export APPIMAGE_EXTRACT_AND_RUN=1
B=$ROOT/build/appimage-$ARCH
A=$B/AppDir
rm -rf "$B"
mkdir -p "$A/usr/bin" "$A/usr/share/applications" "$A/usr/share/icons/hicolor/256x256/apps" \
         "$A/usr/share/glib-2.0/schemas" "$A/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders" "$A/usr/share/icons"

echo "==> Compiling"
make -s B="build/appimage-$ARCH/obj" all
cp "$B/obj/goonr-installer" "$B/obj/goonr-flash-helper" "$A/usr/bin/"
cp data/goonr-installer.desktop "$A/usr/share/applications/"
cp data/goonr-installer.png "$A/usr/share/icons/hicolor/256x256/apps/"
# The helper is run by pkexec/sudo with a clean environment: it must be static.
if ! file "$A/usr/bin/goonr-flash-helper" | grep -q 'statically linked'; then
    echo "ERROR: goonr-flash-helper is not static" >&2; exit 1
fi

echo "==> GTK runtime data"
MULTI=$(gcc -print-multiarch 2>/dev/null || true)
PIXDIR=$(pkg-config --variable=gdk_pixbuf_moduledir gdk-pixbuf-2.0)
QUERY=$(pkg-config --variable=gdk_pixbuf_query_loaders gdk-pixbuf-2.0 2>/dev/null || true)
[[ -x $QUERY ]] || QUERY=$(ls /usr/lib/${MULTI:+$MULTI/}gdk-pixbuf-2.0/gdk-pixbuf-query-loaders /usr/bin/gdk-pixbuf-query-loaders 2>/dev/null | head -1)
loaders=()
for l in png svg jpeg ico; do
    f=$(ls "$PIXDIR"/libpixbufloader-$l.so "$PIXDIR"/libpixbufloader_$l.so 2>/dev/null | head -1 || true)
    [[ -n $f ]] && { cp "$f" "$A/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/"; loaders+=("$f"); }
done
(( ${#loaders[@]} >= 2 )) || { echo "ERROR: pixbuf loaders not found in $PIXDIR" >&2; exit 1; }
# Cache with a placeholder prefix; AppRun substitutes the mount point.
GDK_PIXBUF_MODULEDIR=$A/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders "$QUERY" \
    | sed "s|$A|@APPDIR@|g" > "$A/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders.cache.in"
grep -q '@APPDIR@' "$A/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders.cache.in" || { echo "ERROR: bad loader cache" >&2; exit 1; }

cp /usr/share/glib-2.0/schemas/org.gtk.Settings.*.gschema.xml "$A/usr/share/glib-2.0/schemas/"
glib-compile-schemas "$A/usr/share/glib-2.0/schemas"
# gdk-pixbuf recognizes images through the MIME database; small systems have none.
mkdir -p "$A/usr/share/mime"
cp /usr/share/mime/mime.cache "$A/usr/share/mime/"
for t in Adwaita hicolor; do
    [[ -d /usr/share/icons/$t ]] && cp -r "/usr/share/icons/$t" "$A/usr/share/icons/"
done
cp data/goonr-installer.png "$A/usr/share/icons/hicolor/256x256/apps/"
for t in Adwaita hicolor; do gtk-update-icon-cache -q -f -t "$A/usr/share/icons/$t" || true; done

cp data/AppRun "$A/AppRun"
chmod 755 "$A/AppRun"

echo "==> Bundling libraries"
ld_args=()
for f in "$A"/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/*.so; do ld_args+=(--deploy-deps-only "$f"); done
"$CACHE/linuxdeploy-$ARCH.AppImage" --appdir "$A" \
    -e "$A/usr/bin/goonr-installer" \
    -d "$A/usr/share/applications/goonr-installer.desktop" \
    -i "$A/usr/share/icons/hicolor/256x256/apps/goonr-installer.png" \
    "${ld_args[@]}" >/dev/null
# linuxdeploy may have replaced AppRun with a symlink; keep ours.
[[ -L $A/AppRun ]] && { echo "ERROR: AppRun was replaced" >&2; exit 1; }

echo "==> Bundling the fallback glibc"
# linuxdeploy leaves glibc and a few libraries (X11, fontconfig, ...) to the
# host.  Collect those, and what they need in turn, for hosts without them.
C=$A/usr/lib/compat
mkdir -p "$C/locale"
needed() { readelf -d "$1" 2>/dev/null | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p'; }
# ldconfig crashes now and then under QEMU user emulation: ask once, retry.
libs=
for _ in 1 2 3 4 5 6 7 8 9 10; do libs=$(ldconfig -p) && break; libs=; done
[[ -n $libs ]] || { echo "ERROR: ldconfig -p failed" >&2; exit 1; }
lib_path() { awk -v so="$1" '$1 == so && !n++ { print $NF }' <<<"$libs"; }
# glibc itself first, complete, so that a copy from the host never mixes in.
# The container has a newer one in /opt/glibc: before 2.36, programs started
# through ld.so on aarch64 lose getauxval() and GLib aborts (glibc bug 23293).
if [[ -d /opt/glibc ]]; then
    cp /opt/glibc/*.so* "$C/"
    cp -r /opt/glibc/C.utf8 "$C/locale/"
else
    cp -L "$(readelf -l "$A/usr/bin/goonr-installer" | sed -n 's/.*interpreter: \(.*\)\]/\1/p')" "$C/ld.so"
    libc_dir=$(dirname "$(lib_path libc.so.6)")
    for so in libc.so.6 libm.so.6 libpthread.so.0 libdl.so.2 librt.so.1 libutil.so.1 libanl.so.1 \
              libresolv.so.2 libnss_files.so.2 libnss_dns.so.2 libnss_compat.so.2; do
        cp -L "$libc_dir/$so" "$C/$so"
    done
    cp -r /usr/lib/locale/C.utf8 "$C/locale/"
fi
chmod 755 "$C/ld.so"
mapfile -t queue < <(find "$A/usr/bin" "$A/usr/lib" -type f)
while (( ${#queue[@]} )); do
    f=${queue[0]}; queue=("${queue[@]:1}")
    while read -r so; do
        [[ $so == ld-linux-* || -e $A/usr/lib/$so || -e $C/$so ]] && continue
        src=$(lib_path "$so")
        [[ -n $src ]] || { echo "ERROR: $so (needed by $f) not found" >&2; exit 1; }
        cp -L "$src" "$C/$so"
        queue+=("$C/$so")
    done < <(needed "$f")
done
tools/check-appdir.sh "$A"
echo "    $(ls "$C"/*.so* | wc -l) files, $(du -sh "$C" | cut -f1)"

echo "==> Packing"
"$CACHE/appimagetool-$ARCH.AppImage" --no-appstream "$A" "$OUT" >/dev/null
ls -la "$OUT"
