#!/usr/bin/env python3
"""Download MSYS2 UCRT64 packages (and their dependency closure) into a sysroot.

    msys2-fetch.py SYSROOT_DIR PACKAGE...

Packages are verified against the SHA-256 sums in the repository database
(fetched over HTTPS) and unpacked with bsdtar.  Only the Windows GTK runtime
and headers are needed to cross-compile and bundle the .exe; nothing is run.
"""
import hashlib
import os
import subprocess
import sys
import tarfile
import io
import urllib.request

REPO = "https://repo.msys2.org/mingw/ucrt64/"
PREFIX = "mingw-w64-ucrt-x86_64-"


def fetch(url, dest):
    tmp = dest + ".part"
    with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as f:
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)
    os.replace(tmp, dest)


def load_db(cache):
    db = os.path.join(cache, "ucrt64.db")
    if not os.path.exists(db):
        fetch(REPO + "ucrt64.db", db)
    raw = subprocess.run(["zstd", "-dc", db], check=True, capture_output=True).stdout
    pkgs, provides = {}, {}
    with tarfile.open(fileobj=io.BytesIO(raw)) as t:
        for m in t.getmembers():
            if not m.name.endswith("/desc"):
                continue
            fields, key = {}, None
            for line in t.extractfile(m).read().decode().splitlines():
                if line.startswith("%") and line.endswith("%"):
                    key = line.strip("%")
                    fields[key] = []
                elif line and key:
                    fields[key].append(line)
            name = fields["NAME"][0]
            pkgs[name] = fields
            for p in fields.get("PROVIDES", []):
                provides.setdefault(p.split("=")[0].split(">")[0].split("<")[0], name)
    return pkgs, provides


def dep_name(d):
    for op in (">=", "<=", "=", ">", "<"):
        d = d.split(op)[0]
    return d


def main():
    sysroot, wanted = sys.argv[1], sys.argv[2:]
    cache = os.path.join(os.path.dirname(os.path.abspath(sysroot)), "msys2-pkgs")
    os.makedirs(cache, exist_ok=True)
    os.makedirs(sysroot, exist_ok=True)
    pkgs, provides = load_db(os.path.dirname(cache))

    todo, seen = [PREFIX + w if not w.startswith(PREFIX) else w for w in wanted], []
    while todo:
        n = dep_name(todo.pop())
        if n not in pkgs:
            n = provides.get(n, n)
        if n in seen:
            continue
        if n not in pkgs:
            sys.exit("package not found in the repository: " + n)
        seen.append(n)
        todo.extend(pkgs[n].get("DEPENDS", []))

    stamp_dir = os.path.join(sysroot, ".installed")
    os.makedirs(stamp_dir, exist_ok=True)
    for n in sorted(seen):
        p = pkgs[n]
        fn, sha = p["FILENAME"][0], p["SHA256SUM"][0]
        stamp = os.path.join(stamp_dir, fn)
        if os.path.exists(stamp):
            continue
        dest = os.path.join(cache, fn)
        if not os.path.exists(dest) or hashlib.sha256(open(dest, "rb").read()).hexdigest() != sha:
            print("fetch", fn, flush=True)
            fetch(REPO + fn, dest)
        got = hashlib.sha256(open(dest, "rb").read()).hexdigest()
        if got != sha:
            os.unlink(dest)
            sys.exit("checksum mismatch for %s" % fn)
        subprocess.run(["bsdtar", "-xf", dest, "-C", sysroot, "--exclude", ".BUILDINFO", "--exclude",
                        ".MTREE", "--exclude", ".PKGINFO", "--exclude", ".INSTALL"], check=True)
        open(stamp, "w").close()
    print("%d packages in %s" % (len(seen), sysroot))


if __name__ == "__main__":
    main()
