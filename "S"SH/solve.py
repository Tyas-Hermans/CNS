r"""
"S"SH -- break SSH whose ephemeral Diffie-Hellman exponent is only 32 bits.

    "We captured an SSH session from a legacy jump host... its random number
     generator was never seeded properly: the SSH daemon happily starts a
     modern 2048-bit key exchange, but its ephemeral Diffie-Hellman exponent
     is only 32 bits wide. The session includes an authenticated command
     execution, and the output of `cat /flag.txt` is in the encrypted channel
     data. Recover the flag."

FLAG: cns{weak_ssh_ephemeral_exponent_509ef1}

Everything is pure Python: scapy reads the pcap, the standard library does
the SSH crypto, pycryptodome does AES-CTR.

===================================================================
Why this capture is breakable
===================================================================
SSH key exchange here is "diffie-hellman-group14-sha256":
    - a fixed 2048-bit prime p (RFC 3526 MODP group 14) and generator g = 2
    - client picks a secret x, sends e = g^x mod p
    - server picks a secret y, sends f = g^y mod p
    - both compute the shared secret K = f^x = e^y mod p

Normally x and y are ~256-bit random numbers, so recovering them (the
discrete logarithm) is infeasible. But this server's RNG was never seeded,
so its y is only 32 bits. Finding a 32-bit discrete log is trivial with
baby-step giant-step (BSGS): about 2^16 multiplications, not 2^32.

Once we recover y we know the shared secret K, and from K we can rebuild
every SSH session key and decrypt the channel -- including the output of the
command the attacker (well, the legitimate client) ran.

===================================================================
Step 1 -- Reassemble the two TCP directions and parse SSH packets
===================================================================
Each side sends an identification banner ("SSH-2.0-...\r\n") and then binary
packets:  uint32 packet_length | byte padding_length | payload | padding.
During key exchange there is no encryption, so we can read:
    client KEXINIT (msg 20)      server KEXINIT (msg 20)
    client KEXDH_INIT (msg 30) -> carries e
    server KEXDH_REPLY (msg 31) -> carries host key K_S, f, signature
    both NEWKEYS (msg 21)        -> after this everything is encrypted

The negotiated algorithms (first client choice the server also offers) are:
    kex = diffie-hellman-group14-sha256   enc = aes128-ctr
    mac = hmac-sha2-256                   hostkey = ssh-rsa

===================================================================
Step 2 -- Recover the 32-bit exponent (discrete log) with BSGS
===================================================================
We solve g^y = f (mod p) for y < 2^32:
    m = ceil(sqrt(2^32)) = 2^16
    baby steps : store g^j for j in [0, m)
    giant steps: test f * (g^-m)^i for i in [0, m], look each up in the table
    y = i*m + j
Here y = 1963476883 (31 bits). Then K = e^y mod p.
(The client's x turns out to be a normal 2046-bit value, so only the server
side was weak -- exactly as the brief says.)

===================================================================
Step 3 -- Rebuild H, the session id, and the six session keys
===================================================================
Exchange hash (RFC 4253):
    H = SHA256( string(V_C) | string(V_S) | string(I_C) | string(I_S)
                | string(K_S) | mpint(e) | mpint(f) | mpint(K) )
where V_* are the banners (no CRLF), I_* are the KEXINIT payloads, K_S is the
server host-key blob. H is also the session id.

Key material (RFC 4253 7.2), each HASH = SHA256:
    IV  c->s = HASH(K | H | "A" | session_id)      (16 bytes for aes128-ctr)
    IV  s->c = HASH(K | H | "B" | session_id)
    key c->s = HASH(K | H | "C" | session_id)      (16 bytes for aes128)
    key s->c = HASH(K | H | "D" | session_id)
(K is mpint-encoded; longer outputs are extended by hashing again.)

===================================================================
Step 4 -- Decrypt the channel, minding the MAC
===================================================================
With aes128-ctr + hmac-sha2-256 (NOT an *-etm MAC), only the SSH packet
(length | pad | payload | padding) is encrypted. The 32-byte MAC that follows
each packet is sent in CLEARTEXT, so the CTR keystream must NOT run over it.
We therefore decrypt one packet at a time: decrypt the first 16-byte block to
read packet_length, decrypt the rest of that packet, then step over the
32 cleartext MAC bytes before the next packet.

Decrypted, the channel shows:
    client: auth as alice / password, then CHANNEL_REQUEST "exec cat /flag.txt"
    server: CHANNEL_DATA (msg 94) = "cns{weak_ssh_ephemeral_exponent_509ef1}\n"

Running this script repeats all of the above:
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

# RFC 3526 MODP group 14 (2048-bit), generator 2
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


# ---- small SSH wire helpers ----
def rd_string(b, o):
    n = struct.unpack(">I", b[o:o + 4])[0]
    return b[o + 4:o + 4 + n], o + 4 + n


def ssh_string(b):
    return struct.pack(">I", len(b)) + b


def ssh_mpint(n):
    if n == 0:
        return struct.pack(">I", 0)
    b = n.to_bytes((n.bit_length() + 8) // 8, "big")  # leading 0 keeps it positive
    return struct.pack(">I", len(b)) + b


def tcp_stream(pkts, src, sport, dst, dport):
    segs = [(p[TCP].seq, bytes(p[TCP].payload)) for p in pkts
            if p.haslayer(TCP) and bytes(p[TCP].payload)
            and p[IP].src == src and p[TCP].sport == sport
            and p[IP].dst == dst and p[TCP].dport == dport]
    segs.sort()
    return b"".join(x for _, x in segs)


def parse_cleartext(stream):
    """Return (banner, [payloads], trailing_encrypted_bytes)."""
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


def bsgs(h, bound=1 << 32):
    """Smallest x in [0, bound) with G^x == h (mod P), via baby-step giant-step."""
    m = 1 + math.isqrt(bound)
    table, cur = {}, 1
    for j in range(m):
        table.setdefault(cur, j)
        cur = cur * G % P
    factor = pow(pow(G, m, P), P - 2, P)   # G^(-m) mod P
    gamma = h % P
    for i in range(m + 1):
        if gamma in table:
            return i * m + table[gamma]
        gamma = gamma * factor % P
    return None


def decrypt_channel(key, iv, blob, maclen=32):
    """aes128-ctr, non-ETM: decrypt packet by packet and skip the cleartext MACs."""
    ctr = Counter.new(128, initial_value=int.from_bytes(iv, "big"))
    cipher = AES.new(key, AES.MODE_CTR, counter=ctr)
    out, off = [], 0
    while off + 16 <= len(blob):
        first = cipher.decrypt(blob[off:off + 16])
        plen = struct.unpack(">I", first[:4])[0]
        if plen <= 0 or plen > 100000:
            break
        pkt = first + cipher.decrypt(blob[off + 16:off + 4 + plen])
        padlen = pkt[4]
        out.append(pkt[5:4 + plen - padlen])
        off += 4 + plen + maclen
    return out


def main():
    pkts = rdpcap(PCAP)
    srv = ("10.0.0.5", 22, "192.168.1.10", 54321)
    cli = ("192.168.1.10", 54321, "10.0.0.5", 22)

    Vs, sp, s_enc = parse_cleartext(tcp_stream(pkts, *srv))
    Vc, cp, c_enc = parse_cleartext(tcp_stream(pkts, *cli))

    I_s, I_c = sp[0], cp[0]                  # KEXINIT payloads
    e, _ = rd_string(cp[1], 1)               # client KEXDH_INIT -> e
    e = int.from_bytes(e, "big")
    K_S, o = rd_string(sp[1], 1)             # server KEXDH_REPLY -> host key, f
    f, o = rd_string(sp[1], o)
    f = int.from_bytes(f, "big")

    # Step 2: recover the weak 32-bit server exponent and the shared secret
    y = bsgs(f)
    assert y is not None and pow(G, y, P) == f, "server exponent not 32-bit?"
    print(f"server DH exponent y = {y}  ({y.bit_length()} bits)")
    K = pow(e, y, P)

    # Step 3: exchange hash H (= session id) and the four symmetric keys
    H = hashlib.sha256(
        ssh_string(Vc) + ssh_string(Vs) + ssh_string(I_c) + ssh_string(I_s) +
        ssh_string(K_S) + ssh_mpint(e) + ssh_mpint(f) + ssh_mpint(K)
    ).digest()
    Kmp = ssh_mpint(K)

    def kdf(letter, n):
        data = hashlib.sha256(Kmp + H + letter + H).digest()
        while len(data) < n:
            data += hashlib.sha256(Kmp + H + data).digest()
        return data[:n]

    iv_c2s, iv_s2c = kdf(b"A", 16), kdf(b"B", 16)
    key_c2s, key_s2c = kdf(b"C", 16), kdf(b"D", 16)
    print(f"exchange hash H = {H.hex()}")

    # Step 4: decrypt both channels and pull the flag out of the server's output
    flag = None
    print("\nclient -> server:")
    for p in decrypt_channel(key_c2s, iv_c2s, c_enc):
        print(f"  msg {p[0]:<3} {p[1:80]!r}")
    print("\nserver -> client:")
    for p in decrypt_channel(key_s2c, iv_s2c, s_enc):
        print(f"  msg {p[0]:<3} {p[1:80]!r}")
        if p and p[0] == 94:                 # SSH_MSG_CHANNEL_DATA
            start = p.index(b"cns{")
            flag = p[start:p.index(b"}", start) + 1].decode()

    print(f"\nFlag: {flag}")


if __name__ == "__main__":
    main()
