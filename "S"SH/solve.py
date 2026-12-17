#!/usr/bin/env python3
r""""S"SH -- break an SSH session whose ephemeral Diffie-Hellman exponent is
only 32 bits wide (a jump host whose RNG was never seeded).

    "We captured an SSH session from a legacy jump host... the SSH daemon
     happily starts a modern 2048-bit key exchange, but its ephemeral
     Diffie-Hellman exponent is only 32 bits wide. The session includes an
     authenticated command execution, and the output of `cat /flag.txt` is in
     the encrypted channel data. Recover the flag."

The idea in one paragraph
-------------------------
SSH key exchange (here diffie-hellman-group14-sha256) uses a fixed 2048-bit
prime p and generator g=2: the client sends e=g^x, the server sends f=g^y,
and both derive the shared secret K=f^x=e^y. Normally x,y are ~256-bit, so
recovering them (a discrete log) is infeasible. But this server's y is only
32 bits, so baby-step giant-step finds it in ~2^16 steps. With y we get K,
from K we rebuild all six SSH session keys, and with those we decrypt the
channel -- including the server's `cat /flag.txt` output.

Everything is pure Python: scapy reads the pcap, the standard library does
the SSH crypto, pycryptodome does AES-CTR. Each step prints:
    WHAT   - the step in one line
    MANUAL - the tool/command that does the same thing by hand
    FOUND  - what came back
Nothing is hardcoded -- not the exponent, not the keys, not the negotiated
algorithms, not the flag: each is discovered from the capture.

How to run
----------
    python3 solve.py
"""
import hashlib
import math
import os
import struct

from scapy.all import rdpcap
from scapy.layers.inet import IP, TCP
from Crypto.Cipher import AES
from Crypto.Util import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
PCAP = os.path.join(HERE, "ssh_capture.pcap")

# RFC 3526 MODP group 14 (2048-bit prime), generator 2.
P = int(
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD1"
    "29024E088A67CC74020BBEA63B139B22514A08798E3404DD"
    "EF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245"
    "E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3D"
    "C2007CB8A163BF0598DA48361C55D39A69163FA8FD24CF5F"
    "83655D23DCA3AD961C62F356208552BB9ED529077096966D"
    "670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9"
    "DE2BCBF6955817183995497CEA956AE515D2261898FA0510"
    "15728E5A8AACAA68FFFFFFFFFFFFFFFF", 16)
G = 2


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def step(n, what, manual):
    print()
    print("=" * 74)
    print(f"STEP {n}  -  {what}")
    print(f"  MANUAL: {manual}")
    print("=" * 74)


def rd_string(b, o):
    n = struct.unpack(">I", b[o:o + 4])[0]
    return b[o + 4:o + 4 + n], o + 4 + n


def ssh_string(b):
    return struct.pack(">I", len(b)) + b


def ssh_mpint(n):
    if n == 0:
        return struct.pack(">I", 0)
    b = n.to_bytes((n.bit_length() + 8) // 8, "big")   # leading 0 keeps it positive
    return struct.pack(">I", len(b)) + b


def tcp_stream(pkts, src, sport, dst, dport):
    segs = [(p[TCP].seq, bytes(p[TCP].payload)) for p in pkts
            if p.haslayer(TCP) and bytes(p[TCP].payload)
            and p[IP].src == src and p[TCP].sport == sport
            and p[IP].dst == dst and p[TCP].dport == dport]
    segs.sort()
    return b"".join(x for _, x in segs)


def parse_cleartext(stream):
    """Split a direction into (banner, [cleartext payloads], trailing encrypted bytes)."""
    i = stream.index(b"\r\n")
    banner, rest = stream[:i], stream[i + 2:]
    payloads, off = [], 0
    while off + 4 <= len(rest):
        plen = struct.unpack(">I", rest[off:off + 4])[0]
        if plen == 0 or off + 4 + plen > len(rest):
            break
        padlen = rest[off + 4]
        payloads.append(rest[off + 5:off + 4 + plen - padlen])
        off += 4 + plen
    return banner, payloads, rest[off:]


def kexinit_namelists(payload):
    """From a KEXINIT payload (msg 20), return its ten name-lists as str lists."""
    o = 1 + 16                                        # skip msg byte + 16-byte cookie
    lists = []
    for _ in range(10):
        s, o = rd_string(payload, o)
        lists.append(s.decode().split(",") if s else [])
    return lists


def negotiate(client_lists, server_lists, idx):
    """SSH picks the client's first algorithm that the server also offers."""
    for algo in client_lists[idx]:
        if algo in server_lists[idx]:
            return algo
    return None


def bsgs(h, bound=1 << 32):
    """Smallest x in [0, bound) with G^x == h (mod P), via baby-step giant-step."""
    m = 1 + math.isqrt(bound)
    table, cur = {}, 1
    for j in range(m):                                # baby steps: G^j
        table.setdefault(cur, j)
        cur = cur * G % P
    factor = pow(pow(G, m, P), P - 2, P)              # G^(-m) mod P
    gamma = h % P
    for i in range(m + 1):                            # giant steps: h * G^(-m*i)
        if gamma in table:
            return i * m + table[gamma]
        gamma = gamma * factor % P
    return None


def decrypt_channel(key, iv, blob, maclen=32):
    """aes128-ctr, non-ETM: decrypt packet by packet, skipping the cleartext MACs.

    Only (length|pad|payload|padding) is encrypted; the 32-byte HMAC after each
    packet is sent in the clear, so the CTR keystream must step OVER it.
    """
    ctr = Counter.new(128, initial_value=int.from_bytes(iv, "big"))
    cipher = AES.new(key, AES.MODE_CTR, counter=ctr)
    out, off = [], 0
    while off + 16 <= len(blob):
        first = cipher.decrypt(blob[off:off + 16])    # first block reveals packet_length
        plen = struct.unpack(">I", first[:4])[0]
        if plen <= 0 or plen > 100000:
            break
        pkt = first + cipher.decrypt(blob[off + 16:off + 4 + plen])
        padlen = pkt[4]
        out.append(pkt[5:4 + plen - padlen])
        off += 4 + plen + maclen                      # jump past the cleartext MAC
    return out


# --------------------------------------------------------------------------
# STEP 1 -- reassemble both TCP directions, read the cleartext key exchange
# --------------------------------------------------------------------------
def step1_parse(pkts):
    step(1, "Reassemble each TCP direction and parse the cleartext SSH handshake",
         "tshark -r ssh_capture.pcap -Y ssh   (banners, KEXINIT, KEXDH_INIT/REPLY)")

    srv = ("10.0.0.5", 22, "192.168.1.10", 54321)
    cli = ("192.168.1.10", 54321, "10.0.0.5", 22)
    Vs, sp, s_enc = parse_cleartext(tcp_stream(pkts, *srv))
    Vc, cp, c_enc = parse_cleartext(tcp_stream(pkts, *cli))

    I_c, I_s = cp[0], sp[0]                            # KEXINIT payloads
    cl_lists, sv_lists = kexinit_namelists(I_c), kexinit_namelists(I_s)
    kex = negotiate(cl_lists, sv_lists, 0)
    hostkey = negotiate(cl_lists, sv_lists, 1)
    enc = negotiate(cl_lists, sv_lists, 2)            # enc client->server
    mac = negotiate(cl_lists, sv_lists, 4)            # mac client->server

    e = int.from_bytes(rd_string(cp[1], 1)[0], "big")           # client KEXDH_INIT -> e
    K_S, o = rd_string(sp[1], 1)                                # server KEXDH_REPLY -> host key
    f = int.from_bytes(rd_string(sp[1], o)[0], "big")           #                      -> f

    print(f"  FOUND:  client banner = {Vc.decode()}")
    print(f"  FOUND:  server banner = {Vs.decode()}")
    print(f"  FOUND:  negotiated kex = {kex}")
    print(f"  FOUND:  negotiated enc = {enc}   mac = {mac}   hostkey = {hostkey}")
    print(f"  FOUND:  client e = {hex(e)[:34]}...  ({e.bit_length()} bits)")
    print(f"  FOUND:  server f = {hex(f)[:34]}...  ({f.bit_length()} bits)")
    assert enc == "aes128-ctr" and mac == "hmac-sha2-256", "this solver assumes aes128-ctr/hmac-sha2-256"
    return dict(Vc=Vc, Vs=Vs, I_c=I_c, I_s=I_s, K_S=K_S, e=e, f=f,
                c_enc=c_enc, s_enc=s_enc)


# --------------------------------------------------------------------------
# STEP 2 -- recover the weak 32-bit server exponent (discrete log) with BSGS
# --------------------------------------------------------------------------
def step2_dlog(hs):
    step(2, "Solve f = g^y (mod p) for the 32-bit server exponent y",
         "(baby-step giant-step: ~2^16 steps instead of brute-forcing 2^32)")
    y = bsgs(hs["f"])
    assert y is not None and pow(G, y, P) == hs["f"], "server exponent was not 32-bit"
    K = pow(hs["e"], y, P)                             # shared secret K = e^y mod p
    print(f"  FOUND:  server exponent y = {y}   ({y.bit_length()} bits -- weak!)")
    print(f"  FOUND:  verify g^y mod p == f : {pow(G, y, P) == hs['f']}")
    print(f"  FOUND:  shared secret K = {hex(K)[:34]}...  ({K.bit_length()} bits)")
    return K


# --------------------------------------------------------------------------
# STEP 3 -- rebuild the exchange hash H and the six session keys
# --------------------------------------------------------------------------
def step3_keys(hs, K):
    step(3, "Derive the exchange hash H (= session id) and the symmetric keys",
         "(RFC 4253: H = SHA256(Vc|Vs|Ic|Is|K_S|e|f|K); keys = SHA256(K|H|X|H))")

    H = hashlib.sha256(
        ssh_string(hs["Vc"]) + ssh_string(hs["Vs"]) +
        ssh_string(hs["I_c"]) + ssh_string(hs["I_s"]) +
        ssh_string(hs["K_S"]) + ssh_mpint(hs["e"]) + ssh_mpint(hs["f"]) + ssh_mpint(K)
    ).digest()
    Kmp = ssh_mpint(K)

    def kdf(letter, n):
        data = hashlib.sha256(Kmp + H + letter + H).digest()
        while len(data) < n:
            data += hashlib.sha256(Kmp + H + data).digest()
        return data[:n]

    keys = dict(iv_c2s=kdf(b"A", 16), iv_s2c=kdf(b"B", 16),
                key_c2s=kdf(b"C", 16), key_s2c=kdf(b"D", 16))
    print(f"  FOUND:  exchange hash H = {H.hex()}")
    print(f"  FOUND:  key  c->s = {keys['key_c2s'].hex()}   iv = {keys['iv_c2s'].hex()}")
    print(f"  FOUND:  key  s->c = {keys['key_s2c'].hex()}   iv = {keys['iv_s2c'].hex()}")
    return keys


# --------------------------------------------------------------------------
# STEP 4 -- decrypt both channels and read the flag
# --------------------------------------------------------------------------
def step4_decrypt(hs, keys):
    step(4, "Decrypt both directions (minding the cleartext MACs) and find the flag",
         "(aes128-ctr per-packet; flag is in a server CHANNEL_DATA, msg 94)")

    names = {5: "SERVICE_REQUEST", 6: "SERVICE_ACCEPT", 50: "USERAUTH_REQUEST",
             52: "USERAUTH_SUCCESS", 90: "CHANNEL_OPEN", 91: "CHANNEL_OPEN_CONF",
             94: "CHANNEL_DATA", 96: "CHANNEL_EOF", 98: "CHANNEL_REQUEST"}

    def dump(label, blob, key, iv):
        print(f"  FOUND:  {label}:")
        for p in decrypt_channel(key, iv, blob):
            nm = names.get(p[0], "?")
            print(f"            msg {p[0]:<3} {nm:<18} {p[1:72]!r}")
            yield p

    flag = None
    for _ in dump("client -> server", hs["c_enc"], keys["key_c2s"], keys["iv_c2s"]):
        pass
    for p in dump("server -> client", hs["s_enc"], keys["key_s2c"], keys["iv_s2c"]):
        if p and p[0] == 94 and b"cns{" in p:          # SSH_MSG_CHANNEL_DATA
            s = p.index(b"cns{")
            flag = p[s:p.index(b"}", s) + 1].decode()
    print(f"\n  RESULT: flag = {flag}")


# --------------------------------------------------------------------------
def main():
    print(__doc__.strip())
    pkts = rdpcap(PCAP)
    hs = step1_parse(pkts)
    K = step2_dlog(hs)
    keys = step3_keys(hs, K)
    step4_decrypt(hs, keys)
    print()
    print("=" * 74)
    print("Takeaway: SSH's crypto is sound, but it is only as strong as the")
    print("randomness behind it. A 32-bit DH exponent (unseeded RNG) turns an")
    print("infeasible discrete log into a 2^16 search -- and the whole session")
    print("decrypts. Entropy is not optional.")
    print("=" * 74)


if __name__ == "__main__":
    main()

#P_HEX =
"""
FFFFFFFF FFFFFFFF C90FDAA2 2168C234 C4C6628B 80DC1CD1
29024E08 8A67CC74 020BBEA6 3B139B22 514A0879 8E3404DD
EF9519B3 CD3A431B 302B0A6D F25F1437 4FE1356D 6D51C245
E485B576 625E7EC6 F44C42E9 A637ED6B 0BFF5CB6 F406B7ED
EE386BFB 5A899FA5 AE9F2411 7C4B1FE6 49286651 ECE45B3D
C2007CB8 A163BF05 98DA4836 1C55D39A 69163FA8 FD24CF5F
83655D23 DCA3AD96 1C62F356 208552BB 9ED52907 7096966D
670C354E 4ABC9804 F1746C08 CA18217C 32905E46 2E36CE3B
E39E772C 180E8603 9B2783A2 EC07A28F B5C55DF0 6F4C52C9
DE2BCBF6 95581718 3995497C EA956AE5 15D22618 98FA0510
15728E5A 8AACAA68 FFFFFFFF FFFFFFFF
"""
"""
p = int("".join(P_HEX.split()), 16)
q = (p - 1) // 2  # safe prime
g = 2
e = int(
    "2af93a7d0bfbc4cdc6530d48c840f9bd2a99cc71c9f13c5e5a01d4943bd54d124eeab0ba380f8c40202ad5d3587fe06537b516dc3f0b14aa5e66f16d09f8b2bd39994a2b857bd8c459604d4e7490d8348bd5073f886b7620f8df5e4e9acc4ca715c374d895527205ea6abf37b4d89fa86dc5c131609168e373330f041fd02b7fe899f35e5e61b7e67e07ab6c6b051ad38f3763d769192f656b25917846a5759e7f5701a5682dc77f2461a0e148f0576af4b7b30f6c6c06827ee7eda8401788f14f6c4c94350e69ce66092aa76eb674a10f145e2bb6dbd64aef37a48f777b7b7d2031bb32132e425b7bc9132f1f3b068fb3260877a54ec057ce26a73e30002782",
    16,
)
f = int(
    "00dfdd4378b8eb47a3183288aa3dea6ffbfb877ffec78c0fd8749a1e7821d311a40dec9e49a87385bc567d5cb58abc785d130552f64071a0f56fcbb581a7cf40b87d314e963ecc8da70e44811704b9c3788266046e73512bcb2049b03bdc507e1d23c61e8cec745bf2f7517f83907c2aeef34b805bbc116b66eab2fcb78ddb1af2e79073b1c11230e6b68f77fc6d3a52ffce5536d8a22be7881f7d930a48f45c57ba6a6ed46a607abe8324dc03932ddfe3e25b8ddcb248298c438480083e1ab05fe3a9229520710903f2158ee6e45e1871f7653d77f330c10aa6d014bbc76c4586dcf9e2b172e3c426e10d4ad9f5c5985b35a1827e0417da968eb4f6743e9cfc27",
    16,
)

F = GF(p, check_prime=False)  # don't check prime for speed
# y = discrete_log(F(f), F(g), ord=q, bounds=(0, 2^32))
# or, faster
y = discrete_log_lambda(F(f), F(g), (0, 2 ^ 32))
print("y =", hex(y))

K = pow(e, y, p)
print("K =", hex(K))
"""
