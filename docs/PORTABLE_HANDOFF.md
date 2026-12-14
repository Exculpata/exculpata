# Encrypted matter handoff

Use this workflow for a trusted recipient authorized to see the entire
matter. The package includes originals, authored text and private work
product. For a narrower disclosure, use the selected-original export
in the [review dossier](TRIAL_REVIEW.md) and check the original itself.

## Send a working copy

1. As the owner of an active matter, open **Review dossier → Encrypted handoff**.
2. Choose a unique passphrase of 12 to 1,024 characters. Leading and trailing
   spaces do not count toward the length check but do affect the key. Select
   **Download encrypted copy**. Keep the passphrase safe. Losing it can make
   the package unreadable.
3. Transfer the `.exculpata-matter` file to the intended recipient using your
   approved method. Confirm the recipient's identity and communicate the
   passphrase separately. Keep your original workspace and the package until
   the recipient has checked the copy.

The handoff leaves the source matter active. It provides no consent to
close or purge the matter. Follow the existing closure procedure separately.

## Open and review a copy

1. Sign in at the destination. Open **Create a matter → Open an encrypted
   matter package**. Supply a new matter name, the package and the passphrase.
   Choose a name distinct from the reserved **Incomplete portable import**.
2. Read the pinned **Portable handoff record** in the new matter. Check
   the original count, snapshot digest, Merkle root and review cautions.
   Compare them with the sender over a trusted channel where possible.
3. Check the new citations and review each imported draft. Recheck source
   roles, disputed accounts, entities and linked questions before relying
   on them. Decide separately who should have access.

A successful import creates a separate matter owned by the signed-in
recipient. Originals pass through destination intake and scanning controls.
Documents, versions and source collections receive fresh identifiers.
The copy retains relative paths, collection membership, collection intake
order and source classifications. Two deliveries of the same path remain distinct,
even when their filenames and bytes match. Collection times reflect the
sending workspace, including tied intake times. Registered files become
local copies without any connection to the sender's storage.
Existing accounts, credentials, permissions, sessions and
background jobs cannot be activated from the package.

Matter purpose and source roles become working context. Eligible entities,
assertions and notes require review. Reports and matched question edits
reopen as drafts. Trial assessments start unreviewed. Links need matching
support from the readmitted originals. Unsupported or dismissed records,
previous adjudications and older revisions may be available only in the
preserved snapshot. Keep the encrypted package. The destination requires
fresh approval.

## Verification and operating limits

New packages use envelope v2. Each transfer has a fresh 16-byte salt
and 8-byte random nonce prefix. Argon2id derives a 256-bit key from
the passphrase with a 32 MiB memory cost, 24 passes, four lanes and a
version-specific domain. HMAC-SHA-256 separates the data keys (rotated
every 1,024 records) from the terminal key. The reader accepts powers of
two from 64 KiB through 1 MiB. Export uses 1 MiB. Every AES-256-GCM tag
binds the complete header, record number and byte length. Each nonce
appends the unsigned 32-bit big-endian record number to the prefix.

An encrypted, separately authenticated final record commits to the chunk
count, byte length, SHA-256 and ordered Merkle root. A leaf hashes byte
0, the chunk number and length (both big-endian 32-bit integers), then
the exact bytes. A branch hashes byte 1 then its two child digests. Split
each nontrivial subtree at the greatest power of two below its size.
Omission, duplication, reordering, splicing, trailing bytes or damage
invalidate the package. The reader first authenticates a private
ciphertext snapshot in full. It authenticates that same copy again as
it writes the private archive, before creating a matter or admitting an
original. Existing v1 packages remain readable with their original
scrypt and single-tag AES-GCM parameters and 256 MiB format limit.
Older installations cannot open v2.

The destination rejects compressed ZIP members before decoding them.
It checks inventory, recorded hashes, coverage, source paths, matter
identity, actor pseudonym format and the separate Merkle commitment to
the snapshot and original files. Actor pseudonyms carry no permissions.
Anyone who knows the passphrase can prepare a new authenticated package.
Verify the sender independently.

### Plan space before transferring

The v2 framing ceiling is 16 TiB. The actual limit is lower under normal
deployment settings. Account for metadata, review history, encryption
overhead, uncompressed originals, ZIP directory and manifest budgets.
The archive verifier permits up to 100,000 payload entries. Matter quota,
destination upload-session limit on **all** originals, request body limits
at each proxy, scanner policy, free space and timeouts apply independently.
With the default 100 GiB upload session and 250 GiB matter quota, even
a package well below 250 GiB may be refused. Check local settings first.

Budget space for the upload spool, a private ciphertext copy, the
decrypted working archive, readmitted originals and derived data.
Export also needs private staging and encrypted output space. Keep
workspace and temporary storage private. In a synthetic single-original
2 GiB transfer the largest process used 111.758 MiB RSS. A repeat after
file identity checks peaked at 111.941 MiB. This measures
application export and readmission. Large inventories, metadata,
concurrent requests, file cache, scanners, legacy scrypt and other
external processes have separate costs. No universal 128 MiB guarantee
applies to every installation or mix of records.

After multipart parsing, each application instance allows one handoff
per signed-in principal and two total across preparation, download and
restore. HTTP 429 indicates both are busy or another handoff by this
principal is in progress. Authority is checked throughout download.
Unsupported record formats or schemas can prevent import, so use
compatible versions.

An authentication failure creates no matter. The application rechecks
the signed-in session before creating the copy. A later interruption,
loss of authority, scanning failure or storage failure can leave a separate
**Incomplete portable import**. The final rename and successful restore
audit commit together. Inspect an incomplete copy and the failure before
retrying. The application does not automatically purge incomplete copies.
