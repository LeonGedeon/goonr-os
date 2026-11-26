#!/usr/bin/env python3
"""Verify the backends behind the Advanced Privacy widget, end to end.

Boots the ISO like qemu-privacy-test.py (init=/bin/sh, config edited before
dinit, serial getty, exec dinit), but with

    TOR_MODE=browsers TRACKER_BLOCK=on GEO=on GEO_CITY=zurich

so the real boot path (privacy-net -> privacy-mode apply) has to start the
DNS blocker and write the fake-location files.  Then, as goonros over ttyS0:

  W1  goonr-dnsblock running at boot, nft table inet goonr_dnsblock present
  W2  tracker names fail to resolve, normal names resolve
  W3  /var/lib/goonr/dnsblock/state.json counts the blocks (and the program)
  W4  LibreWolf prefs + geoclue file carry Zurich, DoH locked, autostart link
  W5  geoclue is installed with only the static source enabled
  W6  the widget's RealBackend (via sudo -n, as the user) reads the state
  W7  system mode + tracker blocking: IsTor true, trackers still blocked
  W8  GEO off removes /etc/geolocation and turns geolocation off
  W9  TRACKER_BLOCK off removes the redirect, tracker names resolve again
  W10 file modes

Every check is an assertion; the run ends with WIDGET TEST PASSED or FAILED.

Usage:
    python3 privacy/tests/qemu-widget-test.py [ISO=/path/to.iso]
"""
import importlib.machinery
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
base = importlib.machinery.SourceFileLoader(
    "qemu_privacy_test", os.path.join(HERE, "qemu-privacy-test.py")
).load_module()
base.LOG = os.path.join(base.BASE, "widget-test.log")

TRACKER = "doubleclick.net"
CFG = "/etc/goonr/librewolf-geo.cfg"

RESULTS = []


def check(vm, name, cmd, timeout=180):
    rc = vm.sh(cmd, timeout=timeout).strip()
    ok = rc == "0"
    RESULTS.append((name, ok))
    print("\n>>> %s %s (rc=%s)" % ("PASS" if ok else "FAIL", name, rc))
    return ok


def wait_until(cond, seconds):
    return ("for i in $(seq 1 %d); do %s && break; sleep 1; done; %s"
            % (seconds, cond, cond))


BACKEND_PROBE = r"""python3 - <<'EOF'
import importlib.machinery, json
w = importlib.machinery.SourceFileLoader(
    "w", "/usr/local/bin/goonr-privacy-widget").load_module()
cities = json.load(open(w.CITIES_FILE))["cities"]
s = w.RealBackend(cities)._build_state()
print(s)
assert s["tracker"] == "on" and s["dnsblock"] == "running", s
assert s["geo"] == "on" and s["geo_city_name"] == "Zurich", s
assert s["blocked_today"] >= 1, s
EOF"""


def main():
    vm = base.VM()
    try:
        print("\n===== boot: config with TRACKER_BLOCK=on GEO=on =====")
        vm.wait("Mounting /run/artix/cowspace", timeout=240)
        time.sleep(4)
        setup = [
            "mount -t proc proc /proc 2>/dev/null",
            "mkdir -p /var/log/dinit /run",
            "sed -i -e 's/^TRACKER_BLOCK=.*/TRACKER_BLOCK=on/' "
            "-e 's/^GEO=.*/GEO=on/' -e 's/^GEO_CITY=.*/GEO_CITY=zurich/' "
            "/etc/privacy/privacy.conf",
            "cp /etc/dinit.d/getty@tty1 /etc/dinit.d/getty@ttyS0",
            "sed -i 's/tty1/ttyS0/g' /etc/dinit.d/getty@ttyS0",
            "printf 'GETTY_BAUD=115200\\n' > /etc/dinit.d/config/agetty-ttyS0.conf",
            "printf '#!/bin/sh\\nACTIVE_CONSOLES=\"/dev/tty[1-6] /dev/ttyS0\"\\n' "
            "> /etc/dinit.d/config/console.conf",
            "grep -v '^#' /etc/privacy/privacy.conf | grep .",
            "echo SETUP-DONE",
        ]
        for c in setup:
            vm.line(c, 0.4)
        vm.wait("SETUP-DONE", timeout=60)
        time.sleep(1)
        vm.line("exec /sbin/dinit")
        vm.login()

        print("\n===== W1: blocker started by privacy-net at boot =====")
        vm.sh("sudo privacy-mode status; sudo cat /var/log/dinit/privacy-net.log")
        check(vm, "W1 dnsblock running",
              wait_until("sudo privacy-mode status | grep -qx 'dnsblock: running'", 30))
        check(vm, "W1 nft table", "sudo nft list table inet goonr_dnsblock")
        vm.sh("sudo cat /var/log/dinit/goonr-dnsblock.log")

        print("\n===== W2: blocking =====")
        check(vm, "W2 normal name resolves",
              wait_until("getent hosts example.com >/dev/null", 60), timeout=120)
        check(vm, "W2 tracker blocked", "! getent hosts %s" % TRACKER)
        check(vm, "W2 tracker subdomain blocked",
              "! getent hosts stats.g.%s" % TRACKER)

        print("\n===== W3: statistics =====")
        vm.sh("sleep 4; cat /var/lib/goonr/dnsblock/state.json; echo")
        check(vm, "W3 state.json counts",
              "python3 -c \"import json; d = json.load(open("
              "'/var/lib/goonr/dnsblock/state.json')); "
              "assert d['blocked'] >= 2 and d['apps'], d\"")

        print("\n===== W4: fake-location files =====")
        vm.sh("cat %s /etc/geolocation; ls -la ~/.librewolf 2>&1" % CFG)
        check(vm, "W4 LibreWolf prefs Zurich",
              "grep -q '^// city=zurich$' %s && grep -q 'lat\\\\\":47.3769' %s"
              % (CFG, CFG))
        check(vm, "W4 DoH locked", "grep -qF 'lockPref(\"network.trr.mode\", 5);' %s"
              % CFG)
        check(vm, "W4 geoclue file Zurich",
              "sed -n 3,4p /etc/geolocation | tr '\\n' ' ' | grep -qx '47.3769 8.5417 '")
        check(vm, "W4 autostart link",
              wait_until("test \"$(readlink ~/.librewolf/librewolf.overrides.cfg)\" = %s"
                         % CFG, 120), timeout=180)

        print("\n===== W5: geoclue =====")
        check(vm, "W5 geoclue static-only",
              "test -x /usr/lib/geoclue && "
              "grep -A1 '^\\[wifi\\]' /etc/geoclue/conf.d/90-goonr.conf | "
              "grep -qx 'enable=false' && "
              "grep -A1 '^\\[ip\\]' /etc/geoclue/conf.d/90-goonr.conf | "
              "grep -qx 'enable=false'")

        print("\n===== W6: widget backend as the user =====")
        check(vm, "W6 widget RealBackend", BACKEND_PROBE)

        print("\n===== W7: system mode + tracker blocking =====")
        vm.sh("sudo privacy-mode set TOR_MODE system")
        vm.sh("for i in $(seq 1 90); do "
              "sudo grep -q 'Bootstrapped 100' /var/log/dinit/tor.log && break; "
              "sleep 2; done; sudo grep 'Bootstrapped' /var/log/dinit/tor.log | "
              "tail -n 2", timeout=240)
        check(vm, "W7 IsTor through blocker",
              "timeout 90 curl -sS https://check.torproject.org/api/ip | "
              "grep -q '\"IsTor\":true'", timeout=120)
        check(vm, "W7 tracker still blocked", "! getent hosts %s" % TRACKER)
        check(vm, "W7 both tables", "sudo nft list tables | grep -q privacy && "
              "sudo nft list tables | grep -q goonr_dnsblock")

        print("\n===== W8: GEO off =====")
        vm.sh("sudo privacy-mode set GEO off")
        check(vm, "W8 geoclue file removed", "test ! -e /etc/geolocation")
        check(vm, "W8 LibreWolf geolocation off",
              "grep -qF 'defaultPref(\"geo.enabled\", false);' %s" % CFG)

        print("\n===== W9: TRACKER_BLOCK off =====")
        vm.sh("sudo privacy-mode set TRACKER_BLOCK off")
        check(vm, "W9 dnsblock stopped",
              wait_until("sudo privacy-mode status | grep -qx 'dnsblock: stopped'", 20))
        check(vm, "W9 redirect removed",
              "! sudo nft list table inet goonr_dnsblock 2>/dev/null")
        check(vm, "W9 tracker resolves again",
              wait_until("getent hosts %s >/dev/null" % TRACKER, 30), timeout=90)
        check(vm, "W9 DoH unlocked", "! grep -q trr %s" % CFG)

        print("\n===== W10: file modes =====")
        vm.sh("ls -l /usr/local/bin/goonr-dnsblock /usr/local/bin/goonr-privacy-widget "
              "/etc/dinit.d/goonr-dnsblock %s /var/lib/goonr/dnsblock" % CFG)
        check(vm, "W10 modes",
              "test \"$(stat -c %a /usr/local/bin/goonr-dnsblock)\" = 755 && "
              "test \"$(stat -c %a /usr/local/bin/goonr-privacy-widget)\" = 755 && "
              "test \"$(stat -c %a " + CFG + ")\" = 644 && "
              "test \"$(stat -c %a /var/lib/goonr/dnsblock/state.json)\" = 644")

        vm.send("sync; sudo poweroff\n")
        try:
            vm.p.wait(timeout=90)
        except subprocess.TimeoutExpired:
            print("!! VM did not power off")
    finally:
        vm.close()

    print("\n===== RESULTS =====")
    for name, ok in RESULTS:
        print("%s  %s" % ("PASS" if ok else "FAIL", name))
    failed = [name for name, ok in RESULTS if not ok]
    if failed or not RESULTS:
        print(">>> WIDGET TEST FAILED <<<")
        return 1
    print(">>> WIDGET TEST PASSED <<<")
    return 0


if __name__ == "__main__":
    sys.exit(main())
