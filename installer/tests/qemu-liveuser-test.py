#!/usr/bin/env python3
"""Boot a stick image written by the GoonR OS installer (unprivileged, KVM).

    python3 installer/tests/qemu-liveuser-test.py [ISO]

1. goonr-flash-helper writes the ISO into a sparse disk image exactly as it
   writes a USB stick (user "tester", persistence partition left blank).
2. Boot 1 (volatile): log in over the serial console as tester with the chosen
   password; check the rename, LightDM/live.conf, the blank-partition flag, and
   run the first-boot persistence formatter (goonr-persist-format).
3. Boot 2: unlock the new LUKS persistence at the initramfs prompt, log in,
   write a marker.
4. Boot 3: unlock again; the marker survived and the installer settings were
   not applied a second time.

The image lives in /var/tmp/goonr-installer-qemu (about 2.5 GiB used); it is
deleted at the end unless KEEP=1.
"""
import glob
import os
import select
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
INST = os.path.dirname(HERE)
REPO = os.path.dirname(INST)
HELPER = os.path.join(INST, "build", "goonr-flash-helper")
BASE = "/var/tmp/goonr-installer-qemu"
IMG = os.path.join(BASE, "stick.img")
KERNEL = os.path.join(BASE, "vmlinuz")
INITRD = os.path.join(BASE, "initrd.img")
LOG = os.path.join(BASE, "qemu.log")
USER, PASSWORD = "tester", "Tester pass1"
PERSIST_PASS = "persistpass1"

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print("\n[%s] %s %s" % ("PASS" if cond else "FAIL", name, detail), flush=True)


def find_iso():
    if len(sys.argv) > 1:
        return sys.argv[1]
    isos = sorted(glob.glob(os.path.join(REPO, "iso", "xfce", "goonros-*.iso")), key=os.path.getmtime)
    if not isos:
        sys.exit("no ISO in iso/xfce")
    return isos[-1]


def iso_label(iso):
    with open(iso, "rb") as f:
        f.seek(32768 + 40)
        return f.read(32).decode().strip()


def extract_boot(iso):
    out = os.path.join(BASE, "isoboot")
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    for m in ("vmlinuz-x86_64", "intel-ucode.img", "amd-ucode.img", "initramfs-x86_64.img"):
        subprocess.check_call(["xorriso", "-osirrox", "on", "-indev", iso, "-extract", "/boot/" + m,
                               os.path.join(out, m)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.copyfile(os.path.join(out, "vmlinuz-x86_64"), KERNEL)
    with open(INITRD, "wb") as dst:
        for m in ("intel-ucode.img", "amd-ucode.img", "initramfs-x86_64.img"):
            with open(os.path.join(out, m), "rb") as src:
                shutil.copyfileobj(src, dst)
    shutil.rmtree(out)


def flash(iso):
    pw_hash = subprocess.check_output(["openssl", "passwd", "-6", PASSWORD], text=True).strip()
    if os.path.exists(IMG):
        os.unlink(IMG)
    with open(IMG, "wb") as f:
        f.truncate(8 << 30)
    req = ("iso=%s\ndevice=%s\nexpect_size=%d\npersist=1\nautologin=1\nuser=%s\nhash=%s\n"
           "id=%s\ntest_file=1\ngo\n" % (iso, IMG, 8 << 30, USER, pw_hash, os.urandom(16).hex()))
    out = subprocess.run([HELPER], input=req, capture_output=True, text=True).stdout
    check("installer helper wrote the image", out.strip().endswith("OK"), out.strip().splitlines()[-1])
    print(subprocess.check_output(["sfdisk", "-d", IMG], text=True))


class VM:
    def __init__(self, label):
        cmd = ["qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-m", "3072", "-smp", "2",
               "-display", "none", "-monitor", "none", "-serial", "stdio", "-no-reboot",
               "-drive", "file=%s,format=raw,if=virtio,cache=writeback" % IMG,
               "-kernel", KERNEL, "-initrd", INITRD,
               "-append", "label=%s overlay=livefs console=tty0 console=ttyS0,115200 init=/bin/sh" % label]
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, bufsize=0)
        self.buf, self.pos, self.n = b"", 0, 0
        self.log = open(LOG, "ab")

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
        self.buf += chunk
        return True

    def wait(self, needle, timeout=300):
        n = needle.encode()
        deadline = time.time() + timeout
        while time.time() < deadline:
            i = self.buf.find(n, self.pos)
            if i >= 0:
                self.pos = i + len(n)
                return
            if not self._pump() and self.p.poll() is not None:
                break
        raise RuntimeError("timeout waiting for %r (tail %r)" % (needle, self.buf[-300:]))

    def line(self, text, settle=0.4):
        self.p.stdin.write((text + "\n").encode())
        self.p.stdin.flush()
        time.sleep(settle)

    def sh(self, cmd, timeout=240):
        """Runs cmd, returns (rc, output)."""
        self.n += 1
        tag = "Z%04d" % self.n
        self.line("%s; printf '\\n%s rc=%%s\\n' \"$?\"" % (cmd, tag), 0.2)
        start = self.pos
        self.wait(tag + " rc=", timeout)
        out = self.buf[start:self.pos].decode(errors="replace")
        rc_end = self.buf.find(b"\n", self.pos)
        while rc_end < 0:
            self._pump()
            rc_end = self.buf.find(b"\n", self.pos)
        rc = int(self.buf[self.pos:rc_end].strip() or b"-1")
        self.pos = rc_end + 1
        return rc, out[:out.rfind(tag)]

    def early_shell(self, needle="Mounting overlay root"):
        """init=/bin/sh: add a serial getty, then start dinit."""
        self.wait(needle, 300)
        time.sleep(4)
        for c in ("mount -t proc proc /proc 2>/dev/null",
                  "cp /etc/dinit.d/getty@tty1 /etc/dinit.d/getty@ttyS0",
                  "sed -i 's/tty1/ttyS0/g' /etc/dinit.d/getty@ttyS0",
                  "printf 'GETTY_BAUD=115200\\n' > /etc/dinit.d/config/agetty-ttyS0.conf",
                  "printf '#!/bin/sh\\nACTIVE_CONSOLES=\"/dev/tty[1-6] /dev/ttyS0\"\\n' > /etc/dinit.d/config/console.conf",
                  "echo EARLY-DONE"):
            self.line(c)
        self.wait("EARLY-DONE", 60)
        time.sleep(1)
        self.line("exec /sbin/dinit")

    def login(self, user, password):
        self.wait("login:", 300)
        time.sleep(2)
        self.line(user, 1.0)
        self.wait("Password:", 60)
        self.line(password, 2.0)
        self.line("export PS1='READY> '", 1.0)
        self.wait("READY> ", 60)
        self.line("stty -echo", 1.0)

    def poweroff(self):
        self.line("sync; sudo sync; echo 1 | sudo tee /proc/sys/kernel/sysrq >/dev/null; "
                  "echo s | sudo tee /proc/sysrq-trigger >/dev/null; sleep 2; "
                  "echo u | sudo tee /proc/sysrq-trigger >/dev/null; sleep 1; "
                  "echo o | sudo tee /proc/sysrq-trigger >/dev/null", 1.0)
        try:
            self.p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
        self.log.close()


def unlock(vm):
    vm.wait("Passphrase (1/", 300)
    time.sleep(1)
    vm.line(PERSIST_PASS, 1.0)
    vm.wait("Encrypted persistent storage unlocked", 120)


def main():
    iso = find_iso()
    os.makedirs(BASE, exist_ok=True)
    if os.path.exists(LOG):
        os.unlink(LOG)
    print("ISO:", iso)
    extract_boot(iso)
    label = iso_label(iso)
    flash(iso)

    print("\n===== BOOT 1: fresh stick, volatile =====", flush=True)
    vm = VM(label)
    vm.early_shell()
    vm.login(USER, PASSWORD)
    check("login as the chosen user with the chosen password", True)
    rc, out = vm.sh("id -un; echo HOME=$HOME; id -Gn")
    check("id is tester with wheel", "tester" in out.split() and "wheel" in out and "HOME=/home/tester" in out, out)
    rc, out = vm.sh("getent passwd goonros || echo NO-GOONROS")
    check("stock user goonros is gone", "NO-GOONROS" in out, out)
    rc, out = vm.sh("sudo cat /var/log/dinit/goonr-liveuser.log")
    check("goonr-liveuser renamed the user", "renaming live user 'goonros' -> 'tester'" in out and "done (user 'tester'" in out, out)
    rc, out = vm.sh("cat /etc/artools/live.conf; grep --color=never '^autologin-user' /etc/lightdm/lightdm.conf")
    check("live.conf and LightDM use tester", "LIVEUSER=tester" in out and "autologin-user=tester" in out, out)
    rc, out = vm.sh("getent group autologin wheel")
    check("tester is in autologin and wheel", out.count("tester") >= 2, out)
    rc, out = vm.sh("grep --color=never -rl '/home/goonros' ~/.config 2>/dev/null | wc -l; grep --color=never -c '/home/tester' ~/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-panel.xml")
    nums = [l.strip() for l in out.strip().splitlines() if l.strip().isdigit()]
    check("home paths in skel config were rewritten", len(nums) == 2 and nums[0] == "0" and int(nums[1]) >= 1, out)
    rc, out = vm.sh("cat /run/goonr/persist-setup")
    check("blank persistence partition flagged", "/dev/vda3" in out, out)
    rc, out = vm.sh("sudo -n true && echo SUDO-OK")
    check("sudo works", "SUDO-OK" in out, out)
    rc, out = vm.sh("printf '%%s' '%s' | sudo -n /usr/local/bin/goonr-persist-format" % PERSIST_PASS, timeout=600)
    check("goonr-persist-format created LUKS", rc == 0 and "Done" in out, out[-400:])
    rc, out = vm.sh("sudo blkid -p -o value -s LABEL /dev/vda3; sudo cryptsetup luksDump /dev/vda3 | grep -E 'argon2id|aes-xts' | head -3")
    check("vda3 is LUKS2 labelled GOONROS_PERSIST", "GOONROS_PERSIST" in out and "argon2id" in out, out)
    rc, out = vm.sh("printf '%%s' 'whatever12' | sudo -n /usr/local/bin/goonr-persist-format")
    check("formatter refuses a second run", rc != 0, out[-200:])
    vm.poweroff()

    print("\n===== BOOT 2: unlock new persistence =====", flush=True)
    vm = VM(label)
    unlock(vm)
    check("initramfs unlocked the new persistence", True)
    vm.early_shell("Persistent overlay root")
    vm.login(USER, PASSWORD)
    rc, out = vm.sh("sudo cat /var/log/dinit/goonr-liveuser.log; ls /run/goonr/")
    check("settings applied on the fresh persistent overlay", "done (user 'tester'" in out and "persist-setup" not in out, out)
    rc, out = vm.sh("echo goonr-marker > ~/marker.txt; sync; cat ~/marker.txt")
    check("marker written", "goonr-marker" in out, out)
    vm.poweroff()

    print("\n===== BOOT 3: persistence survives =====", flush=True)
    vm = VM(label)
    unlock(vm)
    vm.early_shell("Persistent overlay root")
    vm.login(USER, PASSWORD)
    rc, out = vm.sh("cat ~/marker.txt")
    check("marker survived the reboot", "goonr-marker" in out, out)
    rc, out = vm.sh("sudo tail -n 3 /var/log/dinit/goonr-liveuser.log")
    check("settings not re-applied on a persistent boot", "already applied" in out, out)
    vm.poweroff()

    print("\n==================== SUMMARY ====================")
    for name, ok in results:
        print("%s  %s" % ("PASS" if ok else "FAIL", name))
    failed = [n for n, ok in results if not ok]
    print("passed %d / %d" % (len(results) - len(failed), len(results)))
    if not os.environ.get("KEEP"):
        shutil.rmtree(BASE, ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        print("\nERROR:", e)
        print("log:", LOG)
        sys.exit(2)
