#!/usr/bin/env python3
"""
handshake -- crack the WPA2 passphrase with the REAL aircrack-ng.

This is an alternative to the pure-Python solve.py. It drives aircrack-ng
against handshake.pcap + the wordlist to recover the passphrase, using the
bundled portable build (aircrack-ng.zip) so you do NOT need aircrack-ng
installed on the machine.

    equivalent manual command:
        aircrack-ng -a 2 -e cns-lab -w "wordlist(1).txt" handshake.pcap

IMPORTANT -- what this does and does NOT do
-------------------------------------------
aircrack-ng recovers the PASSPHRASE from the four-way handshake. That part is
standard and works here. It does NOT give you the flag, because reading the
flag means DECRYPTING the data frames, and this capture uses a non-standard
little-endian CCMP packet-number order that airdecap-ng cannot handle. For the
flag itself use solve.py (the Python solver decrypts the frames by hand).

So: run this to confirm the passphrase with the real tool; run solve.py to get
the flag.

Run:  python3 solve_aircrack.py
"""
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
PCAP = os.path.join(HERE, "handshake.pcap")
WORDLIST = os.path.join(HERE, "wordlist(1).txt")
ESSID = "cns-lab"
AIRCRACK_MEMBER = "aircrack-ng/bin/aircrack-ng"   # path inside aircrack-ng.zip


def find_aircrack():
    """Return (path_to_aircrack-ng, tempdir_to_clean_or_None).

    Prefer a system aircrack-ng; otherwise unpack the bundled portable build.
    """
    exe = shutil.which("aircrack-ng")
    if exe:
        print(f"[*] using system aircrack-ng: {exe}")
        return exe, None

    for root in (HERE, os.path.dirname(HERE)):          # look beside us, then one level up
        zp = os.path.join(root, "aircrack-ng.zip")
        if os.path.exists(zp):
            tmp = tempfile.mkdtemp(prefix="aircrack-")
            with zipfile.ZipFile(zp) as z:
                z.extract(AIRCRACK_MEMBER, tmp)          # just the one binary, not all 36 MB
            exe = os.path.join(tmp, AIRCRACK_MEMBER)
            os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
            print(f"[*] using bundled aircrack-ng: {zp}")
            return exe, tmp

    sys.exit("[-] aircrack-ng not on PATH and aircrack-ng.zip not found nearby")


def main():
    for p in (PCAP, WORDLIST):
        if not os.path.exists(p):
            sys.exit(f"[-] missing file: {p}")

    exe, tmp = find_aircrack()
    cmd = [exe, "-a", "2", "-e", ESSID, "-w", WORDLIST, PCAP]
    print("[*] running:", " ".join(f'"{c}"' if " " in c else c for c in cmd))
    print("-" * 60)
    try:
        # feed EOF on stdin so aircrack-ng never blocks waiting for a choice
        res = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        out = res.stdout + res.stderr
        m = re.search(r"KEY FOUND!\s*\[\s*(.*?)\s*\]", out)
        if m:
            print(f"[+] aircrack-ng cracked the passphrase: {m.group(1)!r}")
        else:
            print(out.strip())
            print("\n[-] no key found -- check the ESSID / wordlist")
            return
        print("\n[i] passphrase confirmed. For the FLAG, run:  python3 solve.py")
        print("    (airdecap-ng can't decrypt this capture: little-endian CCMP PN)")
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
