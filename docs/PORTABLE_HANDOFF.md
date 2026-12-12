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

The envelope uses a random salt and nonce, scrypt and AES-256-GCM. The
reader authenticates the complete header and ciphertext before writing
plaintext. It rereads the upload in chunks of at most 1 MiB, authenticates
again and then checks the staged archive. The reader rejects compressed
ZIP members before decoding them. It checks inventory, recorded hashes,
coverage, source paths, matter identity, actor pseudonym format and the
Merkle commitment to the snapshot and original files. Actor pseudonyms
carry no permissions. Anyone who knows the passphrase can prepare a new
authenticated package. Verify the sender independently.

The 256 MiB ceiling includes uncompressed originals, history, metadata and
encryption overhead. Destination upload, storage and free-space limits
also apply. After multipart parsing, each application instance allows one
handoff operation per signed-in principal and two total across export
preparation and restore. A busy instance returns HTTP 429. Retry later.
The upload can spool to local disk. Export preparation, verification and
intake still need memory for cryptography, archive records and originals.
Protect the workspace disk, temporary files and local backups.
Unsupported snapshot formats and unrecognized record structures can
prevent handoff. Keep both installations on a compatible version.

An authentication failure creates no matter. The application rechecks
the signed-in session before creating the copy. A later interruption,
loss of authority, scanning failure or storage failure can leave a separate
**Incomplete portable import**. The final rename and successful restore
audit commit together. Inspect an incomplete copy and the failure before
retrying. The application does not automatically purge incomplete copies.
