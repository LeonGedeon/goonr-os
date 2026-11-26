#!/usr/bin/env python3
"""Test the normal desktop poweroff on the LUKS persistence partition.

Builds a 3 GiB image from the ISO, appends and formats p3 (LUKS2
GOONROS_PERSIST + ext4), boots it as a disk with the real initramfs, enters the
persistence passphrase, then switches to the normal dinit boot path (serial
getty added at runtime, as in qemu-privacy-test.py -- the shipped image has no
ttyS0 getty).  After logging in it writes a marker, syncs and requests a clean
shutdown with ``poweroff`` (the same path the desktop "Shut down" takes).

Then the image is checked on the host: p3 is opened again and we report

  * ``needs_recovery`` / ``orphan_present`` from dumpe2fs,
  * whether the marker survived,
  * a read-only e2fsck after the journal replay.

A clean poweroff must leave the ext4 clean (no needs_recovery, no orphan) and
keep the marker.  A dirty result means the overlay's ext4 upper layer was still
mounted when dinit powered the machine off.

Needs root (loop devices, LUKS mapper).  Test passphrase: testpass123
(override with PASS=).  Set KEEP=1 to reuse an existing image.

Usage:
    sudo python3 privacy/tests/qemu-shutdown-test.py [ISO=/path/to.iso]
"""

import glob
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.dirname(os.path.dirname(HERE))
BASE = os.environ.get("BASE", "/var/tmp/opencode")
DATA = os.path.join(BASE, "shutdown-test")
ISO = os.environ.get("ISO")
PASS = os.environ.get("PASS", "testpass123")
KEY_FILE = os.path.join(BASE, "shutdown-test.key")
LOG = os.path.join(BASE, "shutdown-test.log")
IMG = os.path.join(DATA, "shutdown-test.img")
MARKER = "/root/shutdown-marker"
MAPPER = "goonros_persist_check"
IMAGE_SIZE_GIB = 3


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(2)


def find_iso():
    if ISO:
        return ISO
    found = glob.glob(os.path.join(WORKSPACE, "iso", "xfce",
                                   "goonros-xfce-dinit-*.iso"))
    if not found:
        fail("no ISO found under iso/xfce/; set ISO=...")
    return max(found, key=os.path.getmtime)


def iso_label(iso):
    if os.environ.get("ISO_LABEL"):
        return os.environ["ISO_LABEL"]
    out = subprocess.check_output(
        ["xorriso", "-indev", iso, "-pvd_info"], text=True,
        stderr=subprocess.DEVNULL)
    for line in out.splitlines():
        if line.startswith("Volume Id"):
            return line.split(":", 1)[1].strip()
    fail(f"cannot read the volume label of {iso}")


def prepare_boot_files(iso):
    os.makedirs(DATA, exist_ok=True)
    kernel = os.path.join(DATA, "kernel")
    initrd = os.path.join(DATA, "initrd.img")
    if (os.path.exists(kernel) and os.path.exists(initrd)
            and os.path.getmtime(initrd) >= os.path.getmtime(iso)):
        return kernel, initrd
    out = os.path.join(DATA, "isoboot")
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    for member in ("vmlinuz-x86_64", "intel-ucode.img", "amd-ucode.img",
                   "initramfs-x86_64.img"):
        subprocess.check_call([
            "xorriso", "-osirrox", "on", "-indev", iso,
            "-extract", "/boot/" + member, os.path.join(out, member),
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.copyfile(os.path.join(out, "vmlinuz-x86_64"), kernel)
    with open(initrd, "wb") as dst:
        for member in ("intel-ucode.img", "amd-ucode.img",
                       "initramfs-x86_64.img"):
            with open(os.path.join(out, member), "rb") as src:
                shutil.copyfileobj(src, dst)
    return kernel, initrd


def run(*cmd, **kw):
    print("+", " ".join(cmd))
    return subprocess.run(cmd, check=True, **kw)


def create_flash_image(iso):
    """Create the ISO image + appended LUKS p3 (recreated unless KEEP=1)."""
    os.makedirs(DATA, exist_ok=True)
    if os.path.exists(IMG):
        if os.environ.get("KEEP") == "1":
            print(f"Reusing existing image {IMG}")
            return
        os.unlink(IMG)

    with open(KEY_FILE, "wb") as f:
        f.write(PASS.encode())          # no trailing newline

    print(f"Creating {IMAGE_SIZE_GIB} GiB image with the ISO...")
    with open(IMG, "wb") as f:
        f.truncate(IMAGE_SIZE_GIB * 1024 ** 3)

    loop = subprocess.check_output(
        ["losetup", "-fP", "--show", IMG], text=True).strip()
    try:
        run("dd", f"if={iso}", f"of={loop}", "bs=4M", "conv=fsync",
            "status=none")
        run("partprobe", loop)
        time.sleep(1)

        iso_bytes = os.path.getsize(iso)
        start = ((iso_bytes + 1048575) // 1048576) * 2048
        print(f"Appending p3 at sector {start}")
        run("sfdisk", "--append", "--force", loop,
            input=f"start={start}, type=83\n", text=True)
        run("partprobe", loop)
        time.sleep(1)

        part = f"{loop}p3"
        for _ in range(20):
            if os.path.exists(part):
                break
            time.sleep(0.5)
        else:
            fail(f"{part} did not appear")

        # A stale LUKS header from an earlier, larger ISO can otherwise survive
        # in the plaintext tail of p3 (same precaution as flash-usb.sh).
        run("dd", "if=/dev/zero", f"of={part}", "bs=1M", "count=256",
            "conv=fsync", "status=none")
        print("Formatting LUKS2 container...")
        run("cryptsetup", "luksFormat", "--type", "luks2",
            "--label", "GOONROS_PERSIST",
            "--cipher", "aes-xts-plain64", "--key-size", "512",
            "--hash", "sha512", "--pbkdf", "argon2id",
            "--pbkdf-memory", "262144", "--iter-time", "2000",
            "--key-file", KEY_FILE, part)
        run("cryptsetup", "open", "--key-file", KEY_FILE, part,
            "goonros_persist_setup")
        try:
            run("mkfs.ext4", "-L", "GOONROS_FS", "-m", "1",
                "-E", "lazy_itable_init=0,lazy_journal_init=0",
                "/dev/mapper/goonros_persist_setup")
        finally:
            run("cryptsetup", "close", "goonros_persist_setup")
    finally:
        subprocess.call(["losetup", "-d", loop])


class VM:
    def __init__(self, kernel, initrd, label):
        cmdline = (f"label={label} overlay=livefs console=ttyS0,115200 "
                   f"loglevel=7 init=/bin/sh")
        self.qemu = [
            "qemu-system-x86_64", "-enable-kvm", "-cpu", "host",
            "-m", "3072", "-smp", "2", "-display", "none", "-vga", "std",
            "-monitor", "none", "-serial", "stdio", "-no-reboot",
            "-kernel", kernel, "-initrd", initrd, "-append", cmdline,
            "-drive", f"file={IMG},format=raw,if=virtio",
            "-boot", "c", "-nic", "user,model=virtio-net-pci",
        ]
        print("+", " ".join(self.qemu))
        self.p = subprocess.Popen(self.qemu, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, bufsize=0)
        self.buf = b""
        self.pos = 0
        self.log = open(LOG, "wb")
        self.n = 0

    def pump(self, t=0.3):
        r, _, _ = select.select([self.p.stdout], [], [], t)
        if not r:
            return False
        chunk = os.read(self.p.stdout.fileno(), 65536)
        if not chunk:
            return False
        sys.stdout.write(chunk.decode("utf-8", "replace"))
        sys.stdout.flush()
        self.log.write(chunk)
        self.log.flush()
        self.buf += chunk
        return True

    def wait(self, needle, timeout=300):
        n = needle.encode()
        deadline = time.time() + timeout
        while time.time() < deadline:
            idx = self.buf.find(n, self.pos)
            if idx >= 0:
                self.pos = idx + len(n)
                return
            if not self.pump() and self.p.poll() is not None:
                break
        raise RuntimeError("timeout waiting for %r (tail: %r)"
                           % (needle, self.buf[-500:]))

    def send(self, text):
        self.p.stdin.write(text.encode())
        self.p.stdin.flush()

    def line(self, text, settle=0.4):
        self.send(text + "\n")
        time.sleep(settle)

    def sh(self, cmd, timeout=180, settle=0.6):
        self.n += 1
        tag = "Q%04d" % self.n
        self.log.write(("\n#### %s\n" % cmd).encode())
        self.log.flush()
        self.send(cmd + "\n")
        time.sleep(settle)
        tagline = 'printf "\\n%s rc=%%s\\n" "$?"\n' % tag
        self.send(tagline)
        deadline = time.time() + timeout
        while True:
            window = max(1.0, min(20.0, deadline - time.time()))
            try:
                self.wait(tag + " rc=", timeout=window)
                return self.readline()
            except RuntimeError:
                if time.time() >= deadline or self.p.poll() is not None:
                    raise
                self.send(tagline)

    def readline(self, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            idx = self.buf.find(b"\n", self.pos)
            if idx >= 0:
                out = self.buf[self.pos:idx]
                self.pos = idx + 1
                return out.decode(errors="replace").strip()
            if not self.pump() and self.p.poll() is not None:
                break
        return ""

    def login(self, user="goonros", password="goonros"):
        self.wait("login:", timeout=300)
        self.line(user, 1.0)
        self.wait("Password:", timeout=60)
        self.line(password, 1.5)
        time.sleep(2)
        self.send("export PS1='READY> '\n")
        self.wait("READY> ", timeout=60)

    def close(self):
        if self.p.poll() is None:
            try:
                self.p.terminate()
                self.p.wait(timeout=15)
            except Exception:
                self.p.kill()
        self.log.close()


def boot_and_shutdown(kernel, initrd, label):
    vm = VM(kernel, initrd, label)
    try:
        print("\n===== initramfs: unlock persistence =====")
        vm.wait("Passphrase (1/3):", timeout=300)
        vm.send(PASS + "\n")
        vm.wait("Encrypted persistent storage unlocked.", timeout=120)
        vm.wait("Persistent overlay root:", timeout=120)
        time.sleep(3)

        print("\n===== pre-dinit: serial getty =====")
        # The image only ships getty@tty1..6; the privacy test does the same.
        vm.sh("mount -t proc proc /proc 2>/dev/null; "
              "cp /etc/dinit.d/getty@tty1 /etc/dinit.d/getty@ttyS0; "
              "sed -i 's/tty1/ttyS0/g' /etc/dinit.d/getty@ttyS0")
        vm.sh("printf 'GETTY_BAUD=115200\\n' "
              "> /etc/dinit.d/config/agetty-ttyS0.conf")
        vm.sh("printf '#!/bin/sh\\nACTIVE_CONSOLES=\"/dev/tty[1-6] /dev/ttyS0\"\\n' "
              "> /etc/dinit.d/config/console.conf")
        vm.line("exec /sbin/dinit", 1.0)

        print("\n===== normal dinit boot: login =====")
        vm.login()

        print("\n===== marker, then clean shutdown =====")
        vm.sh("grep -E ' /run/artix/cowspace | / ' /proc/mounts", settle=1.0)
        vm.sh(f"echo shutdown-test-$(date) | sudo tee {MARKER}; sync", settle=1.5)
        vm.sh(f"sudo cat {MARKER}")
        vm.log.write(b"\n#### sync; sudo poweroff\n")
        vm.log.flush()
        # `dinitctl shutdown` only halts this dinit ("reboot: System halted"),
        # which never exits QEMU.  The desktop's "Shut down" ends in
        # /usr/sbin/shutdown -p, i.e. `poweroff`, which is what we test here.
        vm.send("sync; sudo poweroff\n")

        deadline = time.time() + 240
        last_report = time.time()
        # Keep draining the serial pipe: the guest prints the shutdown hook's
        # output ("Disabling swap", "Unmounting filesystems", ...) while it
        # tears down, and a full pipe buffer would block the guest's console
        # writes and look exactly like a hung poweroff.
        while time.time() < deadline:
            while vm.pump(0.2):
                pass
            if vm.p.poll() is not None:
                print(f"\nQEMU exited with code {vm.p.returncode}")
                # `return` alone would hand back None and make main() report
                # FAILED even after a clean poweroff.
                return True
            if time.time() - last_report >= 30:
                last_report = time.time()
                print(f"... still waiting for poweroff "
                      f"({int(240 - (deadline - time.time()))}s elapsed)")
            time.sleep(0.5)
        print("ERROR: QEMU did not power off within 240s")
        return False
    finally:
        vm.close()
    return True


def check_partition():
    """Open p3, report ext4 state, verify the marker, run e2fsck."""
    print("\n===== checking p3 after shutdown =====")
    loop = subprocess.check_output(
        ["losetup", "-fP", "--show", IMG], text=True).strip()
    part = f"{loop}p3"
    result = {"needs_recovery": None, "orphan_present": None,
              "marker": False, "fsck": None}
    try:
        subprocess.check_call(["cryptsetup", "open", "--key-file", KEY_FILE,
                               part, MAPPER])
        dev = f"/dev/mapper/{MAPPER}"
        try:
            dump = subprocess.check_output(["dumpe2fs", "-h", dev],
                                           text=True,
                                           stderr=subprocess.STDOUT)
            print(dump)
            result["needs_recovery"] = "needs_recovery" in dump
            result["orphan_present"] = "orphan_present" in dump

            if result["needs_recovery"] or result["orphan_present"]:
                print("p3 is dirty; boot-time mount would replay the journal.")
            else:
                print("p3 is clean.")

            mnt = tempfile.mkdtemp(dir=BASE, prefix="shutdown-mnt-")
            try:
                subprocess.check_call(["mount", dev, mnt])
                path = os.path.join(mnt, "persistent_artix", "overlayfs",
                                    "upper", "root", "shutdown-marker")
                if os.path.exists(path):
                    with open(path) as f:
                        print(f"marker: {f.read().strip()}")
                    result["marker"] = True
                else:
                    print("marker MISSING")
                    subprocess.call(["find", mnt, "-maxdepth", "6",
                                     "-type", "f"])
            finally:
                subprocess.call(["umount", mnt])
                os.rmdir(mnt)

            # Read-only check after the journal replay (rw mount above).
            fsck = subprocess.run(["e2fsck", "-fn", dev], text=True,
                                  stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT)
            result["fsck"] = fsck.returncode
            print(f"e2fsck -fn rc={fsck.returncode}")
            print(fsck.stdout)
        finally:
            subprocess.call(["cryptsetup", "close", MAPPER])
    finally:
        subprocess.call(["losetup", "-d", loop])
    return result


def main():
    if os.geteuid() != 0:
        fail("run as root (loop devices + LUKS mapper): "
             "sudo python3 privacy/tests/qemu-shutdown-test.py")
    for tool in ("qemu-system-x86_64", "xorriso", "cryptsetup", "sfdisk",
                 "dumpe2fs", "e2fsck", "losetup"):
        if not shutil.which(tool):
            fail(f"missing tool: {tool}")

    os.makedirs(DATA, exist_ok=True)
    iso = find_iso()
    label = iso_label(iso)
    print(f"ISO:   {iso}")
    print(f"label: {label}")

    kernel, initrd = prepare_boot_files(iso)
    create_flash_image(iso)

    exited = boot_and_shutdown(kernel, initrd, label)
    os.sync()
    res = check_partition()

    print("\n===== RESULTS =====")
    print(f"qemu_exited:     {exited}")
    print(f"needs_recovery:  {res['needs_recovery']}  (want False)")
    print(f"orphan_present:  {res['orphan_present']}  (want False)")
    print(f"marker_survived: {res['marker']}  (want True)")
    print(f"e2fsck -fn rc:   {res['fsck']}  (want 0)")
    print(f"console log:     {LOG}")

    ok = (exited and res["needs_recovery"] is False
          and res["orphan_present"] is False and res["marker"]
          and res["fsck"] == 0)
    print("\n>>> SHUTDOWN TEST PASSED <<<" if ok
          else "\n!!! SHUTDOWN TEST FAILED !!!")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
