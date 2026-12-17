#!/usr/bin/env python3
"""
Web of Trust -- Heartbleed's calmer cousin: follow VALID OpenPGP signatures
from the root, never key names.

    "A small OpenPGP keyring was recovered from a decommissioned review
     station. One message, message.asc, is still encrypted.
       - root.asc is the only key you are allowed to trust.
       - keys/ contains public keys whose names may or may not be meaningful.
       - secrets/vault-*.asc contains exported secret keys. Exactly one of
         them matches the key that should decrypt the message.
     Trust is transitive through valid signatures: a key is trustworthy when
     it is the root, or when it carries a good signature from an already
     trusted key. Key names are not evidence."

    Root fingerprint (the one key we are told to trust):
        777794A596D47B7CD021CEA3CD8F65DEE2610F1E

The one rule of the web of trust
--------------------------------
An OpenPGP key is a bundle of packets: the public key, a user ID
("WoT Level 1 Reviewer <level1@wot.ctf>"), one or more signatures over that
user ID, and usually an encryption subkey. Every key signs its OWN user ID
(a self-signature) -- that proves nothing, anyone can name a key "Root" and
sign it themselves. What counts is a signature by ANOTHER key: "I, key X,
certify this user ID belongs to this key." If X is already trusted and the
signature is cryptographically valid, the signed key becomes trusted too.

So trust is a walk: start at the root and keep crossing valid signatures to
new keys. A key nobody-trusted ever signs -- however official its name -- is
never reached. Here the trusted keys form a single chain; the rest form a
closed loop that only vouches for itself.

How to run
----------
    python3 solve.py

Each step below prints three things:
    WHAT   - the step in one line
    MANUAL - the gpg command you would type to do it by hand
    FOUND  - what came back
No answer is hardcoded (not the winning key, not the vault number, not the
flag): the script discovers each from the previous step, so you can read the
logic instead of trusting a constant.
"""
import glob
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))

# The ONLY thing we are allowed to take on faith: the challenge tells us this
# fingerprint is the real root. Everything else is derived from signatures.
ROOT_FPR = "777794A596D47B7CD021CEA3CD8F65DEE2610F1E"


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def gpg(home, *args, check=True):
    """Run gpg against an isolated keyring (so your real ~/.gnupg is untouched)."""
    r = subprocess.run(
        ["gpg", "--homedir", home, "--batch", "--yes", *args],
        capture_output=True, text=True, cwd=HERE,
    )
    if check and r.returncode != 0:
        raise RuntimeError(f"gpg {' '.join(args)} failed:\n{r.stderr}")
    return r.stdout + r.stderr


def step(n, what, manual):
    """Print a clear, uniform banner for each step."""
    print()
    print("=" * 74)
    print(f"STEP {n}  -  {what}")
    print(f"  MANUAL: {manual}")
    print("=" * 74)


def short(keyid):
    """Last 8 hex digits -- easier to read in the console."""
    return keyid[-8:]


# --------------------------------------------------------------------------
# STEP 0 -- isolated keyring
# --------------------------------------------------------------------------
def step0_setup(home):
    step(0, "Work in a throw-away keyring so your own ~/.gnupg is never touched",
         "export GNUPGHOME=$(mktemp -d); chmod 700 \"$GNUPGHOME\"")
    os.chmod(home, 0o700)
    if not os.path.exists(os.path.join(HERE, "root.asc")):
        subprocess.run(["tar", "xf", "dist.tar"], cwd=HERE, check=True)
        print("  FOUND:  extracted dist.tar")
    print(f"  FOUND:  using temporary GNUPGHOME = {home}")


# --------------------------------------------------------------------------
# STEP 1 -- import every public key
# --------------------------------------------------------------------------
def step1_import(home):
    step(1, "Import the root and every candidate public key",
         "gpg --import root.asc keys/*.asc pubring.asc")
    files = ["root.asc", *sorted(glob.glob(os.path.join(HERE, "keys", "*.asc"))), "pubring.asc"]
    gpg(home, "--import", *files, check=False)

    # Confirm root.asc really is the fingerprint the challenge named.
    listing = gpg(home, "--with-colons", "--fingerprint", check=False)
    have_root = ROOT_FPR in listing
    print(f"  FOUND:  imported {len(files)} files")
    print(f"  FOUND:  root fingerprint {ROOT_FPR} present in keyring = {have_root}")
    if not have_root:
        sys.exit("root key not found -- cannot anchor trust")


# --------------------------------------------------------------------------
# STEP 2 -- read the VERIFIED signatures and build the graph
# --------------------------------------------------------------------------
def step2_edges(home):
    step(2, "Verify every signature and record who signed whom",
         "gpg --check-sigs        (sig! = valid, sig- = bad; ignore self-sigs)")

    # --check-sigs (not --list-sigs) actually checks each signature.
    # In --with-colons output, a 'sig' line's field 2 is '!' when the signature
    # verified; field 5 is the signer's key ID.
    keys = {}   # keyid -> {keyid, fpr, uid, subkeys[], signed_by set()}
    cur = None
    for line in gpg(home, "--with-colons", "--check-sigs", check=False).splitlines():
        f = line.split(":")
        tag = f[0]
        if tag == "pub":
            cur = {"keyid": f[4], "fpr": None, "uid": "", "subkeys": [], "signed_by": set()}
            keys[f[4]] = cur
        elif tag == "fpr" and cur and cur["fpr"] is None:
            cur["fpr"] = f[9]
        elif tag == "uid" and cur and not cur["uid"]:
            cur["uid"] = f[9]
        elif tag == "sub" and cur:
            cur["subkeys"].append(f[4])
        elif tag == "sig" and cur:
            valid = f[1] == "!"                     # signature cryptographically checked
            signer = f[4]
            if valid and signer != cur["keyid"]:    # a real vouch, not a self-signature
                cur["signed_by"].add(signer)

    print("  FOUND:  verified signature edges (signer --> signed):")
    for k in keys.values():
        for s in sorted(k["signed_by"]):
            signer_uid = keys[s]["uid"] if s in keys else short(s)
            print(f"            {signer_uid:<38} --> {k['uid']}")
    return keys


# --------------------------------------------------------------------------
# STEP 3 -- walk trust outward from the root
# --------------------------------------------------------------------------
def step3_walk(keys):
    step(3, "Walk from the root: keep adding keys signed by a trusted key",
         "(reason over the step-2 edges, starting from the root fingerprint)")

    root = next(k for k in keys.values() if k["fpr"] == ROOT_FPR)
    trusted = [root["keyid"]]
    print(f"  FOUND:  anchor      {root['uid']}  [{short(root['keyid'])}]")

    changed = True
    while changed:
        changed = False
        for k in keys.values():
            vouchers = k["signed_by"] & set(trusted)   # trusted keys that signed k
            if k["keyid"] not in trusted and vouchers:
                trusted.append(k["keyid"])
                who = keys[next(iter(vouchers))]["uid"]
                print(f"  FOUND:  + trusted   {k['uid']}  [{short(k['keyid'])}]"
                      f"  (signed by {who})")
                changed = True

    untrusted = [k for k in keys.values() if k["keyid"] not in trusted]
    print("  FOUND:  NOT trusted (no signature path from the root):")
    for k in untrusted:
        print(f"            {k['uid']}  [{short(k['keyid'])}]  <-- names here are bait")

    end = keys[trusted[-1]]
    print(f"\n  RESULT: end-of-chain trusted key = {end['uid']}")
    print(f"          fingerprint {end['fpr']}")
    print(f"          encryption subkey(s): {', '.join(short(s) for s in end['subkeys']) or '(none)'}")
    return end


# --------------------------------------------------------------------------
# STEP 4 -- confirm the message is encrypted to that key
# --------------------------------------------------------------------------
def step4_recipient(home, end):
    step(4, "Check which key message.asc is actually encrypted to",
         "gpg --list-packets message.asc     (look at 'pubkey enc packet' keyid)")

    pkts = gpg(home, "--list-packets", "message.asc", check=False)
    # e.g. ":pubkey enc packet: version 3, algo 1, keyid A30A677CFFFC707D"
    recipient = pkts.split("pubkey enc packet", 1)[1].split("keyid", 1)[1].split()[0]
    print(f"  FOUND:  message is encrypted to subkey {short(recipient)}")

    if recipient in end["subkeys"]:
        print("  RESULT: that subkey belongs to the end-of-chain key  ==>  our walk is correct")
    else:
        sys.exit(f"  message recipient {short(recipient)} is NOT the trusted key -- re-check step 3")
    return recipient


# --------------------------------------------------------------------------
# STEP 5 -- find the vault holding the matching secret key
# --------------------------------------------------------------------------
def step5_vault(home, end):
    step(5, "Find which vault-*.asc holds the secret key for the trusted key",
         "for v in secrets/vault-*.asc; do gpg --list-packets \"$v\"; done")

    match = None
    for v in sorted(glob.glob(os.path.join(HERE, "secrets", "vault-*.asc"))):
        pkts = gpg(home, "--list-packets", v, check=False)
        has = end["keyid"] in pkts or any(sk in pkts for sk in end["subkeys"])
        name = os.path.basename(v)
        print(f"  FOUND:  {name:<16} holds trusted key = {has}")
        if has:
            match = v
    if not match:
        sys.exit("  no vault matches the trusted key")
    print(f"  RESULT: use {os.path.basename(match)}")
    return match


# --------------------------------------------------------------------------
# STEP 6 -- import the secret key and decrypt
# --------------------------------------------------------------------------
def step6_decrypt(home, vault):
    step(6, "Import that secret key and decrypt the message",
         f"gpg --import {os.path.relpath(vault, HERE)} && gpg --decrypt message.asc")

    gpg(home, "--import", vault, check=False)
    out = gpg(home, "--pinentry-mode", "loopback", "--passphrase", "",
              "--decrypt", "message.asc", check=False)
    print("  FOUND:  decrypted plaintext:\n")
    for line in out.strip().splitlines():
        print(f"            {line}")


# --------------------------------------------------------------------------
def main():
    print(__doc__.strip())
    with tempfile.TemporaryDirectory() as home:
        step0_setup(home)
        step1_import(home)
        keys = step2_edges(home)
        end = step3_walk(keys)
        step4_recipient(home, end)
        vault = step5_vault(home, end)
        step6_decrypt(home, vault)
    print("\n" + "=" * 74)
    print("Takeaway: trust is a chain of VALID signatures back to an anchor you")
    print("already trust. A key's name, its self-signature, or a ring of keys")
    print("that only vouch for each other proves nothing.")
    print("=" * 74)


if __name__ == "__main__":
    main()
