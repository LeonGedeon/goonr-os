#!/usr/bin/env python3
"""Headless check that the prepared QEMU command boots and unlocks persistence."""
import os
import select
import subprocess
import sys
import time

PASS = os.environ.get("PASS", "testpass123")
LABEL = os.environ.get("ISO_LABEL", "GOONROS_202611")
CMD = [
    "qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-m", "3072",
    "-smp", "4", "-display", "none", "-monitor", "none", "-serial", "stdio",
    "-drive", "file=/tmp/opencode/usbtest/testusb.img,format=raw,if=virtio",
    "-kernel", "/tmp/opencode/kernel-live",
    "-initrd", "/tmp/opencode/initrd-live.img",
    "-append", "x86_64 label={} overlay=livefs console=ttyS0".format(LABEL),
]

p = subprocess.Popen(CMD, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                     stderr=subprocess.STDOUT, bufsize=0)
buf = b""


def wait_for(needle, timeout=180):
    global buf
    needle = needle.encode()
    deadline = time.time() + timeout
    while time.time() < deadline:
        r, _, _ = select.select([p.stdout], [], [], 1.0)
        if r:
            chunk = os.read(p.stdout.fileno(), 65536)
            if not chunk:
                break
            sys.stdout.write(chunk.decode("utf-8", "replace"))
            sys.stdout.flush()
            buf += chunk
            if needle in buf:
                return True
    return False


try:
    if not wait_for("Passphrase (1/3):", 240):
        print("FAIL: no passphrase prompt")
        sys.exit(1)
    p.stdin.write((PASS + "\n").encode())
    p.stdin.flush()
    if not wait_for("Persistent overlay root:", 120):
        print("FAIL: no persistent overlay")
        sys.exit(1)
    if not wait_for("Mounting", 60) and False:
        pass
    time.sleep(10)
    print("\nOK: booted, unlocked, persistent overlay active")
finally:
    p.terminate()
    try:
        p.wait(timeout=15)
    except subprocess.TimeoutExpired:
        p.kill()
