#!/usr/bin/env python3
"""Drive a QEMU boot of the privacy ISO image over the serial console.

Scenarios:
  1. boot with the correct passphrase, write a marker into /
  2. reboot with the correct passphrase, verify the marker is still there
  3. reboot, enter a wrong passphrase three times, verify a clean live boot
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
TMP = "/tmp/opencode"
IMG = os.path.join(TMP, "usbtest", "testusb.img")
KERNEL = os.path.join(TMP, "kernel-live")
INITRD = os.path.join(TMP, "initrd-live.img")
PASS = os.environ.get("PASS", "testpass123")


def _find_iso():
    iso = os.environ.get("ISO")
    if iso:
        return iso
    found = sorted(
        glob.glob(os.path.join(WORKSPACE, "iso", "xfce",
                               "goonros-xfce-dinit-*-x86_64.iso")),
        key=os.path.getmtime,
        reverse=True,
    )
    if not found:
        raise SystemExit("ERROR: no ISO found (set ISO=/path/to.iso)")
    return found[0]


def _iso_label(iso):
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


def prepare_boot_files():
    """Extract kernel + microcode/initramfs from the ISO when missing."""
    os.makedirs(TMP, exist_ok=True)
    iso = _find_iso()
    if (os.path.exists(KERNEL) and os.path.exists(INITRD)
            and os.path.getmtime(INITRD) >= os.path.getmtime(iso)):
        return iso
    if not shutil.which("xorriso"):
        raise SystemExit("ERROR: xorriso is required to extract kernel/initramfs")

    boot = os.path.join(TMP, "isoboot-test")
    shutil.rmtree(boot, ignore_errors=True)
    os.makedirs(boot)
    for member in ("vmlinuz-x86_64", "intel-ucode.img", "amd-ucode.img",
                   "initramfs-x86_64.img"):
        subprocess.check_call([
            "xorriso", "-osirrox", "on", "-indev", iso,
            "-extract", "/boot/" + member, os.path.join(boot, member),
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.copyfile(os.path.join(boot, "vmlinuz-x86_64"), KERNEL)
    with open(INITRD, "wb") as out:
        for member in ("intel-ucode.img", "amd-ucode.img",
                       "initramfs-x86_64.img"):
            with open(os.path.join(boot, member), "rb") as src:
                shutil.copyfileobj(src, out)
    return iso


ISO = prepare_boot_files()
CMDLINE = ("x86_64 label={} overlay=livefs console=ttyS0 loglevel=7 "
           "init=/bin/sh".format(_iso_label(ISO)))

QEMU = [
    "qemu-system-x86_64",
    "-enable-kvm", "-cpu", "host", "-m", "2048", "-smp", "2",
    "-display", "none", "-monitor", "none",
    "-serial", "stdio",
    "-no-reboot",
    "-drive", f"file={IMG},format=raw,if=virtio,cache=writeback",
    "-kernel", KERNEL,
    "-initrd", INITRD,
    "-append", CMDLINE,
]


class VM:
    def __init__(self):
        self.p = subprocess.Popen(
            QEMU, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, bufsize=0,
        )
        self.buf = b""

    def wait_for(self, needles, timeout=300, label=""):
        if isinstance(needles, str):
            needles = [needles]
        needles = [n.encode() for n in needles]
        deadline = time.time() + timeout
        while time.time() < deadline:
            r, _, _ = select.select([self.p.stdout], [], [], 1.0)
            if r:
                chunk = os.read(self.p.stdout.fileno(), 65536)
                if not chunk:
                    break
                sys.stdout.write(chunk.decode("utf-8", "replace"))
                sys.stdout.flush()
                self.buf += chunk
                for n in needles:
                    if n in self.buf:
                        return n
            if self.p.poll() is not None:
                break
        raise RuntimeError(f"timeout waiting for {needles} ({label})")

    def send(self, text):
        self.p.stdin.write(text.encode())
        self.p.stdin.flush()

    def sendline(self, text):
        self.send(text + "\n")

    def close(self):
        try:
            self.p.terminate()
            self.p.wait(timeout=15)
        except Exception:
            self.p.kill()
            self.p.wait()
        try:
            self.p.stdin.close()
            self.p.stdout.close()
        except Exception:
            pass


def send_script(vm, lines):
    """Send a shell script and terminate the machine via sysrq."""
    script = ["mount -t proc proc /proc 2>/dev/null"]
    script += lines
    script += ["echo 1 > /proc/sys/kernel/sysrq", "sync",
               "echo o > /proc/sysrq-trigger"]
    vm.send("\n".join(script) + "\n")


def scenario_write():
    print("\n================ SCENARIO 1: unlock + write marker ================")
    vm = VM()
    try:
        vm.wait_for("Passphrase (1/3):", label="passphrase prompt")
        vm.sendline(PASS)
        vm.wait_for("Encrypted persistent storage unlocked.", label="unlock")
        vm.wait_for("Persistent overlay root:", label="overlay")
        time.sleep(3)
        send_script(vm, [
            "echo '--- mounts ---'",
            "grep -E ' /run/artix/cowspace | / ' /proc/mounts",
            "echo '--- writable test ---'",
            "echo persisted-across-reboot > /root/qemu-persist-marker",
            "sync",
            "ls -l /root/qemu-persist-marker",
            "echo SCENARIO1-WROTE-MARKER",
        ])
        vm.wait_for("SCENARIO1-WROTE-MARKER", timeout=120, label="write marker")
        try:
            vm.p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            print("!! VM did not power off, terminating")
    finally:
        vm.close()


def scenario_verify():
    print("\n================ SCENARIO 2: reboot + verify marker ==============")
    vm = VM()
    try:
        vm.wait_for("Passphrase (1/3):", label="passphrase prompt")
        vm.sendline(PASS)
        vm.wait_for("Encrypted persistent storage unlocked.", label="unlock")
        vm.wait_for("Persistent overlay root:", label="overlay")
        time.sleep(3)
        send_script(vm, [
            "echo '--- persistence check ---'",
            "if [ -f /root/qemu-persist-marker ]; then "
            "echo SCENARIO2-MARKER-OK; cat /root/qemu-persist-marker; "
            "else echo SCENARIO2-MARKER-MISSING; fi",
            "grep ' /run/artix/cowspace ' /proc/mounts",
            "echo SCENARIO2-DONE",
        ])
        vm.wait_for("SCENARIO2-DONE", timeout=120, label="verify marker")
        try:
            vm.p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            print("!! VM did not power off, terminating")
    finally:
        vm.close()


def scenario_wrong():
    print("\n================ SCENARIO 3: three wrong passphrases =============")
    vm = VM()
    try:
        vm.wait_for("Passphrase (1/3):", label="passphrase prompt 1")
        vm.sendline("wrong-one")
        vm.wait_for("Passphrase (2/3):", label="passphrase prompt 2")
        vm.sendline("wrong-two")
        vm.wait_for("Passphrase (3/3):", label="passphrase prompt 3")
        vm.sendline("wrong-three")
        vm.wait_for("Too many failed attempts; booting without persistent storage.",
                    label="fallback")
        vm.wait_for("Mounting /run/artix/cowspace (tmpfs)", label="tmpfs fallback")
        time.sleep(3)
        send_script(vm, [
            "echo '--- fallback check ---'",
            "grep ' /run/artix/cowspace ' /proc/mounts",
            "if [ -f /root/qemu-persist-marker ]; then "
            "echo SCENARIO3-MARKER-VISIBLE-BAD; "
            "else echo SCENARIO3-NO-MARKER-GOOD; fi",
            "echo SCENARIO3-DONE",
        ])
        vm.wait_for("SCENARIO3-DONE", timeout=120, label="fallback check")
        try:
            vm.p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            print("!! VM did not power off, terminating")
    finally:
        vm.close()


def scenario_skip():
    print("\n================ SCENARIO 4: press Enter to skip ==================")
    vm = VM()
    try:
        vm.wait_for("Passphrase (1/3):", label="passphrase prompt")
        vm.sendline("")
        vm.wait_for("No passphrase entered; booting without persistent storage.",
                    label="skip")
        vm.wait_for("Mounting /run/artix/cowspace (tmpfs)", label="tmpfs fallback")
        time.sleep(3)
        send_script(vm, [
            "echo '--- skip check ---'",
            "grep ' /run/artix/cowspace ' /proc/mounts",
            "if [ -f /root/qemu-persist-marker ]; then "
            "echo SCENARIO4-MARKER-VISIBLE-BAD; cat /root/qemu-persist-marker; "
            "else echo SCENARIO4-NO-MARKER-GOOD; fi",
            "echo SCENARIO4-DONE",
        ])
        vm.wait_for("SCENARIO4-DONE", timeout=120, label="skip check")
        try:
            vm.p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            print("!! VM did not power off, terminating")
    finally:
        vm.close()


if __name__ == "__main__":
    which = sys.argv[1:] or ["write", "verify", "wrong", "skip"]
    if "write" in which:
        scenario_write()
    if "verify" in which:
        scenario_verify()
    if "wrong" in which:
        scenario_wrong()
    if "skip" in which:
        scenario_skip()
    print("\nAll requested scenarios completed.")
