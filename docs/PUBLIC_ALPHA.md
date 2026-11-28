# Public contributor boundary

The maintainer authorizes publication of the environment-neutral source. The
current prerelease is community beta v0.1.0-beta.1. This is distinct from a
supported production release.
First-party Apache-2.0 approval is recorded in [release readiness](RELEASE_READINESS.md).
The repository does not publish private deployments or represent an operator's
endorsement. No model weights, credentials, or live evidence are distributed.

## Publication requirements

Before visibility changes, the maintainer checks the exact candidate and every
published branch, tag, and pull-request history; uses the generic sanitizer,
an independent secret scanner, and a private operator deny list kept outside
the repository; reviews synthetic media and third-party notices; and inspects
GitHub descriptions, discussions, logs, artifacts, releases, and settings.
False positives require a narrow, recorded disposition rather than removal of
the underlying check. New public author identities are deliberate; contributors
may publish their chosen author and committer email addresses. Maintainer-created
commits continue to use the validated GitHub no-reply identity.
The maintainer explicitly accepted the existing
author/committer email on commit `d2f1e779e70063b94fece1291169f547c7c44d83`.
The scanner records that reviewed attribution by exact commit and identity
digest, retaining only the already reviewed email attribution for those metadata
fields. It does not permit the address in file content, commit messages, other
commits, or unrelated identities. Operator deny terms still apply unless the
operator explicitly supplies the same exact commit/name/email through the
existing baseline-identity option. For this reviewed personal attribution, that
option covers only the named commit, never its ancestors. Keep the private audit and its deny terms outside Git.

Source publication does not ship a production image or promise installation,
hardware, recovery, legal accuracy, completeness, or confidential-workload
acceptance. The full supported-release requirements remain in
[release readiness](RELEASE_READINESS.md). Optional dependencies and models
have separate upstream terms; see [third-party notices](../THIRD_PARTY_NOTICES.md).

The maintainer also approved the exact author attribution on merge commit
`4b8d74be09f41a443abb705bed1c6ab8bb5371c7`. Its disposition follows the same
commit-and-identity boundary above and grants no exception to later commits.

The maintainer approved the existing attribution on commit
`f8ccae72b39704942c23caecb8195874a74e7699` under the same exact-commit and
identity-digest rule. This historical disposition does not rewrite published
history. This exception does not authorize later protected maintainer-address
attribution. Contributors retain their own authorship and may use their chosen
address, including on merge-queue squash commits. A maintainer's identity
applies only to commits created by that maintainer or on their behalf; it is not
an identity requirement for outside contributors. Preserve contributor authorship
when landing a PR, and use the maintainer's no-reply identity for any new merge
commit the maintainer creates. Publication checks, review requirements and branch
protections apply to every contributor.

The maintainer explicitly accepted keeping merge commit
`a8f4fbe36439a374746f9c2b2ca9660d89793044` in public history with its existing
author attribution. Its disposition uses only that exact commit and identity
digest, with the same metadata-only boundary above. It does not authorize any
future use of that attribution or relax operator deny checks. Do not use a merge
endpoint that cannot enforce the validated no-reply author; use the explicit
CLI author option or protected fast-forward procedure below.

Exact-commit public merge adjudications also recognize a complete
`Co-authored-by` trailer for a configured, validated GitHub no-reply identity.
Other message text, identities and commits retain the operator deny checks.
The Nemotron dependency lock has one exact package/version-line disposition for
a reviewed public CUDA dependency version that resembles a private IP address;
other files, package names, endpoints, secret rules and deny terms remain checked.

When using the GitHub CLI to merge, explicitly pass `--author-email` with the
public no-reply address validated for the reviewed head. The account default may
use a personal address even when local commits use no-reply attribution. If
GitHub rejects the public address, use a normal protected fast-forward of the
reviewed head when possible; do not remove branch protections or silently retry
with the account default.

The maintainer approved the existing author attribution on squash merges
`624fbe4dcfbae093c442955bfb6cc4b6be6fff3e` and
`6735691a938e42173c6c7a309b700be2e19c0668` for the October 9 merge train.
Each recorded disposition covers only its exact commit and identity digest.
It does not permit email addresses in content or messages, cover other commits,
or relax operator deny checks. The recorded dispositions do not change account
email or privacy settings.

## Contributor attribution and protected addresses

The author and committer **address fields**, and address spans inside
`Key: Name <email>` lines in Git's final trailer paragraph, block the maintainer
addresses in the `MAINTAINER_EMAIL_DIGESTS` set in
`scripts/publication-check.py`. Other addresses must pass
`parse_attribution_address()`: an ASCII RFC 5322 dot-atom local part (1-64 bytes),
with `[` and `]` also allowed as atom characters, followed by an ASCII domain
of at least two letter/digit/hyphen labels. Labels are 1-63 bytes, cannot start
or end with a hyphen, and the domain is at most 253 bytes. The last label may
be numeric. Leading, trailing and doubled local dots, quoted strings, whitespace,
NUL and non-ASCII bytes are unsupported. No provider or bot bypass applies.
Trailer keys are case-insensitive; the locator removes only ASCII space and tab
padding inside brackets. Identity fields are parsed exactly as Git returns them.
Protected whole addresses are hashed after ASCII lowercasing.

A failed parse reports `unsupported-attribution-address; use
parse_attribution_address() with one RFC 5322 dot-atom address`, without the value.
Original-byte content rules still run: a non-ASCII domain tail can leave an ASCII
email token and therefore produce an additional content finding. Only the
specific fixture with a non-ASCII first domain character has no email token.
Nameless brackets, brackets followed by text, continuation lines and non-final
paragraphs receive no attribution span and retain content rules only.

Only the bracketed address receives the trailer disposition. Names, subjects,
free-text message paragraphs, files, extracted metadata, archive members and
refs retain their existing content-email rules. `MAINTAINER_EMAIL_DIGESTS`
continues to protect the complete three-address set in those contexts. Each
digest is SHA-256 of the ASCII-lowercased address bytes; no Unicode normalization,
plus-alias stripping or provider-specific rewriting is performed. Findings report
`maintainer-email-address`, never the matched address.

All six reviewed exact historical commit-and-identity dispositions remain in
force for their original author/committer fields only. Operator deny terms,
secrets, paths and every other non-email rule still inspect the original bytes,
including the trailer address. CI and the local pre-push guard use this one
shared scanner. Keep future denylist inputs private and commit only normalized
digests, with synthetic test fixtures.

## Prevent disclosure before publishing

CI runs after content reaches GitHub. It cannot prevent an initial disclosure.
Install the local pre-push check in every publishing checkout:

```console
python3 scripts/install-publication-hook.py ~/.local/share/exculpata-publication-guard/reviewed-v1
```

Run the installer from a trusted, reviewed checkout with the Python environment
that contains the scanner dependencies. Both that environment and the new
installation directory must be outside the publishing checkout. Interpreter
symlinks must also resolve outside it. The installer
copies the reviewed scanner and hook, pins the interpreter, and enables isolated
Python execution for both hook and scanner, removing inherited Python environment
variables from the scanner process. Branch switches cannot replace this installed code. Reinstall
reviewed updates into a new directory. Do not point `core.hooksPath` at the
branch-owned `.githooks` directory.

The hook scans every outgoing branch/tag and its reachable history in an
isolated temporary repository before Git transmits objects, including every
reachable annotated tag object. CI also runs on tag pushes. Install `pypdf`
and `ffprobe` as described in the publication checklist; missing inspection
dependencies block publication. The exact public GitHub web-flow merge-service
address and Dependabot's public no-reply identity
`49699333+dependabot[bot]@users.noreply.github.com` are recognized. Dependabot's
Signed-off-by trailer is recognized only when the whole line is that bot's
sign-off; the same support mailbox anywhere else still blocks. Other non-example
addresses in content and configured deny terms still block. Contributor
author/committer address fields follow the hash policy above.
A removed file still exists in history and
still blocks. Keep sensitive work in a separate repository with no public
remote. Never use mirror pushes or push private deployment histories.

Operators developing alongside private deployments must additionally configure
an owner-only deny file outside the checkout:

```console
git config --local exculpata.requirePrivatePublicationCheck true
git config --local exculpata.publicationDenyFile /secure/path/private-deny.txt
```

Exact public clone URL and author-identity exceptions use the scanner's
documented adjudication options. The hook reads `exculpata.publicCloneUrl`,
`exculpata.publicGitIdentity` (tab-separated name/email), and
`exculpata.publicBaselineIdentity` (tab-separated commit/name/email).
The same suffixes under `recordbench.` are still read when the `exculpata.`
entry is absent.
Do not add general exceptions for private names or paths.

### Reviewed binary media and digest allowlist

Verified binary image formats (`.gif`, `.png`, `.jpg`, `.jpeg`, `.webp`) skip
noisy text-pattern matching over compressed pixel streams while still enforcing
container validation, raw PEM secret markers, filename rules, and full scanning
of all extracted metadata (GIF comment/plain-text/application blocks, PNG
`tEXt`/`zTXt`/`iTXt`/`eXIf` chunks, JPEG `COM`/`APP` segments, WebP metadata
chunks, trailing bytes after end-of-image markers, and `exiftool` tags when
installed). Malformed or spoofed image files fail closed (`media-inspection-failed`
plus raw-byte scanning). Audio and video files continue to inspect tags with
`ffprobe`.

Reviewed exact-blob dispositions for audio/video media can be recorded in
`scripts/publication_media_allowlist.json` (bundled with the external pre-push
hook; never read from an untrusted candidate branch). The file uses schema
version `1` with an `entries` array where every entry requires four exact keys:

```json
{
  "schema_version": 1,
  "entries": [
    {
      "sha256": "<64-lowercase-hex-sha256>",
      "reason": "Why the reviewed binary media blob has a benign raw-byte collision",
      "approver": "maintainer-handle",
      "expires_on": "YYYY-MM-DD"
    }
  ]
}
```

Malformed entries, unknown keys, symlinks, invalid dates, and expired
`expires_on` dates (UTC) fail closed. Decoded metadata, filenames, and secret
markers remain checked for every allowlisted blob.

Hooks are local safeguards, not a security sandbox: another client, an API
upload, or `--no-verify` can bypass them. Maintainers must not bypass the check.
Review outgoing issue/PR text, comments, screenshots, attachments, workflow
logs, package metadata, and release assets separately before upload. Never
paste production output into a public report, even when filing a bug. Use a
content-free description and reproduce it with synthetic material.

GitHub secret scanning/push protection covers supported secret patterns, not
arbitrary private case facts. A passing scan is evidence of checks performed,
not a guarantee that all confidential information was recognized. If a leak is
suspected, stop publishing and report privately; removing it in a later commit
does not remove public copies or history. Revoke exposed credentials first.

## Merge and automation boundary

Follow the single [review policy](QUALITY_GATES.md#review-policy) and its
[CI scope rules](QUALITY_GATES.md#ci-scope). Publication requirements above
continue to apply independently of review.

External contributor workflows require maintainer approval. Use hosted runners
with synthetic fixtures; do not attach private infrastructure or deployment
credentials to public Actions. Default workflow permissions are read-only and
actions are pinned to full commits. Keep force pushes and branch deletion blocked.
Release tags, including historical protected tags, remain immutable.

Publication identity dispositions support SHA-1 and SHA-256 repository object IDs.
