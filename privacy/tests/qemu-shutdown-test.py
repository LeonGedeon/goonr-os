#!/usr/bin/env python3
"""Test normal desktop poweroff on LUKS persistence partition.

Creates a loop image, flashes the ISO with persistence (LUKS), boots it in QEMU
with the normal kernel cmdline (no init=/bin/sh), logs in, creates a marker,
does a clean desktop shutdown, then reopens the persistence partition and checks:
- ext4 needs_recovery flag
- orphan_present flag
- marker file survives

This exercises dinit's normal shutdown path (privacy-net, connmand, lightdm, etc.)
and the kernel/dinit shutdown-hook that should unmount the overlay and close the
LUKS mapper cleanly.
"""
import glob
import os
import select
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.dirname(os.path.dirname(HERE))
BASE = os.environ.get("BASE", "/var/tmp/opencode")
DATA = os.path.join(BASE, "shutdown-test")
ISO = os.environ.get("ISO")
KEY_FILE = os.path.join(BASE, "shutdown-test.key")
PASS = "testpass123"


def find_iso():
    if ISO:
        return ISO
    found = sorted(glob.glob(os.path.join(WORKSPACE, "iso", "xfce",
                                           "artix-xfce-dinit-*.iso")))
    if not found:
        raise SystemExit("no ISO found under iso/xfce/; set ISO=...")
    return found[-1]


def iso_label(iso):
    return os.environ.get("ISO_LABEL", "ARTIX_202611")


def prepare_boot_files(iso):
    os.makedirs(DATA, exist_ok=True)
    kernel = os.path.join(DATA, "kernel")
    initrd = os.path.join(DATA, "initrd.img")
    if (os.path.exists(kernel) and os.path.exists(initrd)
            and os.path.getmtime(initrd) >= os.path.getmtime(iso)):
        return kernel, initrd
    out = os.path.join(DATA, "isoboot")
    subprocess.check_call(["rm", "-rf", out])
    os.makedirs(out)
    for member in ("vmlinuz-x86_64", "intel-ucode.img", "amd-ucode.img",
                   "initramfs-x86_64.img"):
        subprocess.check_call([
            "xorriso", "-osirrox", "on", "-indev", iso,
            "-extract", "/boot/" + member, os.path.join(out, member),
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with open(kernel, "wb") as dst:
        with open(os.path.join(out, "vmlinuz-x86_64"), "rb") as src:
            dst.write(src.read())
    with open(initrd, "wb") as dst:
        for member in ("intel-ucode.img", "amd-ucode.img",
                       "initramfs-x86_64.img"):
            with open(os.path.join(out, member), "rb") as src:
                dst.write(src.read())
    return kernel, initrd


def create_flash_image(iso):
    """Create a 3 GiB image, dd the ISO, append p3 LUKS+ext4."""
    os.makedirs(DATA, exist_ok=True)
    img = os.path.join(DATA, "shutdown-test.img")
    if os.path.exists(img):
        return img

    # Write key file (no newline)
    with open(KEY_FILE, "wb") as f:
        f.write(PASS.encode())

    # Create 3 GiB image
    subprocess.check_call(["truncate", "-s", "3G", img])

    # Loop device
    loop = subprocess.check_output(
        ["losetup", "-fP", "--show", img], text=True).strip()
    print(f"Loop device: {loop}")

    # Flash ISO
    print("Writing ISO...")
    subprocess.check_call(["dd", f"if={iso}", f"of={loop}", "bs=4M",
                           "conv=fsync", "status=progress"])

    # Re-read partition table
    subprocess.check_call(["partprobe", loop])
    time.sleep(1)

    # Find start sector for p3 (after ISO)
    iso_bytes = os.path.getsize(iso)
    start = ((iso_bytes + 1048575) // 1048576) * 2048

    # Append p3
    print(f"Appending persistence partition at sector {start}")
    subprocess.check_call(["sfdisk", "--append", "--force", loop],
                          input=f"start={start}, type=83\n", text=True)
    subprocess.check_call(["partprobe", loop])
    time.sleep(1)

    part = f"{loop}p3"
    for _ in range(10):
        if os.path.exists(part):
            break
        time.sleep(0.5)
    else:
        raise RuntimeError(f"Partition {part} did not appear")

    # Clear first 256 MiB
    subprocess.check_call(["dd", "if=/dev/zero", f"of={part}",
                           "bs=1M", "count=256", "conv=fsync", "status=none"])

    # LUKS format
    print("Creating LUKS2 container...")
    subprocess.check_call([
        "cryptsetup", "luksFormat", "--type", "luks2",
        "--label", "ARTIX_PERSIST",
        "--cipher", "aes-xts-plain64", "--key-size", "512",
        "--hash", "sha512", "--pbkdf", "argon2id",
        "--pbkdf-memory", "262144", "--iter-time", "2000",
        "--key-file", KEY_FILE, part
    ])

    # Open and format ext4
    print("Formatting ext4...")
    subprocess.check_call(["cryptsetup", "open", "--key-file", KEY_FILE,
                           part, "artix_persist"])
    subprocess.check_call(["mkfs.ext4", "-L", "ARTIX_PERSIST_FS", "-m", "1",
                           "-E", "lazy_itable_init=0,lazy_journal_init=0",
                           "/dev/mapper/artix_persist"])
    subprocess.check_call(["cryptsetup", "close", "artix_persist"])

    # Close loop
    subprocess.check_call(["losetup", "-d", loop])

    print(f"Flash image ready: {img}")
    return img


class VM:
    def __init__(self, kernel, initrd, img, label):
        self.img = img
        self.loop = subprocess.check_output(
            ["losetup", "-fP", "--show", img], text=True).strip()
        print(f"Test loop device: {self.loop}")

        # The persistence partition is p3 on the loop device
        self.part = f"{self.loop}p3"

        # QEMU command
        self.qemu = [
            "qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-m", "3072",
            "-smp", "2", "-display", "none", "-vga", "std",
            "-monitor", "none", "-serial", "stdio", "-no-reboot",
            "-kernel", kernel, "-initrd", initrd,
            "-append", f"label={label} overlay=livefs console=ttyS0,115200",
            "-drive", f"file={self.loop},format=raw,if=virtio",
            "-boot", "c",
            "-nic", "user,model=virtio-net-pci",
        ]

        self.p = subprocess.Popen(self.qemu, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, bufsize=0)
        self.buf = b""
        self.pos = 0
        self.log = open(os.path.join(BASE, "shutdown-test.log"), "wb")
        self.n = 0

    def _pump(self, t=0.3):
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
            if not self._pump():
                if self.p.poll() is not None:
                    break
        raise RuntimeError("timeout waiting for %r (tail %r)"
                           % (needle, self.buf[-400:]))

    def read_line(self, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            idx = self.buf.find(b"\n", self.pos)
            if idx >= 0:
                out = self.buf[self.pos:idx]
                self.pos = idx + 1
                return out.decode(errors="replace").strip()
            if not self._pump():
                if self.p.poll() is not None:
                    break
        return ""

    def send(self, text):
        self.p.stdin.write(text.encode())
        self.p.stdin.flush()

    def line(self, text, settle=0.3):
        self.send(text + "\n")
        time.sleep(settle)

    def sh(self, cmd, timeout=180, settle=0.5):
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
                return self.read_line()
            except RuntimeError:
                if time.time() >= deadline or self.p.poll() is not None:
                    raise
                self.send(tagline)

    def login(self, user="artix", password="artix"):
        self.wait("login:", timeout=300)
        self.line(user, 1.0)
        self.wait("Password:", timeout=60)
        self.line(password, 1.5)
        time.sleep(3)
        self.send("export PS1='READY> '\n")
        self.wait("READY> ", timeout=60)
        self.send("stty -echo\n")
        time.sleep(0.5)
        self.wait("READY> ", timeout=30)

    def close(self):
        try:
            self.p.terminate()
            self.p.wait(timeout=15)
        except Exception:
            try:
                self.p.kill()
            except Exception:
                pass
        self.log.close()
        # Clean up loop device
        try:
            subprocess.check_call(["losetup", "-d", self.loop])
        except Exception:
            pass


def check_persistence_partition(part, key_file):
    """Open LUKS, check ext4 flags, verify marker, close."""
    print(f"\n=== Checking persistence partition {part} ===")
    subprocess.check_call(["cryptsetup", "open", "--key-file", key_file,
                           part, "artix_persist_check"])
    try:
        # Check ext4 flags
        print("Running dumpe2fs -h...")
        out = subprocess.check_output(
            ["dumpe2fs", "-h", "/dev/mapper/artix_persist_check"],
            text=True, stderr=subprocess.STDOUT)
        print(out)

        needs_recovery = "needs_recovery" in out
        orphan_present = "orphan_present" in out
        print(f"needs_recovery: {needs_recovery}")
        print(f"orphan_present: {orphan_present}")

        # Mount and check marker
        subprocess.check_call(["mount", "/dev/mapper/artix_persist_check",
                               "/mnt"])
        try:
            marker_path = "/mnt/persistent_artix/overlayfs/upper/root/shutdown-marker"
            if os.path.exists(marker_path):
                with open(marker_path) as f:
                    content = f.read().strip()
                print(f"Marker found: {content}")
                marker_ok = True
            else:
                print("ERROR: Marker file NOT found!")
                # List what's there
                subprocess.check_call(["find", "/mnt/persistent_artix", "-type", "f"])
                marker_ok = False
        finally:
            subprocess.check_call(["umount", "/mnt"])
    finally:
        subprocess.check_call(["cryptsetup", "close", "artix_persist_check"])

    return needs_recovery, orphan_present, marker_ok


def main():
    os.makedirs(DATA, exist_ok=True)
    os.makedirs("/mnt", exist_ok=True)

    iso = find_iso()
    print(f"Using ISO: {iso}")

    kernel, initrd = prepare_boot_files(iso)
    label = iso_label(iso)

    print("=== Creating flash image with persistence ===")
    img = create_flash_image(iso)

    print("=== Booting in QEMU (normal dinit boot) ===")
    vm = VM(kernel, initrd, img, label)

    try:
        print("\n===== Wait for LightDM login prompt =====")
        vm.login()

        print("\n===== Create marker and shutdown =====")
        # Create a marker file in the persistent overlay
        vm.sh("echo 'shutdown-test-$(date)' | sudo tee /root/shutdown-marker")
        vm.sh("sync")

        print("Initiating clean shutdown via dinitctl...")
        vm.send("sync; sudo dinitctl shutdown\n")

        # Wait for QEMU to exit (no-reboot means it stops)
        deadline = time.time() + 120
        while time.time() < deadline:
            if vm.p.poll() is not None:
                print(f"QEMU exited with code {vm.p.returncode}")
                break
            time.sleep(1)
        else:
            print("ERROR: QEMU did not shut down in time")
            vm.p.kill()
            vm.p.wait()

        vm.log.write(b"\n#### QEMU shutdown complete\n")
        vm.log.flush()

    finally:
        vm.close()

    # Now check the persistence partition
    print("\n===== Checking persistence partition after shutdown =====")
    needs_recovery, orphan_present, marker_ok = check_persistence_partition(
        f"{img}p3", KEY_FILE)

    print("\n===== RESULTS =====")
    print(f"needs_recovery: {needs_recovery} (should be False)")
    print(f"orphan_present: {orphan_present} (should be False)")
    print(f"marker_survived: {marker_ok} (should be True)")

    if needs_recovery or orphan_present or not marker_ok:
        print("\n!!! SHUTDOWN TEST FAILED !!!")
        sys.exit(1)
    else:
        print("\n>>> SHUTDOWN TEST PASSED <<<")
        sys.exit(0)


if __name__ == "__main__":
    main()