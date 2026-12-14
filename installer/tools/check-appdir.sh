#!/bin/bash
# check-appdir.sh APPDIR: every library the program and the pixbuf loaders need
# must come from the AppDir when they run under its bundled loader.
set -euo pipefail
A=$(readlink -f "$1")
C=$A/usr/lib/compat
[[ -x $C/ld.so ]] || { echo "ERROR: $C/ld.so is missing" >&2; exit 1; }
bad=0
for f in "$A/usr/bin/goonr-installer" "$A"/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/*.so; do
    list=$("$C/ld.so" --library-path "$C:$A/usr/lib" --list "$f" 2>&1) || { echo "$f: $list" >&2; bad=1; continue; }
    # The vdso has no file (QEMU: not even a name), and the loader shows up under its own name.
    outside=$(grep -v -e 'linux-vdso' -e '^[[:space:]]*(0x' -e 'ld-linux-' -e "^[[:space:]]*$C/ld.so (" <<<"$list" | grep -vF "=> $A/" || true)
    [[ -z $outside ]] || { printf '%s needs libraries from outside the AppDir:\n%s\n' "$f" "$outside" >&2; bad=1; }
done
out=$("$C/ld.so" --library-path "$C:$A/usr/lib" "$A/usr/bin/goonr-installer" --probe 2>&1) || true
[[ $out == "GOONR-PROBE OK" ]] || { echo "the fallback does not start: $out" >&2; bad=1; }
exit $bad
