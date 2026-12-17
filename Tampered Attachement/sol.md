## Dummy keyring

```bash
export GNUPGHOME=$(mktemp -d) 
```

## Importing keys

```bash
gpg --import archivist.asc
```

## Checking sigs

```bash
$ gpg --verify message.txt.sig
gpg: assuming signed data in 'message.txt'
gpg: Signature made Wed 02 Dec 2026 03:45:20 PM CET
gpg:                using RSA key D451F5BD22C0660F37A91EB40EF19506DA5D03AC
gpg: Good signature from "Attachment Archivist <archivist@attachments.ctf>" [unknown]
gpg: WARNING: This key is not certified with a trusted signature!
gpg:          There is no indication that the signature belongs to the owner.
Primary key fingerprint: C5B8 DBC4 8687 AC2B 8E96  3903 311C 696A 8C09 4795
     Subkey fingerprint: D451 F5BD 22C0 660F 37A9  1EB4 0EF1 9506 DA5D 03AC

$ gpg --verify attachments/part1.txt.sig
gpg: assuming signed data in 'attachments/part1.txt'
gpg: Signature made Wed 02 Dec 2026 03:45:20 PM CET
gpg:                using RSA key D451F5BD22C0660F37A91EB40EF19506DA5D03AC
gpg: Good signature from "Attachment Archivist <archivist@attachments.ctf>" [unknown]
gpg: WARNING: This key is not certified with a trusted signature!
gpg:          There is no indication that the signature belongs to the owner.
Primary key fingerprint: C5B8 DBC4 8687 AC2B 8E96  3903 311C 696A 8C09 4795
     Subkey fingerprint: D451 F5BD 22C0 660F 37A9  1EB4 0EF1 9506 DA5D 03AC

$ gpg --verify attachments/part2.txt.sig
gpg: assuming signed data in 'attachments/part2.txt'
gpg: Signature made Wed 02 Dec 2026 03:45:20 PM CET
gpg:                using RSA key D451F5BD22C0660F37A91EB40EF19506DA5D03AC
gpg: Good signature from "Attachment Archivist <archivist@attachments.ctf>" [unknown]
gpg: WARNING: This key is not certified with a trusted signature!
gpg:          There is no indication that the signature belongs to the owner.
Primary key fingerprint: C5B8 DBC4 8687 AC2B 8E96  3903 311C 696A 8C09 4795
     Subkey fingerprint: D451 F5BD 22C0 660F 37A9  1EB4 0EF1 9506 DA5D 03AC

$ gpg --verify attachments/part3.txt.sig
gpg: assuming signed data in 'attachments/part3.txt'
gpg: Signature made Wed 02 Dec 2026 03:45:20 PM CET
gpg:                using RSA key D451F5BD22C0660F37A91EB40EF19506DA5D03AC
gpg: BAD signature from "Attachment Archivist <archivist@attachments.ctf>" [unknown]
```
