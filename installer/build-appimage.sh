#!/bin/bash
# Builds dist/GoonR-OS-Installer-x86_64.AppImage.
#
# By default the build runs in an ubuntu:22.04 container (docker), so the
# AppImage runs on any x86_64 distro with glibc >= 2.35, not only on the
# build host.  NATIVE=1 builds on the host instead (needs gtk3 headers).
set -euo pipefail
cd "$(dirname "$0")"
ROOT=$PWD
CACHE=${GOONR_BUILD_CACHE:-$HOME/.cache/goonr-installer}
mkdir -p "$CACHE" dist

LINUXDEPLOY_URL=https://github.com/linuxdeploy/linuxdeploy/releases/download/1-alpha-20251107-1/linuxdeploy-x86_64.AppImage
APPIMAGETOOL_URL=https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage
for t in linuxdeploy appimagetool; do
    f=$CACHE/$t-x86_64.AppImage
    if [[ ! -x $f ]]; then
        url_var=${t^^}_URL
        curl -fL --retry 3 -o "$f" "${!url_var}"
        chmod +x "$f"
    fi
done

if [[ -z ${IN_CONTAINER:-} && -z ${NATIVE:-} ]]; then
    echo "==> Building inside ubuntu:22.04"
    docker run --rm \
        -e IN_CONTAINER=1 -e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)" \
        -v "$ROOT:/src" -v "$CACHE:/cache" -e GOONR_BUILD_CACHE=/cache \
        ubuntu:22.04 bash -c '
            set -e
            export DEBIAN_FRONTEND=noninteractive
            apt-get update -qq
            apt-get install -y -qq --no-install-recommends build-essential pkg-config libgtk-3-dev \
                librsvg2-common libglib2.0-bin adwaita-icon-theme gtk-update-icon-cache file \
                ca-certificates curl squashfs-tools zsync >/dev/null
            cd /src && ./build-appimage.sh
            chown -R "$HOST_UID:$HOST_GID" /src/build /src/dist'
    sha256sum dist/GoonR-OS-Installer-x86_64.AppImage
    exit 0
fi

export APPIMAGE_EXTRACT_AND_RUN=1
B=$ROOT/build/appimage
A=$B/AppDir
rm -rf "$B"
mkdir -p "$A/usr/bin" "$A/usr/share/applications" "$A/usr/share/icons/hicolor/256x256/apps" \
         "$A/usr/share/glib-2.0/schemas" "$A/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders" "$A/usr/share/icons"

echo "==> Compiling"
rm -f build/goonr-installer build/goonr-flash-helper build/resources.c
make -s all
cp build/goonr-installer build/goonr-flash-helper "$A/usr/bin/"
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
for t in Adwaita hicolor; do
    [[ -d /usr/share/icons/$t ]] && cp -r "/usr/share/icons/$t" "$A/usr/share/icons/"
done
cp data/goonr-installer.png "$A/usr/share/icons/hicolor/256x256/apps/"
for t in Adwaita hicolor; do gtk-update-icon-cache -q -f -t "$A/usr/share/icons/$t" || true; done

cat > "$A/AppRun" <<'EOF'
#!/bin/sh
# GoonR OS Installer AppRun: bundled GTK 3 runtime, host fonts and display.
HERE="$(dirname "$(readlink -f "$0")")"
export LD_LIBRARY_PATH="$HERE/usr/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export XDG_DATA_DIRS="$HERE/usr/share:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"
export GSETTINGS_SCHEMA_DIR="$HERE/usr/share/glib-2.0/schemas"
export GDK_PIXBUF_MODULEDIR="$HERE/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders"
cache_dir="${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}"
GDK_PIXBUF_MODULE_FILE="$(mktemp "$cache_dir/goonr-installer-pixbuf.XXXXXX")" || exit 1
sed "s|@APPDIR@|$HERE|g" "$HERE/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders.cache.in" > "$GDK_PIXBUF_MODULE_FILE"
export GDK_PIXBUF_MODULE_FILE
# Host GTK themes/modules are built for the host's GTK, not the bundled one.
export GTK_THEME="${GOONR_GTK_THEME:-Adwaita:dark}"
unset GTK_MODULES GTK3_MODULES GTK_PATH GTK_EXE_PREFIX GTK_DATA_PREFIX
"$HERE/usr/bin/goonr-installer" "$@"
status=$?
rm -f "$GDK_PIXBUF_MODULE_FILE"
exit $status
EOF
chmod +x "$A/AppRun"

echo "==> Bundling libraries"
ld_args=()
for f in "$A"/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/*.so; do ld_args+=(--deploy-deps-only "$f"); done
"$CACHE/linuxdeploy-x86_64.AppImage" --appdir "$A" \
    -e "$A/usr/bin/goonr-installer" \
    -d "$A/usr/share/applications/goonr-installer.desktop" \
    -i "$A/usr/share/icons/hicolor/256x256/apps/goonr-installer.png" \
    "${ld_args[@]}" >/dev/null
# linuxdeploy may have replaced AppRun with a symlink; keep ours.
[[ -L $A/AppRun ]] && { echo "ERROR: AppRun was replaced" >&2; exit 1; }

echo "==> Packing"
ARCH=x86_64 "$CACHE/appimagetool-x86_64.AppImage" --no-appstream "$A" \
    dist/GoonR-OS-Installer-x86_64.AppImage >/dev/null
ls -la dist/GoonR-OS-Installer-x86_64.AppImage
