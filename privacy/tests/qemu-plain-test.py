#!/usr/bin/env python3
"""Unprivileged QEMU test for the ext4-only plain-persistence gate.

Builds disk images from the current ISO (ISO bytes + an appended partition 3)
and formats p3 with the persistence label:

  1. ext4 on p3 -> the hook must accept it, print the unencrypted warning,
     use it as the overlay upper, and let us write a marker.
  2. reboot the same image -> the marker must still be there.
  3. ext2 on p3 -> the hook must refuse it and fall back to the tmpfs overlay.

This needs no root, no loop devices and no device mapper: QEMU exposes the
image as /dev/vda, and the hook does the rest. The LUKS path still uses the
root-only test-flash.sh + qemu-test.py harness.

Usage:
    python3 privacy/tests/qemu-plain-test.py [build] [write] [verify] [reject]
"""
import glob
import os
import select
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.dirname(os.path.dirname(HERE))

# Disk-backed, not tmpfs: the images are ~2 GiB each.
BASE = os.environ.get("BASE", "/var/tmp/opencode/persist-plain")
EXT4_IMG = os.path.join(BASE, "ext4.img")
EXT2_IMG = os.path.join(BASE, "ext2.img")
KERNEL = os.path.join(BASE, "kernel")
INITRD = os.path.join(BASE, "initrd.img")
MARKER = "/root/qemu-plain-marker"

P3_SIZE = 768 * 1024 * 1024


def find_iso():
    iso = os.environ.get("ISO")
    if iso:
        return iso
    found = sorted(
        glob.glob(os.path.join(WORKSPACE, "iso", "xfce",
                               "goonros-xfce-dinit-*-x86_64.iso")),
        key=os.path.getmtime, reverse=True,
    )
    if not found:
        raise SystemExit("ERROR: no ISO found (set ISO=/path/to.iso)")
    return found[0]


def iso_label(iso):
    try:
        out = subprocess.check_output(
            ["blkid", "-p", "-o", "value", "-s", "LABEL", iso],
            stderr=subprocess.DEVNULL, text=True,
        ).strip()
        if out:
            return out
    except Exception:
        pass
    return os.environ.get("ISO_LABEL", "GOONROS_202611")


def prepare_boot_files(iso):
    os.makedirs(BASE, exist_ok=True)
    if (os.path.exists(KERNEL) and os.path.exists(INITRD)
            and os.path.getmtime(INITRD) >= os.path.getmtime(iso)):
        return
    out = os.path.join(BASE, "isoboot")
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    for member in ("vmlinuz-x86_64", "intel-ucode.img", "amd-ucode.img",
                   "initramfs-x86_64.img"):
        subprocess.check_call([
            "xorriso", "-osirrox", "on", "-indev", iso,
            "-extract", "/boot/" + member, os.path.join(out, member),
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.copyfile(os.path.join(out, "vmlinuz-x86_64"), KERNEL)
    with open(INITRD, "wb") as dst:
        for member in ("intel-ucode.img", "amd-ucode.img",
                       "initramfs-x86_64.img"):
            with open(os.path.join(out, member), "rb") as src:
                shutil.copyfileobj(src, dst)


def build_image(path, iso, fstype):
    """Copy the ISO, append p3 and format it with the persistence label."""
    if os.path.exists(path):
        os.unlink(path)
    shutil.copyfile(iso, path)
    iso_bytes = os.path.getsize(iso)
    start = (iso_bytes + 1048575) // 1048576 * 2048
    total = start * 512 + P3_SIZE
    with open(path, "ab") as img:
        img.truncate(total)
    subprocess.run(
        ["sfdisk", "--append", "--force", path],
        input=f"start={start}, type=83\n", text=True, check=True,
        stdout=subprocess.DEVNULL,
    )
    blocks = P3_SIZE // 4096
    subprocess.check_call([
        "mke2fs", "-q", "-F", "-t", fstype, "-L", "GOONROS_PERSIST",
        "-E", f"offset={start * 512}", path, str(blocks),
    ])
    print(f"built {path} ({fstype}, p3 at sector {start})")


class VM:
    def __init__(self, image, log):
        self.log = log
        self.p = subprocess.Popen([
            "qemu-system-x86_64",
            "-enable-kvm", "-cpu", "host", "-m", "2048", "-smp", "2",
            "-display", "none", "-monitor", "none",
            "-serial", "stdio", "-no-reboot",
            "-drive", f"file={image},format=raw,if=virtio,cache=writeback",
            "-kernel", KERNEL, "-initrd", INITRD,
            "-append", CMDLINE,
        ], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, bufsize=0)
        self.buf = b""

    def _read_once(self):
        r, _, _ = select.select([self.p.stdout], [], [], 1.0)
        if not r:
            return False
        chunk = os.read(self.p.stdout.fileno(), 65536)
        if not chunk:
            return False
        sys.stdout.write(chunk.decode("utf-8", "replace"))
        sys.stdout.flush()
        self.buf += chunk
        return True

    def wait_for(self, needles, timeout=300, label=""):
        if isinstance(needles, str):
            needles = [needles]
        needles = [n.encode() for n in needles]
        deadline = time.time() + timeout
        while time.time() < deadline:
            if all(n in self.buf for n in needles):
                return
            self._read_once()
            if self.p.poll() is not None:
                break
        missing = [n.decode() for n in needles if n not in self.buf]
        raise RuntimeError(f"timeout waiting for {missing} ({label})")

    def send(self, text):
        self.p.stdin.write(text.encode())
        self.p.stdin.flush()

    def run(self, lines, done, timeout=180):
        script = ["mount -t proc proc /proc 2>/dev/null"] + lines
        self.send("\n".join(script) + "\n")
        self.wait_for(done, timeout=timeout, label=done)

    def poweroff(self, timeout=60):
        self.send("echo 1 > /proc/sys/kernel/sysrq\n"
                  "sync\necho o > /proc/sysrq-trigger\n")
        deadline = time.time() + timeout
        while time.time() < deadline and self.p.poll() is None:
            self._read_once()
        try:
            self.p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            print("!! VM did not power off, terminating")
            self.p.kill()
            self.p.wait()
        self.close()

    def close(self):
        try:
            self.p.terminate()
            self.p.wait(timeout=15)
        except Exception:
            self.p.kill()
            self.p.wait()
        for f in (self.p.stdin, self.p.stdout):
            try:
                f.close()
            except Exception:
                pass
        os.makedirs(os.path.dirname(self.log), exist_ok=True)
        with open(self.log, "wb") as out:
            out.write(self.buf)


ISO = find_iso()
prepare_boot_files(ISO)
CMDLINE = ("x86_64 label={} overlay=livefs console=ttyS0 loglevel=7 "
           "init=/bin/sh".format(iso_label(ISO)))


def boot(image, log, needles):
    vm = VM(image, log)
    vm.wait_for(needles, label="boot")
    # The hook prints the overlay message before switch_root; give the shell
    # time to appear before typing into the serial console.
    time.sleep(6)
    return vm


def scenario_build():
    build_image(EXT4_IMG, ISO, "ext4")
    build_image(EXT2_IMG, ISO, "ext2")


def scenario_write():
    print("\n=========== PLAIN 1: ext4 is accepted + marker written ===========")
    vm = boot(EXT4_IMG, os.path.join(BASE, "logs", "write.log"), [
        "WARNING: '/dev/vda3' is unencrypted ext4.",
        "Using unencrypted persistence on '/dev/vda3'.",
        "Persistent overlay root:",
    ])
    try:
        vm.run([
            "echo '--- mounts ---'",
            "grep -E ' / | /run/artix/cowspace ' /proc/mounts",
            "echo '--- write ---'",
            f"echo plain-$((6*7)) > {MARKER}",
            "sync",
            "cat " + MARKER,
            "ls -l " + MARKER,
            "echo '--- upper dir ---'",
            "ls -l /run/artix/cowspace/persistent_artix/overlayfs/upper/root/",
            "echo PLAIN1-$((6*7))-WROTE-MARKER",
        ], "PLAIN1-42-WROTE-MARKER")
        assert b"plain-42" in vm.buf, "marker content not written"
        assert b"/run/artix/cowspace" in vm.buf, "cowspace not mounted"
        vm.poweroff()
    finally:
        vm.close()


def scenario_verify():
    print("\n=========== PLAIN 2: reboot keeps the marker =====================")
    vm = boot(EXT4_IMG, os.path.join(BASE, "logs", "verify.log"), [
        "Using unencrypted persistence on '/dev/vda3'.",
        "Persistent overlay root:",
    ])
    try:
        vm.run([
            "grep ' /run/artix/cowspace ' /proc/mounts",
            f"if [ -f {MARKER} ]; then echo PLAIN2-$((6*7))-OK; "
            f"cat {MARKER}; else echo PLAIN2-$((6*7))-MISSING; fi",
            "echo PLAIN2-$((6*7))-DONE",
        ], "PLAIN2-42-DONE")
        assert b"PLAIN2-42-OK" in vm.buf, "marker did not survive the reboot"
        assert b"plain-42" in vm.buf, "marker content mismatch"
        vm.poweroff()
    finally:
        vm.close()


def scenario_reject():
    print("\n=========== PLAIN 3: ext2 is refused -> tmpfs ====================")
    vm = boot(EXT2_IMG, os.path.join(BASE, "logs", "reject.log"), [
        "is not LUKS and not ext4 (type: ext2).",
        "Refusing it as persistent storage; booting without persistence.",
        "Mounting /run/artix/cowspace (tmpfs)",
    ])
    try:
        vm.run([
            "grep ' /run/artix/cowspace ' /proc/mounts",
            f"if [ -f {MARKER} ]; then echo PLAIN3-$((6*7))-BAD; "
            "else echo PLAIN3-$((6*7))-GOOD; fi",
            "echo PLAIN3-$((6*7))-DONE",
        ], "PLAIN3-42-DONE")
        assert b"PLAIN3-42-GOOD" in vm.buf, "marker leaked into tmpfs"
        vm.poweroff()
    finally:
        vm.close()


if __name__ == "__main__":
    which = sys.argv[1:] or ["build", "write", "verify", "reject"]
    if "build" in which:
        scenario_build()
    if "write" in which:
        scenario_write()
    if "verify" in which:
        scenario_verify()
    if "reject" in which:
        scenario_reject()
    print("\nAll requested plain-persistence scenarios completed.")
