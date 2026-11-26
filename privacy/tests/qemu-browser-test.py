#!/usr/bin/env python3
"""Launch the I2P and Tor browsers inside the live ISO and check their routing.

The VM boots the normal dinit path with a serial getty, like
qemu-privacy-test.py, but leaves the default config alone: TOR_MODE=browsers,
I2P=on, I2P_DIRECT_IN_SYSTEM_MODE=no.  i2pd must therefore be running and its
HTTP proxy must listen on 127.0.0.1:4444.

Checks:
  B1  files, profile prefs, policies and the I2P menu entry are present;
  B2  LibreWolf really starts with the isolated I2P profile (headless
      screenshot); the launcher seeds user.js once and later launches preserve
      a user edit instead of overwriting it;
  B3  the launcher passes the dedicated profile and --no-remote;
  B4  torbrowser-privacy launches the per-user bundle torbrowser-launcher
      installs, with TOR_SKIP_LAUNCH only in system mode;
  B5  a missing bundle falls back to torbrowser-launcher;
  B7b I2P Search is rendered in the real I2P app tree with a fresh profile
      (headless screenshot) and requested directly through the proxy, where
      the result page must contain result blocks; the fresh profile avoids
      the stale lock left by B2b's timed-out clearnet run; an upstream outage
      is reported but does not fail the suite;
  B6  the I2P browser refuses to start when i2pd is not running;
  B7  i2pd really reaches I2P: reseed delivered router infos (netDb >= 25
      and no "Give up"), the router console shows known routers, a non
      Unknown network status and at least one established tunnel, and
      http://stats.i2p loads (HTTP 200 with a body) through
      127.0.0.1:4444.  B7 polls for up to 10 minutes and FAILS the suite
      (exit status 1) if I2P is not reachable.  It runs before B6 so that
      i2pd has had the whole boot to build tunnels (B6 stops it).

Note on B7 and reseed logging: i2pd 3.0.0 logs reseed *failures*
("Reseed: SU3 download failed", "Give up") but has no success line at the
default log level, so the positive evidence is the router infos that the
reseed actually wrote into /var/lib/i2pd/netDb plus the console counts
built from them; the reseed log lines are printed as supporting evidence.

The Tor Browser bundle itself is not downloaded here (that needs the network
and is done by torbrowser-launcher on first use), so B4/B5 use a stub at the
exact path the launcher uses.  B2 does launch the real LibreWolf binary.

Usage:
    python3 privacy/tests/qemu-browser-test.py [ISO=/path/to.iso]
"""
import glob
import os
import re
import select
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.dirname(os.path.dirname(HERE))
BASE = os.environ.get("BASE", "/tmp/opencode")
DATA = os.path.join(BASE, "browser-test")
KERNEL = os.path.join(DATA, "kernel")
INITRD = os.path.join(DATA, "initrd.img")
LOG = os.path.join(BASE, "browser-test.log")


def find_iso():
    env = os.environ.get("ISO")
    if env:
        return env
    found = sorted(glob.glob(os.path.join(WORKSPACE, "iso", "xfce",
                                          "goonros-xfce-dinit-*.iso")))
    if not found:
        raise SystemExit("no ISO found under iso/xfce/; set ISO=...")
    return found[-1]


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
LABEL = os.environ.get("ISO_LABEL", "GOONROS_202611")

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

    def probe(self, cmd, marker="I2PSTAT ", timeout=150):
        """Send one command and return the rest of its unique marker line."""
        self.send(cmd + "\n")
        self.wait(marker, timeout=timeout)
        return self.read_line()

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


# One guest-side probe printing a single machine-readable line.  It reports
# what the reseed actually delivered (netDb router files), what the router
# console says (routers, network status, established tunnels) and whether a
# real .i2p page comes back through i2pd's HTTP proxy.
I2P_PROBE = (
    'NETDB=$(sudo find /var/lib/i2pd/netDb -type f 2>/dev/null | wc -l); '
    'HP=$(curl -s --max-time 10 http://127.0.0.1:7070/ '
    '| sed "s/<[^>]*>/ /g" | tr -s " \\n" " "); '
    'RT=$(echo "$HP" | grep -oE "Routers: [0-9]+" | grep -oE "[0-9]+" | head -1); '
    'NS=$(echo "$HP" | grep -oE "Network status: *[A-Za-z]+" '
    '| grep -oE "[A-Za-z]+$" | head -1); '
    'CT=$(echo "$HP" | grep -oE "Client Tunnels: [0-9]+" '
    '| grep -oE "[0-9]+" | head -1); '
    'TE=$(curl -s --max-time 10 "http://127.0.0.1:7070/?page=i2p_tunnels" '
    '| grep -c "class=\\"tunnel established\\""); '
    'HC=$(curl -s --max-time 45 -x http://127.0.0.1:4444 http://stats.i2p '
    '-o /tmp/i2p-stats.out -w "%{http_code}"); '
    'SZ=$(wc -c < /tmp/i2p-stats.out 2>/dev/null || echo 0); '
    'RD=$(sudo grep -c "Reseed: SU3 download failed" '
    '/var/log/dinit/i2pd.log 2>/dev/null || echo 0); '
    'GU=$(sudo grep -c "Reseed: Failed to reseed from servers. Give up" '
    '/var/log/dinit/i2pd.log 2>/dev/null || echo 0); '
    'echo "I2PSTAT netdb=$NETDB routers=$RT status=$NS client=$CT '
    'established=$TE http=$HC size=$SZ su3fail=$RD giveup=$GU"'
)


def _num(vals, key):
    try:
        return int(vals.get(key) or 0)
    except ValueError:
        return 0


def wait_for_i2p(vm, timeout=600):
    """Poll until reseed, console and proxy all prove I2P works."""
    print("polling up to %ds; PASS needs router infos from reseed, a built "
          "tunnel and stats.i2p HTTP 200 through 127.0.0.1:4444" % timeout)
    start = time.time()
    vals = {}
    while True:
        line = vm.probe(I2P_PROBE)
        vals = dict(re.findall(r"(\w+)=(\S*)", line))
        elapsed = int(time.time() - start)
        reseed_ok = _num(vals, "netdb") >= 25 and _num(vals, "giveup") == 0
        console_ok = (_num(vals, "routers") >= 25
                      and vals.get("status") not in ("", "Unknown")
                      and (_num(vals, "client") >= 1
                           or _num(vals, "established") >= 1))
        proxy_ok = vals.get("http") == "200" and _num(vals, "size") > 100
        print("[%3ds] netdb=%-4s routers=%-4s status=%-10s client=%-3s "
              "proxy=%s/%sB  -> reseed=%s console=%s i2p=%s" % (
                  elapsed, vals.get("netdb"), vals.get("routers"),
                  vals.get("status"), vals.get("client"),
                  vals.get("http"), vals.get("size"),
                  "ok" if reseed_ok else "wait",
                  "ok" if console_ok else "wait",
                  "ok" if proxy_ok else "wait"))
        if elapsed % 90 < 25:
            vm.sh("sudo grep -i reseed /var/log/dinit/i2pd.log | tail -4")
        if reseed_ok and console_ok and proxy_ok:
            print("B7 result: I2P reachable after %ds "
                  "(netdb=%s routers=%s client_tunnels=%s status=%s)" % (
                      elapsed, vals.get("netdb"), vals.get("routers"),
                      vals.get("client"), vals.get("status")))
            vm.sh("echo 'stats.i2p body:'; sed 's/<[^>]*>/ /g' "
                  "/tmp/i2p-stats.out | tr -s ' \\n' ' ' | head -c 200")
            return True
        if elapsed >= timeout:
            print("B7 result: I2P NOT reachable after %ds "
                  "(netdb=%s routers=%s tunnels=%s status=%s http=%s)" % (
                      elapsed, vals.get("netdb"), vals.get("routers"),
                      vals.get("established"), vals.get("status"),
                      vals.get("http")))
            vm.sh("sudo grep -iE 'reseed|NetDb' /var/log/dinit/i2pd.log "
                  "| tail -12")
            vm.sh("sed 's/<[^>]*>/ /g' /tmp/i2p-stats.out "
                  "| tr -s ' \\n' ' ' | head -c 300")
            return False
        time.sleep(15)


def main():
    vm = VM()
    try:
        print("\n===== PHASE A: shell, serial getty, normal dinit boot =====")
        vm.wait("Mounting /run/artix/cowspace", timeout=240)
        time.sleep(4)
        setup = [
            "mount -t proc proc /proc 2>/dev/null",
            "mkdir -p /var/log/dinit /run",
            "cp /etc/dinit.d/getty@tty1 /etc/dinit.d/getty@ttyS0",
            "sed -i 's/tty1/ttyS0/g' /etc/dinit.d/getty@ttyS0",
            "printf 'GETTY_BAUD=115200\\n' > /etc/dinit.d/config/agetty-ttyS0.conf",
            "printf '#!/bin/sh\\nACTIVE_CONSOLES=\"/dev/tty1 /dev/ttyS0\"\\n' "
            "> /etc/dinit.d/config/console.conf",
            "cat /etc/privacy/privacy.conf",
            "echo PHASE-A-DONE",
        ]
        for c in setup:
            vm.line(c, 0.4)
        vm.wait("PHASE-A-DONE", timeout=60)
        time.sleep(1)
        vm.line("exec /sbin/dinit")
        print("\n===== PHASE B: dinit boot (browsers mode, I2P on) =====")
        vm.login()

        print("\n===== B0: i2pd and its HTTP proxy are up =====")
        vm.sh("echo ===B0===; sudo privacy-mode status")
        vm.sh("for i in $(seq 1 60); do "
              "sudo ss -ltn | grep -q '127.0.0.1:4444 ' && break; sleep 2; "
              "done; sudo ss -ltn | grep 4444; pgrep -af i2pd")

        print("\n===== B1: files, profile prefs and menu entry =====")
        vm.sh("echo ===B1===; ls -l /usr/local/bin/librewolf-i2p "
              "/usr/local/bin/i2p-browser "
              "/usr/local/bin/torbrowser-privacy "
              "/usr/share/goonr/librewolf-i2p/user.js "
              "/usr/share/goonr/librewolf-i2p/policies.json "
              "/usr/share/applications/librewolf-i2p.desktop "
              "/etc/skel/Desktop/librewolf-i2p.desktop")
        vm.sh("stat -c '%a %n' /usr/local/bin/librewolf-i2p "
              "/usr/local/bin/torbrowser-privacy "
              "/usr/share/goonr/librewolf-i2p/user.js "
              "/etc/skel/Desktop/librewolf-i2p.desktop")
        vm.sh("grep -E 'network.proxy.(type|http|http_port|ssl|ssl_port|"
              "no_proxies_on|allow_hijacking_localhost|share_proxy_settings|"
              "failover_direct)' /usr/share/goonr/librewolf-i2p/user.js")
        vm.sh("grep -E 'http3|altsvc|peerconnection.enabled|network.trr.mode|"
              "network.preconnect|safebrowsing|telemetry' "
              "/usr/share/goonr/librewolf-i2p/user.js")
        vm.sh("grep -E 'I2P Search|/search\\?q=|WebsiteFilter|b32\\.i2p' "
              "/usr/share/goonr/librewolf-i2p/policies.json")
        vm.sh("grep -E '^(Name|Exec|Icon|Categories)=' "
              "/usr/share/applications/librewolf-i2p.desktop")

        print("\n===== B2: LibreWolf starts with the I2P profile =====")
        vm.sh("rm -rf \"$HOME/.local/share/librewolf-i2p\"; "
              "timeout 120 librewolf-i2p --headless "
              "--screenshot /tmp/i2p-browser.png about:blank "
              ">/tmp/i2p-launch.log 2>&1; echo launch-rc=$?; "
              "tail -n 20 /tmp/i2p-launch.log", timeout=180)
        vm.sh("ls -l /tmp/i2p-browser.png; "
              "ls -l \"$HOME/.local/share/librewolf-i2p/profile/user.js\"; "
              "ls -l \"$HOME/.local/share/librewolf-i2p/app/distribution/policies.json\"")
        vm.sh("grep -E 'network.proxy.(type|http_port|failover_direct)' "
              "\"$HOME/.local/share/librewolf-i2p/profile/user.js\"")
        vm.sh("pgrep -af librewolf || echo 'no librewolf process left'")
        vm.sh("echo '// persisted-user-edit' >> \"$HOME/.local/share/librewolf-i2p/profile/user.js\"; "
              "LIBREWOLF=/bin/true librewolf-i2p >/dev/null 2>&1; "
              "grep -q 'persisted-user-edit' "
              "\"$HOME/.local/share/librewolf-i2p/profile/user.js\" && "
              "echo profile-preserved || echo profile-overwritten")

        print("\n===== B2b: the I2P profile cannot reach clearnet =====")
        vm.sh("echo ===B2b===; timeout 90 librewolf-i2p --headless --dump-dom "
              "http://example.com >/tmp/clearnet.dom 2>/tmp/clearnet.err; "
              "echo dom-rc=$?; wc -c /tmp/clearnet.dom; "
              "grep -c 'Example Domain' /tmp/clearnet.dom || "
              "echo no-clearnet-page; tail -n 5 /tmp/clearnet.err",
              timeout=150)
        vm.sh("curl -sS --max-time 20 --proxy http://127.0.0.1:4444 "
              "http://example.com -o /tmp/proxy.out "
              "-w 'proxy-http=%{http_code}\\n'; head -c 200 /tmp/proxy.out; echo")

        print("\n===== B3: wrapper passes the dedicated profile =====")
        vm.sh("echo ===B3===; cat > /tmp/fake-librewolf <<'EOF'\n"
              "#!/bin/sh\nprintf '%s\\n' \"$@\" > /tmp/i2p-argv.txt\nEOF\n"
              "chmod +x /tmp/fake-librewolf; "
              "LIBREWOLF=/tmp/fake-librewolf librewolf-i2p --menu-test; "
              "cat /tmp/i2p-argv.txt")
        vm.sh("grep -qx -- '--no-remote' /tmp/i2p-argv.txt && echo no-remote-ok; "
              "grep -q 'librewolf-i2p/profile' /tmp/i2p-argv.txt && echo profile-ok")

        print("\n===== B4: torbrowser-privacy uses the real bundle path =====")
        vm.sh("echo ===B4===; TBB=\"$HOME/.local/share/torbrowser/tbb/"
              "$(uname -m)/tor-browser\"; mkdir -p \"$TBB\"; "
              "cat > \"$TBB/start-tor-browser.desktop\" <<'EOF'\n"
              "#!/bin/sh\n"
              "{ echo \"args:$*\"; echo \"skip:${TOR_SKIP_LAUNCH:-unset}\"; "
              "echo \"socks:${TOR_SOCKS_HOST:-unset}:${TOR_SOCKS_PORT:-unset}\"; "
              "echo \"cwd:$(pwd)\"; } > /tmp/tb-launch.txt\nEOF\n"
              "chmod +x \"$TBB/start-tor-browser.desktop\"; "
              "torbrowser-privacy --browsers-mode; cat /tmp/tb-launch.txt")
        vm.sh("sudo privacy-mode set TOR_MODE system; "
              "sleep 2; torbrowser-privacy --system-mode; "
              "cat /tmp/tb-launch.txt")
        vm.sh("sudo privacy-mode set TOR_MODE browsers")

        print("\n===== B5: missing bundle falls back to torbrowser-launcher =====")
        vm.sh("echo ===B5===; TBB=\"$HOME/.local/share/torbrowser/tbb/"
              "$(uname -m)/tor-browser\"; "
              "mv \"$TBB/start-tor-browser.desktop\" /tmp/tb-start.desktop; "
              "mkdir -p /tmp/fakebin; "
              "cat > /tmp/fakebin/torbrowser-launcher <<'EOF'\n"
              "#!/bin/sh\n"
              "echo \"launcher-args:$*\" > /tmp/tb-launcher.txt\n"
              "EOF\n"
              "chmod +x /tmp/fakebin/torbrowser-launcher; "
              "PATH=/tmp/fakebin:$PATH torbrowser-privacy https://example.i2p/; "
              "cat /tmp/tb-launcher.txt; "
              "mv /tmp/tb-start.desktop \"$TBB/start-tor-browser.desktop\"")

        print("\n===== B7: i2pd really reaches I2P =====")
        i2p_ok = wait_for_i2p(vm, timeout=600)

        print("\n===== B7b: I2P Search through the I2P profile =====")
        # The search engine is an external service; report a failure without
        # failing the whole suite, but require result blocks for a pass line.
        vm.sh("echo ===B7b===; rm -f /tmp/i2psearch.png; "
              "rm -rf /tmp/i2psearch-profile; mkdir -p /tmp/i2psearch-profile; "
              "cp /usr/share/goonr/librewolf-i2p/user.js "
              "/tmp/i2psearch-profile/user.js; "
              "timeout 240 \"$HOME/.local/share/librewolf-i2p/app/librewolf\" "
              "--headless --no-remote --profile /tmp/i2psearch-profile "
              "--screenshot /tmp/i2psearch.png "
              "'http://6tsr6ywacpcbec7ladmoenskxljz5lkkw6y2bsfplaiyb2whawmq.b32.i2p/search?q=i2p' "
              ">/tmp/i2psearch.log 2>&1; echo search-rc=$?; "
              "for i in $(seq 1 30); do [ -s /tmp/i2psearch.png ] && break; "
              "sleep 1; done; ls -l /tmp/i2psearch.png 2>&1; "
              "tail -n 5 /tmp/i2psearch.log", timeout=320)
        vm.sh("curl -sS --max-time 90 --proxy http://127.0.0.1:4444 "
              "'http://6tsr6ywacpcbec7ladmoenskxljz5lkkw6y2bsfplaiyb2whawmq.b32.i2p/search?q=i2p' "
              "-o /tmp/i2psearch-proxy.html "
              "-w 'i2psearch-proxy-http=%{http_code}\\n'; "
              "grep -c 'result-block' /tmp/i2psearch-proxy.html || true; "
              "head -c 160 /tmp/i2psearch-proxy.html; echo")

        print("\n===== B6: I2P browser refuses without i2pd =====")
        vm.sh("echo ===B6===; sudo privacy-mode set TOR_MODE system; "
              "sleep 3; sudo dinitctl status i2pd; "
              "LIBREWOLF=/tmp/fake-librewolf librewolf-i2p; echo refused-rc=$?")
        vm.sh("sudo privacy-mode set TOR_MODE browsers; "
              "for i in $(seq 1 30); do "
              "sudo ss -ltn | grep -q '127.0.0.1:4444 ' && break; sleep 2; "
              "done; sudo ss -ltn | grep 4444")

        print("\n===== DONE =====")
        print(">>> I2P TEST PASSED <<<" if i2p_ok else ">>> I2P TEST FAILED <<<")
        vm.log.write(b"\n#### sync; sudo poweroff\n")
        vm.log.flush()
        vm.send("sync; sudo poweroff\n")
        try:
            vm.p.wait(timeout=90)
        except subprocess.TimeoutExpired:
            print("!! VM did not power off")
        return 0 if i2p_ok else 1
    finally:
        vm.close()


if __name__ == "__main__":
    sys.exit(main())
