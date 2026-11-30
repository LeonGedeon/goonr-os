#!/usr/bin/env python3
"""Append a directory as a zlib payload to the sfx stub (see src/sfx_stub.c).

    make-sfx.py STUB.exe BUNDLE_DIR OUT.exe
"""
import os
import struct
import sys
import zlib


def main():
    stub, bundle, out = sys.argv[1:4]
    files = []
    for dirpath, dirnames, filenames in os.walk(bundle):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, bundle).replace(os.sep, "/")
            if ".." in rel or ":" in rel:
                sys.exit("bad path " + rel)
            files.append((rel, full))

    tmp = out + ".part"
    with open(tmp, "wb") as o:
        o.write(open(stub, "rb").read())
        index = bytearray()
        for rel, full in files:
            data = open(full, "rb").read()
            packed = zlib.compress(data, 9)
            off = o.tell()
            o.write(packed)
            r = rel.encode("utf-8")
            index += struct.pack("<H", len(r)) + r + struct.pack("<QQQ", off, len(packed), len(data))
        idx_off = o.tell()
        o.write(index)
        o.write(struct.pack("<QQI", idx_off, len(index), len(files)) + b"GOONRSFX1")
    os.replace(tmp, out)
    print("%s: %d files, %.1f MiB" % (out, len(files), os.path.getsize(out) / 1048576))


if __name__ == "__main__":
    main()
