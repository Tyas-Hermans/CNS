r"""
HTTP"S" -- decrypt a TLS 1.0 session whose RSA server key is factorable.

    "This old server is still out handing out webpages. Atleast it is using
     HTTPS!"

FLAG: cns{w34k_r54_k3y_1s_n0t_s3cur3_8e4caa}

The joke is that HTTPS only helps if the key is strong. This server uses an
RSA key-exchange cipher suite with a 511-bit RSA key whose two primes are
almost equal -- so we can factor it in milliseconds, recover the private key,
decrypt the premaster secret, and read the "encrypted" page.

Everything is pure Python: scapy reads the pcap, the standard library does
the RSA/PRF maths, pycryptodome does AES-CBC.

===================================================================
What is in the capture
===================================================================
A full TLS 1.0 handshake (record version 0x0301) on port 443:

    client: ClientHello (random Rc)
    server: ServerHello (random Rs, cipher suite 0x002f =
                          TLS_RSA_WITH_AES_128_CBC_SHA)
            Certificate (the server's RSA public key)
            ServerHelloDone
    client: ClientKeyExchange  <-- 64-byte RSA-encrypted premaster secret
            ChangeCipherSpec, Finished(encrypted)
    server: ChangeCipherSpec, Finished(encrypted)
            Application Data(encrypted)  <-- the HTTP response with the flag

Crucially the key exchange is plain RSA (cipher suite 0x002f), not
(EC)DHE. That means the client encrypts the premaster secret directly to the
server's RSA public key, with no forward secrecy: whoever can derive the
server's private key can decrypt the whole session afterwards from a passive
capture. With DHE this attack would not work.

===================================================================
Step 1 -- Factor the server's RSA modulus
===================================================================
The certificate's public key is 511-bit RSA, n = p*q, e = 65537.
A secure key uses two independent random primes. This key's primes are only
~130 apart, so Fermat's method factors it instantly: write n = a^2 - b^2,
start a at ceil(sqrt(n)) and step up until a^2 - n is a perfect square b^2,
then p = a-b, q = a+b. (This found it on the first handful of iterations.)
With p and q:  d = e^-1 mod (p-1)(q-1)  is the private exponent.

===================================================================
Step 2 -- Recover the premaster secret
===================================================================
ClientKeyExchange carries RSA(pubkey, premaster) as a 64-byte block.
    m = ciphertext^d mod n
m is PKCS#1 v1.5 padded: 00 02 <random non-zero bytes> 00 <premaster>.
Strip the padding to get the 48-byte premaster secret (its first two bytes
are the client's offered version, 0x0301, a sanity check).

===================================================================
Step 3 -- Derive the session keys with the TLS 1.0 PRF
===================================================================
    master_secret = PRF(premaster, "master secret", Rc + Rs)   [48 bytes]
    key_block     = PRF(master_secret, "key expansion", Rs + Rc)

The TLS 1.0/1.1 PRF splits the secret in half and XORs two P_hash streams,
one with MD5 and one with SHA-1:
    PRF(S, label, seed) = P_MD5(S1, label|seed) XOR P_SHA1(S2, label|seed)
    P_hash(S, seed)     = HMAC(S, A1|seed) | HMAC(S, A2|seed) | ...
                          with A0 = seed, Ai = HMAC(S, A(i-1))

For TLS_RSA_WITH_AES_128_CBC_SHA the key_block is carved into:
    client/server MAC keys (20 each, HMAC-SHA1)
    client/server AES keys (16 each)
    client/server IVs      (16 each)      <-- TLS 1.0 has per-connection IVs
Total 104 bytes. We only need the server's AES key and IV to read the page.

===================================================================
Step 4 -- Decrypt the server's AES-128-CBC records
===================================================================
TLS 1.0 (unlike 1.1+) does not put an explicit IV in each record. The IV for
the very first record is the server_write_IV from the key_block; the IV for
each later record is the LAST ciphertext block of the previous record (CBC
state carries across records). The server sends two encrypted records with
this key: the Finished handshake message, then the Application Data. So:
    record 0 (Finished)  : IV = server_write_IV
    record 1 (App Data)  : IV = last 16 bytes of record 0's ciphertext

Decrypting record 1 gives the HTTP response, ending in:
    <pre>cns{w34k_r54_k3y_1s_n0t_s3cur3_8e4caa}</pre>
(record 0 decrypts to a well-formed Finished message with valid CBC padding,
which confirms the keys are right.)

Running this script repeats all of the above:
    python3 solve.py
"""
import hashlib
import hmac
import math
import os
import struct

from scapy.all import rdpcap
from scapy.layers.inet import IP, TCP
from Crypto.Cipher import AES

HERE = os.path.dirname(os.path.abspath(__file__))
PCAP = os.path.join(HERE, "challenge.pcap")

SERVER = ("192.168.1.10", 443, "192.168.1.100", 51234)
CLIENT = ("192.168.1.100", 51234, "192.168.1.10", 443)


def tcp_stream(pkts, src, sport, dst, dport):
    segs = [(p[TCP].seq, bytes(p[TCP].payload)) for p in pkts
            if p.haslayer(TCP) and bytes(p[TCP].payload)
            and p[IP].src == src and p[TCP].sport == sport
            and p[IP].dst == dst and p[TCP].dport == dport]
    segs.sort()
    return b"".join(x for _, x in segs)


def tls_records(data):
    """Split a stream into (content_type, body) TLS records."""
    out, o = [], 0
    while o + 5 <= len(data):
        ct = data[o]
        ln = struct.unpack(">H", data[o + 3:o + 5])[0]
        out.append((ct, data[o + 5:o + 5 + ln]))
        o += 5 + ln
    return out


def fermat(n):
    a = math.isqrt(n) + 1
    while True:
        b2 = a * a - n
        b = math.isqrt(b2)
        if b * b == b2:
            return a - b, a + b
        a += 1


def p_hash(hashmod, secret, seed, size):
    out, a = b"", seed
    while len(out) < size:
        a = hmac.new(secret, a, hashmod).digest()
        out += hmac.new(secret, a + seed, hashmod).digest()
    return out[:size]


def prf_tls10(secret, label, seed, size):
    half = (len(secret) + 1) // 2
    s1, s2 = secret[:half], secret[-half:]
    md5 = p_hash(hashlib.md5, s1, label + seed, size)
    sha = p_hash(hashlib.sha1, s2, label + seed, size)
    return bytes(x ^ y for x, y in zip(md5, sha))


def main():
    pkts = rdpcap(PCAP)
    srv = tls_records(tcp_stream(pkts, *SERVER))
    cli = tls_records(tcp_stream(pkts, *CLIENT))

    # --- read the public key from the certificate ---
    cert_msg = next(b for ct, b in srv if ct == 22 and b and b[0] == 11)
    o = 4
    o += 3                                   # total cert-list length
    clen = struct.unpack(">I", b"\x00" + cert_msg[o:o + 3])[0]
    o += 3
    der = cert_msg[o:o + clen]
    n, e = rsa_pubkey_from_der(der)
    print(f"server RSA key: {n.bit_length()} bits, e={e}")

    # --- Step 1: factor n (primes are nearly equal) ---
    p, q = fermat(n)
    assert p * q == n
    d = pow(e, -1, (p - 1) * (q - 1))
    print(f"factored:  primes differ by {q - p}")

    # --- randoms, cipher suite, ClientKeyExchange ---
    sh = next(b for ct, b in srv if ct == 22 and b and b[0] == 2)
    srand = sh[6:38]
    cipher = sh[38 + 1 + sh[38]:38 + 1 + sh[38] + 2]
    ch = next(b for ct, b in cli if ct == 22 and b and b[0] == 1)
    crand = ch[6:38]
    cke = next(b for ct, b in cli if ct == 22 and b and b[0] == 16)
    elen = struct.unpack(">H", cke[4:6])[0]
    enc = cke[6:6 + elen]
    print(f"cipher suite: 0x{cipher.hex()} (TLS_RSA_WITH_AES_128_CBC_SHA)")

    # --- Step 2: RSA-decrypt the premaster secret (PKCS#1 v1.5) ---
    m = pow(int.from_bytes(enc, "big"), d, n).to_bytes((n.bit_length() + 7) // 8, "big")
    assert m[0] == 0 and m[1] == 2
    pms = m[m.index(b"\x00", 2) + 1:]
    assert len(pms) == 48
    print(f"premaster secret: 48 bytes, offered version {pms[:2].hex()}")

    # --- Step 3: TLS 1.0 key derivation ---
    master = prf_tls10(pms, b"master secret", crand + srand, 48)
    kb = prf_tls10(master, b"key expansion", srand + crand, 104)
    server_key = kb[56:72]
    server_iv = kb[88:104]

    # --- Step 4: decrypt the server's AES-128-CBC records (IV chains across records) ---
    seen_ccs, enc_recs = False, []
    for ct, b in srv:
        if ct == 20:
            seen_ccs = True
        elif seen_ccs and ct in (22, 23):
            enc_recs.append((ct, b))

    flag, iv = None, server_iv
    for ct, rec in enc_recs:
        plain = AES.new(server_key, AES.MODE_CBC, iv).decrypt(rec)
        iv = rec[-16:]                       # chain to next record
        if ct == 23 and b"cns{" in plain:
            body = plain.split(b"\r\n\r\n", 1)[-1]
            print("\nDecrypted HTTP response body:\n" +
                  body.split(b"\x0c")[0].decode(errors="replace").strip())
            s = plain.index(b"cns{")
            flag = plain[s:plain.index(b"}", s) + 1].decode()

    print(f"\nFlag: {flag}")


def rsa_pubkey_from_der(der):
    """Minimal DER walk to pull (n, e) out of an X.509 cert's RSA public key."""
    try:
        from cryptography import x509
        pub = x509.load_der_x509_certificate(der).public_key().public_numbers()
        return pub.n, pub.e
    except Exception:
        pass
    # fallback: find the SubjectPublicKeyInfo BIT STRING holding SEQUENCE{ INTEGER n, INTEGER e }
    def parse_len(b, o):
        first = b[o]; o += 1
        if first < 0x80:
            return first, o
        k = first & 0x7f
        return int.from_bytes(b[o:o + k], "big"), o + k

    i = 0
    while i < len(der):
        # look for INTEGER (0x02) starting a long modulus
        if der[i] == 0x02:
            ln, j = parse_len(der, i + 1)
            if ln >= 60:                     # a ~512-bit modulus
                n = int.from_bytes(der[j:j + ln].lstrip(b"\x00"), "big")
                # the next TLV should be INTEGER e
                k = j + ln
                if der[k] == 0x02:
                    el, m = parse_len(der, k + 1)
                    e = int.from_bytes(der[m:m + el], "big")
                    return n, e
        i += 1
    raise ValueError("RSA public key not found")


if __name__ == "__main__":
    main()
"""
n = int(
    "519982aad146d6e9d59c741d744d9215c525cf12b84c38e2da2647429a12d1bb4e8e450daba5fd59485472abd76bcd2ade980eefd15e4ac8498cbc04c4be3ff9",
    16,
)
e = 65537

a = isqrt(n); a += (a*a < n)
while not is_square(a^2 - n):
    a += 1
b = isqrt(a^2 - n)
p, q = a - b, a + b

print("p =", p)
print("q =", q)

d = pow(e, -1, (p-1)*(q-1))
print("d =", d)
"""
