#!/usr/bin/env python3
"""Verify the privacy-net overlay end to end, booting straight into system mode.

The live root is modified before dinit starts so /etc/privacy/privacy.conf has
TOR_MODE=system: privacy-net then installs the firewall before connmand runs,
which is the real boot path.  A serial getty is added to ttyS0 and dinit is
execed, so the rest of the boot is the normal dinit boot.  All interaction
happens over the serial console (no graphics needed).

Checks: boot-time system mode, nftables table, loopback-only tor ports, DNS and
transparent TCP through tor (`check.torproject.org` -> IsTor true), IPv6/ICMP/
LAN leak blocking, browsers/off modes, I2P direct toggle, firewall failure
isolation (connmand still starts), GUI (with a fake zenity) writing the config,
and file modes/sudoers.

Usage:
    python3 privacy/tests/qemu-privacy-test.py [ISO=/path/to.iso]
"""
import glob
import os
import select
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.dirname(os.path.dirname(HERE))
BASE = os.environ.get("BASE", "/tmp/opencode")
DATA = os.path.join(BASE, "privacy-test")
KERNEL = os.path.join(DATA, "kernel")
INITRD = os.path.join(DATA, "initrd.img")
LOG = os.path.join(BASE, "privacy-test.log")


def find_iso():
    env = os.environ.get("ISO")
    if env:
        return env
    found = sorted(glob.glob(os.path.join(WORKSPACE, "iso", "xfce",
                                          "goonros-xfce-dinit-*.iso")))
    if not found:
        raise SystemExit("no ISO found under iso/xfce/; set ISO=...")
    return found[-1]


def iso_label(iso):
    return os.environ.get("ISO_LABEL", "GOONROS_202611")


def prepare_boot_files(iso):
    os.makedirs(DATA, exist_ok=True)
    if (os.path.exists(KERNEL) and os.path.exists(INITRD)
            and os.path.getmtime(INITRD) >= os.path.getmtime(iso)):
        return
    out = os.path.join(DATA, "isoboot")
    subprocess.check_call(["rm", "-rf", out])
    os.makedirs(out)
    for member in ("vmlinuz-x86_64", "intel-ucode.img", "amd-ucode.img",
                   "initramfs-x86_64.img"):
        subprocess.check_call([
            "xorriso", "-osirrox", "on", "-indev", iso,
            "-extract", "/boot/" + member, os.path.join(out, member),
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with open(KERNEL, "wb") as dst:
        with open(os.path.join(out, "vmlinuz-x86_64"), "rb") as src:
            dst.write(src.read())
    with open(INITRD, "wb") as dst:
        for member in ("intel-ucode.img", "amd-ucode.img",
                       "initramfs-x86_64.img"):
            with open(os.path.join(out, member), "rb") as src:
                dst.write(src.read())


ISO = find_iso()
prepare_boot_files(ISO)
LABEL = iso_label(ISO)

QEMU = [
    "qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-m", "3072",
    "-smp", "2", "-display", "none", "-vga", "std",
    "-monitor", "none", "-serial", "stdio", "-no-reboot",
    "-kernel", KERNEL, "-initrd", INITRD,
    "-append", "label=%s overlay=livefs console=tty0 "
               "console=ttyS0,115200 init=/bin/sh" % LABEL,
    "-cdrom", ISO, "-boot", "d",
    "-nic", "user,model=virtio-net-pci",
]


class VM:
    def __init__(self):
        self.p = subprocess.Popen(QEMU, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, bufsize=0)
        self.buf = b""
        self.pos = 0
        self.log = open(LOG, "wb")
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
                # The emulated UART can drop buffered input while the guest is
                # busy (e.g. right after a service restart); resend the marker.
                self.send(tagline)

    def login(self, user="goonros", password="goonros"):
        self.wait("login:", timeout=240)
        self.line(user, 1.0)
        self.wait("Password:", timeout=60)
        self.line(password, 1.5)
        time.sleep(2)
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


def main():
    vm = VM()
    try:
        print("\n===== PHASE A: shell, system mode, serial getty, dinit =====")
        vm.wait("Mounting /run/artix/cowspace", timeout=240)
        time.sleep(4)
        setup = [
            "mount -t proc proc /proc 2>/dev/null",
            "mkdir -p /var/log/dinit /run",
            "printf 'TOR_MODE=system\\nI2P=on\\nI2P_DIRECT_IN_SYSTEM_MODE=no\\n' "
            "> /etc/privacy/privacy.conf",
            "cp /etc/dinit.d/getty@tty1 /etc/dinit.d/getty@ttyS0",
            "sed -i 's/tty1/ttyS0/g' /etc/dinit.d/getty@ttyS0",
            "printf 'GETTY_BAUD=115200\\n' > /etc/dinit.d/config/agetty-ttyS0.conf",
            "printf '#!/bin/sh\\nACTIVE_CONSOLES=\"/dev/tty[1-6] /dev/ttyS0\"\\n' "
            "> /etc/dinit.d/config/console.conf",
            "cat /etc/privacy/privacy.conf",
            "echo PHASE-A-DONE",
        ]
        for c in setup:
            vm.line(c, 0.4)
        vm.wait("PHASE-A-DONE", timeout=60)
        time.sleep(1)
        vm.line("exec /sbin/dinit")
        print("\n===== PHASE B: dinit boot (system mode from boot) =====")
        vm.login()

        print("\n===== T1: mode applied at boot =====")
        vm.sh("echo ===T1===; sudo privacy-mode status")
        vm.sh("sudo cat /var/log/dinit/privacy-net.log")
        vm.sh("sudo nft list table inet privacy")
        vm.sh("sudo dinitctl list | grep -E 'privacy|tor|i2pd|connman'")

        print("\n===== T2: tor is loopback-only, firewall active =====")
        vm.sh("echo ===T2===; sudo ss -lantup | grep -E '9040|9050|5353'")
        vm.sh("sudo ss -lntup | awk 'NR>1 {print $5}' | grep -c '^0.0.0.0:' "
              "|| true")
        vm.sh("sudo ss -lunp | grep ':53 ' || echo 'no local DNS listener'")
        vm.sh("pgrep -af connmand")

        print("\n===== T3: wait for bootstrap =====")
        vm.sh("for i in $(seq 1 90); do "
              "sudo grep -q 'Bootstrapped 100' /var/log/dinit/tor.log && break; "
              "sleep 2; done; sudo grep 'Bootstrapped' /var/log/dinit/tor.log | tail -n 3",
              timeout=240)

        print("\n===== T4: DNS + transparent TCP through Tor =====")
        vm.sh("echo ===T4===; cat /etc/resolv.conf; ls -l /etc/resolv.conf")
        vm.sh("grep -q '^nameserver ' /etc/resolv.conf && echo resolv-ok")
        vm.sh("timeout 30 getent hosts torproject.org; echo getent-rc=$?")
        vm.sh("timeout 90 curl -sS https://check.torproject.org/api/ip; echo curl-rc=$?",
              timeout=120)
        vm.sh("timeout 60 curl -sS http://ifconfig.me/ip; echo plain-rc=$?")
        vm.sh("timeout 60 curl -sS -o /dev/null -w 'example=%{http_code}\\n' "
              "http://example.com; echo ex-rc=$?")

        print("\n===== T5: leak checks =====")
        vm.sh("echo ===T5===; timeout 20 curl -6 -sS https://check.torproject.org/api/ip; "
              "echo ipv6-rc=$?")
        vm.sh("ping -c1 -W3 8.8.8.8; echo icmp-rc=$?")
        vm.sh("ping -c1 -W3 10.0.2.2; echo lan-rc=$?")
        vm.sh("timeout 10 nslookup torproject.org 8.8.8.8 2>/dev/null; echo nslookup-rc=$?")
        vm.sh("sudo nft list ruleset")

        print("\n===== T6: browsers mode removes the firewall =====")
        vm.sh("echo ===T6===; sudo privacy-mode set TOR_MODE browsers")
        vm.sh("sudo privacy-mode status; sudo nft list table inet privacy")
        vm.sh("timeout 30 getent hosts torproject.org; echo getent-rc=$?")
        vm.sh("timeout 40 curl -sS http://ifconfig.me/ip; echo direct-rc=$?")

        print("\n===== T7: back to system mode + i2p toggle =====")
        vm.sh("echo ===T7===; sudo privacy-mode set TOR_MODE system")
        vm.sh("sudo privacy-mode set I2P_DIRECT_IN_SYSTEM_MODE yes")
        vm.sh("sudo nft list chain inet privacy nat_out; sudo dinitctl status i2pd")
        vm.sh("sudo privacy-mode set I2P_DIRECT_IN_SYSTEM_MODE no")
        vm.sh("sudo privacy-mode set I2P off; sudo dinitctl status i2pd")
        vm.sh("sudo privacy-mode set I2P on")

        print("\n===== T8: failure isolation =====")
        vm.sh("echo ===T8===; sudo privacy-mode flush")
        vm.sh("sudo chmod -x /usr/bin/nft")
        vm.sh("sudo dinitctl restart privacy-net; echo restarted")
        vm.sh("sudo dinitctl status privacy-net; sudo dinitctl status connmand")
        vm.sh("timeout 15 curl -sS -o /dev/null -w 'net=%{http_code}\\n' http://example.com")
        vm.sh("sudo cat /var/log/dinit/privacy-net.log")
        vm.sh("sudo chmod +x /usr/bin/nft; sudo privacy-mode apply; "
              "sudo privacy-mode status")
        vm.sh("timeout 30 getent hosts torproject.org; echo getent-rc=$?")
        vm.sh("timeout 60 curl -sS https://check.torproject.org/api/ip; echo curl-rc=$?",
              timeout=90)

        print("\n===== T9: GUI writes the config (fake zenity) =====")
        vm.sh("echo ===T9===; mkdir -p /tmp/fakebin; cat > /tmp/fakebin/zenity "
              "<<'EOF'\n#!/bin/sh\ncase \"$*\" in\n"
              "  *--radiolist*) echo system ;;\n"
              "  *--question*) : ;;\n"
              "  *--checklist*) echo \"I2P\" ;;\n"
              "  *--info*) echo \"INFO: $*\" ;;\n"
              "esac\nexit 0\nEOF\nchmod +x /tmp/fakebin/zenity; "
              "PATH=/tmp/fakebin:$PATH privacy-settings")
        vm.sh("grep -v '^#' /etc/privacy/privacy.conf | grep .")
        vm.sh("sudo privacy-mode status")

        print("\n===== T10: file modes and sudoers =====")
        vm.sh("ls -l /usr/local/bin/privacy-mode /usr/local/bin/privacy-settings "
              "/etc/privacy/privacy.conf /etc/dinit.d/privacy-net "
              "/etc/dinit.d/connmand /etc/connman/main.conf /etc/tor/torrc")
        vm.sh("sudo ls -l /etc/sudoers.d/20-privacy; "
              "sudo visudo -cf /etc/sudoers.d/20-privacy")
        vm.sh("sudo su -s /bin/sh goonros -c 'sudo -n /usr/local/bin/privacy-mode get TOR_MODE'")

        print("\n===== DONE =====")
        vm.log.write(b"\n#### sync; sudo poweroff\n")
        vm.log.flush()
        vm.send("sync; sudo poweroff\n")
        try:
            vm.p.wait(timeout=90)
        except subprocess.TimeoutExpired:
            print("!! VM did not power off")
    finally:
        vm.close()


if __name__ == "__main__":
    main()
