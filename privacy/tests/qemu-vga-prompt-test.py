#!/usr/bin/env python3
"""Check *where* the LUKS passphrase prompt appears: VGA console or serial.

Motivation: the ISO built on 2026-11-10 18:14 (and therefore the flashed stick)
carried a grub cmdline of ``... console=ttyS0,115200`` with no ``console=tty0``.
The last ``console=`` wins, so ``/dev/console`` -- which the initramfs hook
writes its prompts to and reads the passphrase from -- became the serial port.
On a PC whose 16550A has no connector, writes go into the void and the
``read`` blocks forever: GRUB disappears and nothing ever happens on screen.

This test has two phases, both on a throw-away image built from the ISO with a
LUKS2 ``GOONROS_PERSIST`` partition appended (same layout as the real stick):

  REPRO  boots the ISO kernel with the OLD cmdline (serial only) and a serial
         port that is present but never answers (``-serial file:``), i.e. the
         exact situation on the user's PC.  Expected: the hook asks for the
         passphrase on ttyS0 (visible in the serial log), the VGA screen shows
         no passphrase, and the boot never finishes.
  FIXED  boots the very same image through the ISO's own GRUB menu, so the
         cmdline really comes from /boot/grub/kernels.cfg inside the built ISO.
         Expected: the prompt is readable on the VGA console, the passphrase
         typed on the emulated keyboard unlocks p3 (checked on the host: the
         overlay directory appears on the unlocked filesystem), and the serial
         log still shows kernel messages, i.e. serial was not lost.

Needs root (loop devices, LUKS mapper, QEMU/KVM).  Test passphrase:
testpass123 (override with PASS=).  Uses KEEP=1 to rebuild the image anyway.

Usage:
    sudo python3 privacy/tests/qemu-vga-prompt-test.py [ISO=/path/to.iso]
    MENU_DOWN=2     how many Down presses select the boot entry (default 3)
    PHASE=repro|fixed   run only one phase
"""

import gzip
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.dirname(os.path.dirname(HERE))
BASE = os.environ.get("BASE", "/tmp/opencode/vga-prompt")
ISO = os.environ.get("ISO")
PASS = os.environ.get("PASS", "testpass123")
KEY_FILE = os.path.join(BASE, "vga-test.key")
IMG = os.path.join(BASE, "vga-prompt.img")
MAPPER = "vga_persist_check"
P3_MIB = 768
MENU_DOWN = int(os.environ.get("MENU_DOWN", "3"))
PHASE = os.environ.get("PHASE", "both")
FONT = "/usr/share/kbd/consolefonts/default8x16.psfu.gz"

results = []


def report(name, ok, detail=""):
    results.append((name, ok, detail))
    print(("  PASS " if ok else "  FAIL ") + name + ((" -- " + detail) if detail else ""),
          flush=True)
    return ok


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(2)


def run(*cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def find_iso():
    if ISO:
        return ISO
    found = [p for p in
             (os.path.join(WORKSPACE, "iso", "xfce", f)
              for f in os.listdir(os.path.join(WORKSPACE, "iso", "xfce"))
              if f.startswith("goonros-xfce-dinit-") and f.endswith(".iso"))]
    if not found:
        fail("no ISO under iso/xfce/; set ISO=...")
    return max(found, key=os.path.getmtime)


def volume_id(iso):
    out = subprocess.check_output(["xorriso", "-indev", iso, "-pvd_info"],
                                  text=True, stderr=subprocess.DEVNULL)
    for line in out.splitlines():
        if line.startswith("Volume Id"):
            return line.split(":", 1)[1].strip()
    fail(f"cannot read the label of {iso}")


def extract_boot(iso):
    """Kernel + microcode+initramfs, and /boot/grub/kernels.cfg."""
    os.makedirs(BASE, exist_ok=True)
    out = os.path.join(BASE, "isoboot")
    kernel = os.path.join(BASE, "kernel")
    initrd = os.path.join(BASE, "initrd.img")
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    for member in ("vmlinuz-x86_64", "intel-ucode.img", "amd-ucode.img",
                   "initramfs-x86_64.img", "grub/kernels.cfg"):
        subprocess.check_call([
            "xorriso", "-osirrox", "on", "-indev", iso, "-extract",
            "/boot/" + member, os.path.join(out, os.path.basename(member)),
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.copyfile(os.path.join(out, "vmlinuz-x86_64"), kernel)
    with open(initrd, "wb") as dst:
        for member in ("intel-ucode.img", "amd-ucode.img",
                       "initramfs-x86_64.img"):
            with open(os.path.join(out, member), "rb") as src:
                shutil.copyfileobj(src, dst)
    cfg = os.path.join(out, "kernels.cfg")
    return kernel, initrd, cfg


def build_image(iso):
    """ISO at offset 0 + LUKS2 p3 appended, like privacy/flash-usb.sh."""
    if os.path.exists(IMG) and os.environ.get("REBUILD") != "1":
        print(f"Reusing {IMG}", flush=True)
        return
    os.makedirs(BASE, exist_ok=True)
    if os.path.exists(IMG):
        os.unlink(IMG)
    with open(KEY_FILE, "wb") as f:
        f.write(PASS.encode())          # verbatim, no trailing newline
    size = os.path.getsize(iso) + P3_MIB * 1024 ** 2
    print(f"Creating {size // 1024 ** 3} GiB image...", flush=True)
    with open(IMG, "wb") as f:
        f.truncate(size)
    loop = subprocess.check_output(["losetup", "-fP", "--show", IMG],
                                   text=True).strip()
    try:
        run("dd", f"if={iso}", f"of={loop}", "bs=4M", "conv=fsync", "status=none")
        run("partprobe", loop)
        time.sleep(1)
        start = ((os.path.getsize(iso) + 1048575) // 1048576) * 2048
        print(f"Appending p3 at sector {start}", flush=True)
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
        run("dd", "if=/dev/zero", f"of={part}", "bs=1M", "count=256",
            "conv=fsync", "status=none")
        run("cryptsetup", "luksFormat", "--type", "luks2",
            "--label", "GOONROS_PERSIST", "--cipher", "aes-xts-plain64",
            "--key-size", "512", "--hash", "sha512", "--pbkdf", "argon2id",
            "--pbkdf-memory", "262144", "--iter-time", "2000",
            "--key-file", KEY_FILE, part)
        run("cryptsetup", "open", "--key-file", KEY_FILE, part, "vga_setup")
        try:
            run("mkfs.ext4", "-q", "-L", "GOONROS_FS", "-m", "1",
                "-E", "lazy_itable_init=0,lazy_journal_init=0",
                "/dev/mapper/vga_setup")
        finally:
            run("cryptsetup", "close", "vga_setup")
    finally:
        subprocess.call(["losetup", "-d", loop])


# --------------------------------------------------------------------------
# console text decoding: exact bitmap match against the kernel's 8x16 font
# --------------------------------------------------------------------------
def load_font():
    data = gzip.open(FONT, "rb").read()
    if data[:4] == b"\x72\xb5\x4a\x86":                      # PSF2
        headersize = int.from_bytes(data[8:12], "little")
        charsize = int.from_bytes(data[20:24], "little")
        height = int.from_bytes(data[24:28], "little")
        width = int.from_bytes(data[28:32], "little")
        off = headersize
    elif data[:2] == b"\x36\x04":                            # PSF1
        charsize = height = data[3]
        width, off = 8, 4
    else:
        fail("unknown console font format")
    glyphs = []
    for i in range(256):
        chunk = data[off + i * charsize: off + (i + 1) * charsize]
        val = 0
        for y in range(height):
            for x in range(width):
                val = (val << 1) | ((chunk[y] >> (7 - x)) & 1)
        glyphs.append(val)
    return glyphs, width, height


GLYPHS, GW, GH = load_font()


def console_text(ppm):
    """Decode a text-mode screendump, or None when the screen is graphical."""
    img = Image.open(ppm).convert("L")
    W, H = img.size
    colours = img.convert("RGB").getcolors(65536)
    if colours is not None and len(colours) > 64:
        return None                      # desktop/wallpaper, not a console
    if W % GW or H % GH:
        return None
    px = img.load()
    lines = []
    for ry in range(H // GH):
        chars = []
        for cx in range(W // GW):
            val = 0
            for y in range(GH):
                for x in range(GW):
                    val = (val << 1) | (1 if px[cx * GW + x, ry * GH + y] > 85 else 0)
            if val == 0:
                chars.append(" ")
                continue
            best, dist = "?", 1 << 30
            for gi in range(32, 127):
                d = (val ^ GLYPHS[gi]).bit_count()
                if d < dist:
                    best, dist = chr(gi), d
            chars.append(best)
        lines.append("".join(chars).rstrip())
    return "\n".join(lines)


def norm(text):
    return " ".join(text.lower().split())


# --------------------------------------------------------------------------
class VM:
    def __init__(self, name, args, serial_file):
        os.makedirs(BASE, exist_ok=True)
        self.dir = os.path.join(BASE, name)
        shutil.rmtree(self.dir, ignore_errors=True)
        os.makedirs(self.dir)
        self.serial_file = serial_file
        self.sock = os.path.join(self.dir, "mon.sock")
        self.log = open(os.path.join(self.dir, "qemu.log"), "wb")
        self.shots = 0
        cmd = ["qemu-system-x86_64", "-m", "2048", "-smp", "2",
               "-display", "none", "-vga", "std",
               "-no-reboot", "-monitor", f"unix:{self.sock},server,nowait",
               "-serial", f"file:{self.serial_file}"]
        if os.access("/dev/kvm", os.R_OK | os.W_OK):
            cmd += ["-enable-kvm", "-cpu", "host"]
        else:
            cmd += ["-cpu", "max"]
        cmd += args
        print("+", " ".join(cmd), flush=True)
        self.p = subprocess.Popen(cmd, stdout=self.log, stderr=self.log)
        self.mon = self._connect()

    def _connect(self):
        for _ in range(100):
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(self.sock)
                s.settimeout(0.5)
                try:
                    s.recv(65536)
                except (socket.timeout, ConnectionResetError):
                    pass
                return s
            except (FileNotFoundError, ConnectionRefusedError):
                if self.p.poll() is not None:
                    self.log.flush()
                    with open(os.path.join(self.dir, "qemu.log")) as f:
                        fail("QEMU exited at startup:\n" + f.read()[-800:])
                time.sleep(0.2)
        fail("QEMU monitor socket never appeared")

    def cmd(self, c):
        self.mon.sendall((c + "\n").encode())
        time.sleep(0.15)
        try:
            return self.mon.recv(65536).decode(errors="replace")
        except socket.timeout:
            return ""

    def key(self, *keys, delay=0.15):
        for k in keys:
            self.cmd("sendkey " + k)
            time.sleep(delay)

    def type(self, text):
        for ch in text:
            self.key(ch)
        self.key("ret")

    def shot(self, tag=None):
        self.shots += 1
        tag = tag or f"{self.shots:02d}"
        path = os.path.join(self.dir, f"{tag}.ppm")
        self.cmd(f"screendump {path}")
        time.sleep(0.3)
        return path

    def screen(self, tag=None):
        return console_text(self.shot(tag)) or ""

    def wait_text(self, needle, timeout=120, tag="wait"):
        """Wait until the VGA screen contains needle (word-wrapped tolerant)."""
        want = norm(needle)
        deadline = time.time() + timeout
        last = ""
        while time.time() < deadline:
            if self.p.poll() is not None:
                return False, last
            text = self.screen(tag)
            last = text
            if want in norm(text):
                return True, text
            time.sleep(1.0)
        return False, last

    def serial(self):
        try:
            with open(self.serial_file, "rb") as f:
                return f.read().decode("utf-8", "replace")
        except FileNotFoundError:
            return ""

    def close(self):
        if self.p.poll() is None:
            self.cmd("quit")
            try:
                self.p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.p.kill()
        self.log.close()


# --------------------------------------------------------------------------
def phase_repro(kernel, initrd, label):
    """Old cmdline: console=ttyS0 only, serial present but never answering."""
    print("\n===== REPRO: old cmdline (serial only), dead serial port =====")
    serial = os.path.join(BASE, "serial-repro.log")
    if os.path.exists(serial):
        os.unlink(serial)
    cmdline = (f"x86_64 lang=en_US keytable=us tz=UTC label={label} "
               f"overlay=livefs console=ttyS0,115200")
    print("cmdline:", cmdline, flush=True)
    vm = VM("repro", ["-drive", f"file={IMG},format=raw,if=virtio",
                      "-kernel", kernel, "-initrd", initrd,
                      "-append", cmdline], serial)
    try:
        time.sleep(45)
        text = vm.screen("at-45s")
        ser = vm.serial()
        alive = vm.p.poll() is None
        report("REPRO: the hook asks for the passphrase on ttyS0",
               "Passphrase (1/3)" in ser,
               "serial log has the prompt" if "Passphrase (1/3)" in ser
               else "serial log has no prompt")
        report("REPRO: nothing about the passphrase reaches the VGA console",
               "passphrase" not in norm(text),
               "VGA screen text: %r" % (text.strip()[:120] or "(empty)"))
        report("REPRO: the boot hangs instead of skipping persistence",
               alive and "booting without persistent" not in ser.lower(),
               "QEMU alive=%s" % alive)
        print("  ... serial log tail:", flush=True)
        for line in ser.strip().splitlines()[-6:]:
            print("      " + line)
        print("  ... screendump:", os.path.join(vm.dir, "at-45s.ppm"), flush=True)
    finally:
        vm.close()


def phase_fixed(label):
    """Real shipped cmdline, through the ISO's own GRUB menu."""
    print("\n===== FIXED: boot the image through its own GRUB menu =====")
    serial = os.path.join(BASE, "serial-fixed.log")
    for p in (serial,):
        if os.path.exists(p):
            os.unlink(p)
    argv = ["-drive", f"file={IMG},format=raw,if=virtio", "-boot", "c"]
    vm = VM("fixed", argv, serial)
    ok = True
    try:
        # Wait for the GRUB menu (graphical gfxterm, so no console text).
        print("waiting for the GRUB menu...", flush=True)
        time.sleep(12)
        vm.shot("menu")
        # default entry is the keymap submenu (default=2); Down x MENU_DOWN
        # reaches "From CD/DVD/ISO" / "From Stick/HDD", which share a cmdline.
        candidates = [MENU_DOWN] + [n for n in (3, 2, 4) if n != MENU_DOWN]
        found = False
        for attempt, downs in enumerate(candidates, 1):
            print(f"attempt {attempt}: Down x{downs} + Enter", flush=True)
            for _ in range(downs):
                vm.key("down")
            vm.key("ret")
            found, text = vm.wait_text("Passphrase", timeout=35,
                                       tag=f"try{attempt}")
            if found:
                print("  VGA shows the passphrase prompt:", flush=True)
                print("  " + text.strip().replace("\n", "\n  "), flush=True)
                break
            print(f"  no prompt yet; screen was {text.strip()[:80]!r}", flush=True)
            vm.key("esc", "esc")       # leave a submenu if we landed in one
            time.sleep(2)
        ok &= report("FIXED: passphrase prompt is visible on the VGA console",
                     found, f"entry after Down x{candidates[attempt - 1]}")
        if not found:
            return False

        prompt_shot = os.path.join(vm.dir, f"try{attempt}.ppm")
        # The keymap inside the initramfs is sk-qwertz; these characters are
        # identical in qwertz and qwerty (no y/z), so sendkey is safe.
        print("typing the passphrase on the emulated keyboard...", flush=True)
        vm.type(PASS)
        # The unlock message is on screen only for a moment (the boot goes on to
        # dinit and the desktop), so do not turn a missed screenshot into a
        # failure.  Poll for the message, a graphical screen (boot reached the
        # desktop) or the end of the VM.
        seen_unlock = False
        saw_desktop = False
        deadline = time.time() + 150
        while time.time() < deadline:
            if vm.p.poll() is not None:
                break
            shot = vm.shot("after")
            text = console_text(shot)
            if text is None:
                saw_desktop = True
                print("  screen is now graphical (boot reached the desktop)",
                      flush=True)
                time.sleep(3)
                break
            if "unlocked" in norm(text) or "persistent overlay" in norm(text):
                seen_unlock = True
                print("  " + text.strip().replace("\n", "\n  ")[:400], flush=True)
                time.sleep(4)
                break
            time.sleep(1)
        print("  note: 'unlocked' text caught on screen: %s" % seen_unlock,
              flush=True)
        ok &= report("FIXED: the guest booted on with the typed passphrase",
                     seen_unlock or saw_desktop,
                     "unlock message seen" if seen_unlock else
                     ("desktop reached" if saw_desktop else "no progress"))

        ser = vm.serial()
        klines = [l for l in ser.splitlines()
                  if re.match(r"^\[\s*\d+\.\d+\]", l)]
        report("FIXED: the serial console is still registered (kernel messages)",
               bool(klines), "%d kernel line(s), %d bytes on serial"
               % (len(klines), len(ser)))
        report("FIXED: the passphrase prompt itself is NOT on the serial port",
               "Passphrase (" not in ser,
               "serial carries kernel output only, VGA has the prompt")
        if klines:
            print("  serial sample: " + klines[-1][:110], flush=True)
    finally:
        vm.close()
    return ok


def check_unlocked_image():
    """Host side: the overlay directory exists on the unlocked p3."""
    print("\n===== host check: was p3 really used? =====")
    loop = subprocess.check_output(["losetup", "-fP", "--show", IMG],
                                   text=True).strip()
    mnt = os.path.join(BASE, "mnt")
    shutil.rmtree(mnt, ignore_errors=True)
    os.makedirs(mnt)
    ok = False
    detail = ""
    try:
        part = f"{loop}p3"
        subprocess.check_call(["cryptsetup", "open", "--key-file", KEY_FILE,
                               part, MAPPER], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
        try:
            subprocess.check_call(["mount", f"/dev/mapper/{MAPPER}", mnt])
            try:
                upper = os.path.join(mnt, "persistent_artix", "overlayfs",
                                     "upper")
                ok = os.path.isdir(upper)
                n = sum(len(f) for _, _, f in os.walk(upper)) if ok else 0
                detail = (f"persistent_artix/overlayfs/upper exists, {n} files"
                          if ok else "no persistent_artix/overlayfs/upper")
                dumpe2fs = subprocess.run(
                    ["dumpe2fs", "-h", f"/dev/mapper/{MAPPER}"],
                    capture_output=True, text=True).stdout
                for line in dumpe2fs.splitlines():
                    if line.startswith(("Last mount time", "Filesystem state")):
                        print("  " + line.strip(), flush=True)
            finally:
                subprocess.call(["umount", mnt])
        finally:
            subprocess.call(["cryptsetup", "close", MAPPER])
    finally:
        subprocess.call(["losetup", "-d", loop])
    return report("FIXED: passphrase typed on the VGA console really unlocked p3 "
                  "(host check)", ok, detail)


def main():
    iso = find_iso()
    label = volume_id(iso)
    print(f"ISO:   {iso}")
    print(f"label: {label}")
    print(f"image: {IMG}")
    os.makedirs(BASE, exist_ok=True)
    kernel, initrd, cfgfile = extract_boot(iso)
    with open(cfgfile) as f:
        for line in f:
            if "for kopt" in line:
                print("built kernels.cfg:", line.strip(), flush=True)
    build_image(iso)

    if PHASE in ("both", "repro"):
        phase_repro(kernel, initrd, label)
    if PHASE in ("both", "fixed"):
        if not phase_fixed(label):
            print("\n===== FIXED PHASE FAILED =====", flush=True)
        else:
            check_unlocked_image()

    print("\n===== SUMMARY =====")
    for name, ok, detail in results:
        print(("PASS " if ok else "FAIL ") + name)
    failed = [n for n, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    if failed:
        print("FAILED:", ", ".join(failed))
        return 1
    print(">>> VGA PROMPT TEST PASSED <<<")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
