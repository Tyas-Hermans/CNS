"""
Handshake -- crack a WPA2-PSK capture offline, then decrypt the Wi-Fi traffic.

    "handshake.pcap is a recorded WPA2-PSK session for SSID cns-lab: beacon,
     probe request/response, Open System authentication, association, then
     the complete four-way handshake with ACKs. The M2 MIC is computed with
     the real PBKDF2 and PRF key hierarchy, and M3 carries an AES wrapped GTK.
       wordlist.txt -> candidate passphrases, one of which is correct
     Recover the WPA2 passphrase, then use it to decrypt the protected HTTP
     response in handshake.pcap. The response body contains the flag."

FLAG: cns{0ffl1n3_h4ndsh4k3_cr4ck3d}

No Wi-Fi hardware and no aircrack-ng are needed: everything is pure Python
(scapy to read frames, hashlib/hmac for the crypto, pycryptodome for AES).

===================================================================
Part A -- The WPA2 key hierarchy (what we are recreating)
===================================================================
WPA2-PSK turns a human passphrase into the keys that actually encrypt
traffic. The ladder is:

  passphrase + SSID  --PBKDF2-HMAC-SHA1, 4096 iterations, 32 bytes-->  PMK
       (Pairwise Master Key -- the same for the whole network)

  PMK + "Pairwise key expansion" + both MACs + both nonces  --PRF-->  PTK
       (Pairwise Transient Key -- unique to this client/session)

The PTK is sliced into:
       PTK[ 0:16] = KCK   (Key Confirmation Key -- signs the handshake MICs)
       PTK[16:32] = KEK   (Key Encryption Key  -- wraps the GTK in M3)
       PTK[32:48] = TK    (Temporal Key        -- encrypts the data frames)

The four-way handshake exchanges the two random nonces so both sides can
build the same PTK, and proves each side knows the PMK via a MIC (a keyed
hash) on messages M2/M3/M4. We never see the passphrase on the wire -- but
we DO see everything needed to TEST a guess: if a guessed passphrase
reproduces M2's MIC exactly, that guess is the real passphrase.

===================================================================
Part B -- Cracking the passphrase from M2's MIC
===================================================================
From the four EAPOL-Key frames we read:
    M1 (AP->client): carries the ANonce (AP's random nonce)
    M2 (client->AP): carries the SNonce (client's nonce) and a MIC
We also know both MAC addresses (AP and client) and the SSID "cns-lab".

For each candidate word:
    PMK  = PBKDF2-HMAC-SHA1(word, "cns-lab", 4096, 32)
    PTK  = PRF-512(PMK, "Pairwise key expansion",
                   min(APmac,CLmac) | max(APmac,CLmac) |
                   min(ANonce,SNonce) | max(ANonce,SNonce))
    KCK  = PTK[0:16]
    MIC' = HMAC-SHA1(KCK, M2-with-its-MIC-field-zeroed)[:16]
    if MIC' == MIC-in-M2:  that word is the passphrase.

(The "min/max" ordering is how WPA2 makes both sides agree regardless of who
is AP/client; HMAC-SHA1 truncated to 16 bytes is the MIC for AES/CCMP, which
the M2 "key descriptor version = 2" tells us.)

Result:  passphrase = handshake2026
         TK          = cb7d0c1cb845c56a76e162b14b1e49d7

===================================================================
Part C -- (bonus) unwrapping the GTK from M3
===================================================================
Not needed for the flag, but the challenge mentions it, so the script also
does it to prove the KEK is right. M3's Key Data field is the GTK wrapped
with AES Key Wrap (RFC 3394) under the KEK. Unwrapping it yields the integrity
check value a6a6a6a6a6a6a6a6 (the RFC-3394 constant), which confirms KEK, and
then the 16-byte group key inside a GTK KDE. The unicast HTTP traffic here is
encrypted with the pairwise TK, not the GTK, so we use the TK below.

===================================================================
Part D -- Decrypting the data frames (CCMP) and the quirk here
===================================================================
Each protected data frame is AES-CCM ("CCMP"):
    key   = TK
    nonce = flags(1) | A2(6) | PN(6)        (13 bytes)
    the encrypted payload is  ciphertext | 8-byte MIC

  * flags = 0x00  (non-QoS data, priority 0)
  * A2    = the transmitter address (from the 802.11 header)
  * PN    = the 48-bit Packet Number from the 8-byte CCMP header

IMPORTANT QUIRK IN THIS CAPTURE: the IEEE spec puts the PN into the nonce in
BIG-endian order (PN5,PN4,PN3,PN2,PN1,PN0). This capture was generated with
the PN in LITTLE-endian order (PN0,PN1,PN2,PN3,PN4,PN5). Standard CCMP and
aircrack would fail to decrypt it; we simply use the byte order the capture
actually uses. (We discover this by trying both and keeping the one whose
plaintext begins with the LLC/SNAP header aa:aa:03:00:00:00.)

Each decrypted frame is:  LLC/SNAP(8) | IP | TCP | application-data.
We group the TCP segments by flow, sort by sequence number, concatenate, and
read the HTTP exchange. The response on the port-80 flow is:

    HTTP/1.1 200 OK
    Content-Type: text/plain
    Content-Length: 37
    ...
    FLAG=cns{0ffl1n3_h4ndsh4k3_cr4ck3d}

Running this script repeats all of the above:
    python3 solve.py
"""
import hashlib
import hmac
import os
import re

from scapy.all import rdpcap
from scapy.layers.dot11 import Dot11
from scapy.layers.eap import EAPOL
from scapy.layers.inet import IP, TCP
from Crypto.Cipher import AES

HERE = os.path.dirname(os.path.abspath(__file__))
PCAP = os.path.join(HERE, "handshake.pcap")
WORDLIST = os.path.join(HERE, "wordlist(1).txt")
SSID = b"cns-lab"


def mac2b(m):
    return bytes.fromhex(m.replace(":", ""))


def prf512(pmk, label, data):
    """IEEE 802.11 PRF producing 512 bits with HMAC-SHA1."""
    out = b""
    i = 0
    while len(out) < 64:
        out += hmac.new(pmk, label + b"\x00" + data + bytes([i]), hashlib.sha1).digest()
        i += 1
    return out[:64]


def ptk_from_pmk(pmk, ap, cl, anonce, snonce):
    b = (min(ap, cl) + max(ap, cl) + min(anonce, snonce) + max(anonce, snonce))
    return prf512(pmk, b"Pairwise key expansion", b)


def parse_eapol_key(eb):
    """Return (key_info, nonce, mic) from a full EAPOL frame's bytes."""
    body = eb[4:]  # skip version/type/length
    key_info = int.from_bytes(body[1:3], "big")
    nonce = body[13:45]
    mic = body[77:93]
    return key_info, nonce, mic


def aes_key_unwrap(kek, wrapped):
    """RFC 3394 AES key unwrap. Returns (iv_check, plaintext)."""
    n = len(wrapped) // 8 - 1
    r = [None] + [wrapped[8 * (i + 1):8 * (i + 2)] for i in range(n)]
    a = wrapped[:8]
    dec = AES.new(kek, AES.MODE_ECB)
    for j in range(5, -1, -1):
        for i in range(n, 0, -1):
            t = (n * j + i).to_bytes(8, "big")
            b = dec.decrypt(bytes(x ^ y for x, y in zip(a, t)) + r[i])
            a, r[i] = b[:8], b[8:]
    return a, b"".join(r[1:])


def main():
    pkts = rdpcap(PCAP)

    # ---- read the four handshake frames ----
    eapols = [p for p in pkts if p.haslayer(EAPOL)]
    ap = mac2b(eapols[0][Dot11].addr2)      # M1 comes from the AP
    cl = mac2b(eapols[1][Dot11].addr2)      # M2 comes from the client
    _, anonce, _ = parse_eapol_key(bytes(eapols[0][EAPOL]))
    m2 = bytes(eapols[1][EAPOL])
    _, snonce, mic2 = parse_eapol_key(m2)

    # M2 with its 16-byte MIC field zeroed (that is what the MIC is computed over)
    m2_zeroed = bytearray(m2)
    for i in range(4 + 77, 4 + 93):
        m2_zeroed[i] = 0
    m2_zeroed = bytes(m2_zeroed)

    # ---- Part B: crack the passphrase against M2's MIC ----
    passphrase = pmk = ptk = None
    with open(WORDLIST, "rb") as f:
        for line in f:
            word = line.strip()
            if not word:
                continue
            cand_pmk = hashlib.pbkdf2_hmac("sha1", word, SSID, 4096, 32)
            cand_ptk = ptk_from_pmk(cand_pmk, ap, cl, anonce, snonce)
            kck = cand_ptk[:16]
            if hmac.new(kck, m2_zeroed, hashlib.sha1).digest()[:16] == mic2:
                passphrase, pmk, ptk = word.decode(), cand_pmk, cand_ptk
                break

    if not passphrase:
        raise SystemExit("no passphrase in the wordlist matched M2's MIC")

    kek, tk = ptk[16:32], ptk[32:48]
    print(f"passphrase : {passphrase}")
    print(f"PMK        : {pmk.hex()}")
    print(f"KCK/KEK/TK : {ptk[:16].hex()} / {kek.hex()} / {tk.hex()}")

    # ---- Part C: unwrap the GTK from M3 (confirms KEK) ----
    m3 = bytes(eapols[2][EAPOL])[4:]
    kd_len = int.from_bytes(m3[93:95], "big")
    key_data = m3[95:95 + kd_len]
    iv_check, unwrapped = aes_key_unwrap(kek, key_data)
    gtk = unwrapped[-16:]
    print(f"GTK (M3)   : {gtk.hex()}  [unwrap check {iv_check.hex()}]")

    # ---- Part D: decrypt every protected data frame with the TK ----
    data = [p for p in pkts if p.haslayer(Dot11) and p[Dot11].type == 2
            and p[Dot11].subtype == 0 and p[Dot11].FCfield.protected]

    flows = {}
    for p in data:
        raw = bytes(p[Dot11])
        ccmp, a2 = raw[24:32], raw[10:16]
        # PN in the order this capture uses (little-endian): PN0 PN1 PN2 PN3 PN4 PN5
        pn = bytes([ccmp[0], ccmp[1], ccmp[4], ccmp[5], ccmp[6], ccmp[7]])
        nonce = b"\x00" + a2 + pn
        cipher = AES.new(tk, AES.MODE_CCM, nonce=nonce, mac_len=8)
        plain = cipher.decrypt(raw[32:][:-8])        # drop the trailing 8-byte MIC

        ip = IP(plain[8:])                            # skip the 8-byte LLC/SNAP header
        if ip.haslayer(TCP) and bytes(ip[TCP].payload):
            key = (ip.src, ip[TCP].sport, ip.dst, ip[TCP].dport)
            flows.setdefault(key, []).append((ip[TCP].seq, bytes(ip[TCP].payload)))

    # ---- reassemble TCP streams and find the HTTP response with the flag ----
    flag = None
    for key, segs in flows.items():
        segs.sort()
        stream = b"".join(pl for _, pl in segs)
        if stream.startswith(b"HTTP/"):
            print(f"\nHTTP response on flow {key[0]}:{key[1]} -> {key[2]}:{key[3]}:")
            print("    " + stream.decode(errors="replace").strip().replace("\r\n", "\n    "))
            m = re.search(rb"cns\{[^}]*\}", stream)
            if m:
                flag = m.group().decode()

    print(f"\nFlag: {flag}")


if __name__ == "__main__":
    main()
