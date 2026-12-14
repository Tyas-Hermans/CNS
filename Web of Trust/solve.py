"""
Web of Trust -- follow valid OpenPGP signatures from the root, not key names.

    "A small OpenPGP keyring was recovered from a decommissioned review
     station. One message, message.asc, is still encrypted.
       - root.asc is the only key you are allowed to trust.
       - keys/ contains public keys whose names may or may not be meaningful.
       - secrets/vault-*.asc contains exported secret keys. Exactly one of
         them matches the key that should decrypt the message.
     Trust is transitive through valid signatures: a key is trustworthy when
     it is the root, or when it carries a good signature from an already
     trusted key. Key names are not evidence."
    Root fingerprint: 777794A596D47B7CD021CEA3CD8F65DEE2610F1E

FLAG: cns{w0t_1s_4_ch41n_n0t_4_w3b}

Background: what a "signature on a key" means
---------------------------------------------
An OpenPGP public key is a bundle of packets:

    public key packet      (the actual RSA key, it has a fingerprint/key ID)
    user ID packet         ("WoT Level 1 Reviewer <level1@wot.ctf>")
    signature packet(s)    (who vouches that this user ID belongs to this key)
    public SUBKEY packet   (a second key, used for ENCRYPTION)
    signature packet       (the main key binding that subkey to itself)

Every key signs its own user ID (a "self-signature"). That proves nothing
about trust: anyone can make a key called "Root" and sign it themselves.
What matters is a signature by ANOTHER key: "I, key X, certify that this
user ID belongs to this key". If X is trusted and the signature is
cryptographically valid, the signed key becomes trusted too. That is the
"web of trust", and here it is a chain.

Step 1 -- Import everything into an isolated keyring
----------------------------------------------------
Use a throw-away GNUPGHOME so your own ~/.gnupg is not touched:

    export GNUPGHOME=$(mktemp -d)
    gpg --import root.asc keys/*.asc pubring.asc

The root key's fingerprint is 777794A5...E2610F1E, as given, so root.asc
is the real root (key ID CD8F65DEE2610F1E = the last 16 hex digits of the
fingerprint).

Step 2 -- Look at who signed whom
---------------------------------
    gpg --check-sigs

--check-sigs (unlike --list-sigs) actually VERIFIES each signature; "sig!"
means good, "sig-" means bad. Ignoring the self-signatures, the edges are
(signer --> signed key):

    Root Authority    CD8F65DEE2610F1E --> Level 1 Reviewer 25B0E4D7467A0586
    Level 1 Reviewer  25B0E4D7467A0586 --> Level 2 Reviewer 5784EB03EF8A60CF
    Level 2 Reviewer  5784EB03EF8A60CF --> Level 3 Reviewer 221814FD5B868FC9

    Archive Mirror    D591A425AB73CF88 --> Legacy Signer    22A4061535168455
    Legacy Signer     22A4061535168455 --> Events Team      98F98BA8F6F5C517
    Events Team       98F98BA8F6F5C517 --> Level 3 Backup   89CEF46E3EAF4143
    Level 3 Backup    89CEF46E3EAF4143 --> Archive Mirror   D591A425AB73CF88

Step 3 -- Walk the graph from the root
--------------------------------------
Start with {Root} trusted, then keep adding any key that has a good
signature from a key that is already trusted:

    Root -> Level 1 -> Level 2 -> Level 3 Reviewer      (end of the chain)

The other four keys (Mirror -> Legacy -> Events -> Backup -> Mirror) form a
closed LOOP. All of their signatures are valid, but none of them is signed
by anything reachable from the root, so they vouch only for each other and
are never trusted. "WoT Level 3 Backup" is the decoy: its name sounds
official, but the challenge says names are not evidence.

So the trusted end-of-chain key is:
    WoT Level 3 Reviewer, fingerprint 37C1270A991F1678154A77AC221814FD5B868FC9
    with encryption subkey A30A677CFFFC707D

Step 4 -- Check who the message is encrypted to
-----------------------------------------------
    gpg --list-packets message.asc
      :pubkey enc packet: version 3, algo 1, keyid A30A677CFFFC707D

The message is encrypted to subkey A30A677CFFFC707D, which is exactly the
Level 3 Reviewer's subkey. This matches the walk from step 3.

Step 5 -- Find the matching secret key among the vaults
-------------------------------------------------------
The vault file names are just numbers, so look inside each one:

    gpg --list-packets secrets/vault-03.asc
      keyid: 221814FD5B868FC9   "WoT Level 3 Reviewer"   subkey A30A677CFFFC707D

vault-03.asc holds the Level 3 Reviewer secret key. On import gpg reports the
public part "not changed", which means it is byte-for-byte the same key we
already trust (same fingerprint), not a lookalike.

Step 6 -- Decrypt
-----------------
    gpg --import secrets/vault-03.asc
    gpg --decrypt message.asc

The key has no passphrase, and the plaintext contains the flag.

Takeaway: trust comes from a chain of valid signatures back to an anchor you
already trust (the root). A key's name, a self-signature, or a ring of keys
that only vouch for one another proves nothing.

Running this script repeats all of the above automatically:
    python3 solve.py
"""
import glob
import os
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT_FPR = "777794A596D47B7CD021CEA3CD8F65DEE2610F1E"


def gpg(home, *args, check=True):
    """Run gpg against the isolated keyring and return its stdout."""
    r = subprocess.run(
        ["gpg", "--homedir", home, "--batch", "--yes", *args],
        capture_output=True, text=True, cwd=HERE,
    )
    if check and r.returncode != 0:
        raise RuntimeError(r.stderr)
    return r.stdout + r.stderr


def main():
    if not os.path.exists(os.path.join(HERE, "root.asc")):
        subprocess.run(["tar", "xf", "dist.tar"], cwd=HERE, check=True)

    with tempfile.TemporaryDirectory() as home:
        os.chmod(home, 0o700)

        # Step 1: import all public keys
        gpg(home, "--import", "root.asc", *sorted(glob.glob(os.path.join(HERE, "keys", "*.asc"))),
            "pubring.asc", check=False)

        # Step 2: parse every key and its VERIFIED signatures
        keys = {}  # key ID -> {"fpr", "uid", "subkeys", "signed_by"}
        cur = None
        for line in gpg(home, "--with-colons", "--check-sigs", check=False).splitlines():
            f = line.split(":")
            if f[0] == "pub":
                cur = {"keyid": f[4], "fpr": None, "uid": "", "subkeys": [], "signed_by": set()}
                keys[f[4]] = cur
            elif f[0] == "fpr" and cur and cur["fpr"] is None:
                cur["fpr"] = f[9]
            elif f[0] == "sub" and cur:
                cur["subkeys"].append(f[4])
            elif f[0] == "uid" and cur:
                cur["uid"] = f[9]
            elif f[0] == "sig" and cur:
                good = f[1] == "!"          # '!' = signature checked and valid
                signer = f[4]
                if good and signer != cur["keyid"]:   # ignore self-signatures
                    cur["signed_by"].add(signer)

        print("Signature edges (signer --> signed):")
        for k in keys.values():
            for s in sorted(k["signed_by"]):
                print(f"  {keys[s]['uid']:<40} --> {k['uid']}")

        # Step 3: walk trust outward from the root (breadth-first)
        root = next(k for k in keys.values() if k["fpr"] == ROOT_FPR)
        trusted = [root["keyid"]]
        changed = True
        while changed:
            changed = False
            for k in keys.values():
                if k["keyid"] not in trusted and k["signed_by"] & set(trusted):
                    trusted.append(k["keyid"])
                    changed = True

        print("\nTrust chain from root:")
        for kid in trusted:
            print(f"  {keys[kid]['fpr']}  {keys[kid]['uid']}")
        untrusted = [k["uid"] for k in keys.values() if k["keyid"] not in trusted]
        print("Not trusted (no path from root):", ", ".join(untrusted))

        end = keys[trusted[-1]]

        # Step 4: who is the message encrypted to?
        pkts = gpg(home, "--list-packets", "message.asc", check=False)
        recipient = pkts.split("pubkey enc packet")[1].split("keyid")[1].split()[0]
        print(f"\nmessage.asc is encrypted to subkey {recipient}")
        assert recipient in end["subkeys"], "message not encrypted to the end-of-chain key!"

        # Step 5: find the vault holding that key
        vault = None
        for v in sorted(glob.glob(os.path.join(HERE, "secrets", "vault-*.asc"))):
            if end["keyid"] in gpg(home, "--list-packets", v, check=False):
                vault = v
        print(f"Matching secret key: {os.path.relpath(vault, HERE)}")

        # Step 6: import it and decrypt
        gpg(home, "--import", vault, check=False)
        out = gpg(home, "--pinentry-mode", "loopback", "--passphrase", "",
                  "--decrypt", "message.asc", check=False)
        print("\n" + out)


if __name__ == "__main__":
    main()
