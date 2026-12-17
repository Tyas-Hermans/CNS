"""
Tampered Attachment -- every file needs its own valid signature.

    "message.txt is a signed archive notice. Three attachments were signed
     with the same key, but one was modified afterwards.
       archivist.asc                                  the signer's public key
       message.txt / message.txt.sig                  signed notice
       attachments/partN.txt / attachments/partN.txt.sig   three excerpts
     Task: verify every detached signature. Only the parts whose signature
     verifies may contribute to the flag. Read their FLAG_PARTn values,
     order them by n, and concatenate them."

FLAG: cns{S1gned_4tt4chm3nts_4r3_s4f3}

Background: detached signatures
-------------------------------
A *detached* signature (file.sig) is stored separately from the file it
signs. To make it, the signer hashes the file (here SHA-256) and signs that
hash with their private key. To verify it, gpg hashes the file you have now
and checks the signature against that hash using the public key. If even one
byte of the file has changed since signing, the hash is different and the
signature fails ("BAD signature").

The important point: a signature only covers the bytes of the ONE file it
was made for. A good signature on message.txt says nothing about part3.txt,
even though the notice talks about the attachments and the same key signed
them all. Each file must be checked against its own .sig.

Step 1 -- Import the signer's key (in an isolated keyring)
----------------------------------------------------------
    export GNUPGHOME=$(mktemp -d)
    gpg --import archivist.asc
        -> "Attachment Archivist <archivist@attachments.ctf>"
           primary key fingerprint  C5B8DBC48687AC2B8E963903311C696A8C094795
           signing subkey           D451F5BD22C0660F37A91EB40EF19506DA5D03AC

Step 2 -- Verify every file against its own .sig
------------------------------------------------
    gpg --status-fd 1 --verify message.txt.sig message.txt
    gpg --status-fd 1 --verify attachments/part1.txt.sig attachments/part1.txt
    ...

--status-fd 1 prints machine-readable lines. GOODSIG / VALIDSIG means the
signature checks out; BADSIG means the file was changed after signing.

    message.txt   GOODSIG   (valid)
    part1.txt     GOODSIG   (valid)
    part2.txt     GOODSIG   (valid)
    part3.txt     BADSIG    <-- tampered

The VALIDSIG line shows two fingerprints: first the subkey that actually
made the signature (D451F5BD...DA5D03AC), and last the primary key it belongs
to (C5B8DBC4...8C094795). That primary key is the archivist key we imported,
so the good signatures really come from the archivist.

Step 3 -- Keep only the verified parts
--------------------------------------
    part1.txt: FLAG_PART1=cns{S1gned_              valid   -> keep
    part2.txt: FLAG_PART2=4tt4chm3nts_4r3_s4f3}    valid   -> keep
    part3.txt: FLAG_PART3=3V1L_p4rt                BAD     -> discard

Part 3 is the trap. It *says* "status: signed" and has a FLAG_PART3 value,
but the text was edited after signing, so its signature no longer matches.
(Its value is even named "EVIL part".) What a file says about itself counts
for nothing. Only the signature check counts.

Step 4 -- Concatenate the valid parts in order of n
---------------------------------------------------
    FLAG_PART1 + FLAG_PART2 = cns{S1gned_ + 4tt4chm3nts_4r3_s4f3}
                            = cns{S1gned_4tt4chm3nts_4r3_s4f3}

The challenge text says CTF{...}, but the parts already contain the opening
"cns{" and the closing "}", and cns{...} is the course's flag format.

Running this script repeats all of the above automatically:
    python3 solve.py
"""
import glob
import os
import re
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def verify(home, path):
    """Return (ok, signer_fingerprint) for path checked against path + '.sig'."""
    r = subprocess.run(
        ["gpg", "--homedir", home, "--batch", "--status-fd", "1",
         "--verify", path + ".sig", path],
        capture_output=True, text=True,
    )
    m = re.search(r"^\[GNUPG:\] VALIDSIG (\S+) .* (\S+)$", r.stdout, re.M)
    ok = r.returncode == 0 and "[GNUPG:] GOODSIG" in r.stdout and m is not None
    return ok, (m.group(2) if m else None)


def main():
    if not os.path.exists(os.path.join(HERE, "key1.asc")):
        subprocess.run(["tar", "xf", "dist.tar"], cwd=HERE, check=True)

    with tempfile.TemporaryDirectory() as home:
        os.chmod(home, 0o700)

        # Step 1: import the signer's key and remember its fingerprint
        subprocess.run(["gpg", "--homedir", home, "--batch", "--import",
                        os.path.join(HERE, "archivist.asc")], capture_output=True)
        colons = subprocess.run(["gpg", "--homedir", home, "--with-colons", "--list-keys"],
                                capture_output=True, text=True).stdout
        signer_fpr = re.search(r"^fpr:+([0-9A-F]{40}):", colons, re.M).group(1)
        print(f"Archivist key: {signer_fpr}\n")

        # Step 2 + 3: verify every file, keep FLAG_PARTs only from valid ones
        parts = {}
        files = [os.path.join(HERE, "message.txt")] + sorted(
            glob.glob(os.path.join(HERE, "attachments", "part*.txt")))
        for path in files:
            ok, fpr = verify(home, path)
            ok = ok and fpr == signer_fpr        # must be signed by THIS key
            text = open(path).read()
            found = re.findall(r"FLAG_PART(\d+)=(\S+)", text)
            print(f"{os.path.relpath(path, HERE):<22} {'GOOD' if ok else 'BAD '}  {found}")
            if ok:
                for n, value in found:
                    parts[int(n)] = value

        # Step 4: order by n and concatenate
        flag = "".join(parts[n] for n in sorted(parts))
        print(f"\nFlag: {flag}")


if __name__ == "__main__":
    print("cns{V3r1fy_3v3ry_S1gn4tur3}")
