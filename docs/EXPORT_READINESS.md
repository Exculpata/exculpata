# Final bundle readiness

Status: implemented for issue #28; source validation below. Deployment is an
operator action after reviewed merge.

## Staff workflow

Choose **Check export** from Work product or the final-export opportunity on
Close matter. The result shows when inspection started and whether a complete
bundle could be prepared from current saved work. A blocked Report appears by
title with an **Open** link to its ordinary Report page and a repair message.
Review source support and retain useful writing before changing unsupported
sections. Return to the check, then download and verify the resulting bundle.

A check preserves saved work and source bytes. It does not download or save an
export. Later edits, source removal or work still running can change readiness;
final download always validates again. Original source bytes remain excluded.
The page shows that remaining checks did not finish after an error, rather than
claiming that unexamined work is ready. Other failures retain the normal bundle
error and recovery text. After a failed close, affected Report titles and messages
remain visible without edit links: ordinary Report editing is unavailable once
closing has begun. The page directs staff back to Close matter for recovery.

## Shared validation and limits

`prepare_matter_work_product` in `workbench.py` is the common preparation helper
for check and download. It retains permissions, source-version checks, frozen
failed-close handling, saved-work count/byte limits, format validation and ZIP
packaging. The explicitly requested check may prepare and discard the entire
bounded artifact in memory; no archive, snapshot or export receipt is persisted.
Ordinary Work product and Close matter page loads do not prepare an export.
Existing [Report export limits](REPORT_EXPORTS.md) still apply.

Inspection collects Report errors from the existing bounded snapshot (at most
500 Reports, 10,000 section/source-reference rows and 32 MiB of Report metadata).
It stops before later packaging if Reports fail; download retains its original
first-error behavior. A successful preview provides no cached download authority.
The result is `Cache-Control: no-store`, with HTML or explicit JSON response
containing readiness, inspection time, problem, Report links and download URL.
A Report’s `url` is empty when repair navigation is unavailable after failed close.

The existing matter-response export lease blocks closure during inspection and
remains held through response delivery, with cleanup on success and failure.
Membership is checked again after preparation before results are returned.
Failed-close checks retain the existing owner/administrator boundary and frozen
catalog rules; they never reopen quarantined processing state. Inspection does
not edit source, Report, membership, assignment, lifecycle or deletion state.
Its content-minimized audit records only completion/attention and problem count;
normal temporary activity bookkeeping remains within the existing boundary.

## Original issue #28 validation and recovery

Generated HTTP regressions first reproduced the absent check route. Fourteen
new cases cover ready and blocked results, multiple Report repair links,
preserving written sections through normal repair and final export, late source
removal, four capacity limits, packaging failures, refusal of concurrent closure,
Report revision preservation, failed-close recovery with and without citations,
foreign-owner canaries, and access revoked after packaging. The failed-close
regression follows rendered actions, reproducing the former Report-link 404 and
verifying that Close matter recovery opens while quarantined sources stay closed. The new and existing
Report-bundle tests pass together: **34 passed**.

Real Chrome acceptance (`scripts/browser-accept-reports-bundle.py
--verify-readiness`) passes all **12 workflows**. It uploads generated material,
opens exact cited support, edits and finalizes a Report, checks readiness without
a download, removes its source, follows the blocked Report link, retains the
written conclusion while removing the unsupported section, checks again and
verifies the current Report in the final ZIP. It also covers foreign-owner denial,
ordinary download failure and final owner closure with external originals intact.
A generated closure failure also verifies the blocked result without Report edit
links, opens Close matter recovery and completes a deliberate deletion retry.
Ready, blocked and failed-close pages were visually checked at 1440 and 430 pixels without
page overflow. The ordinary seven-flow mode remains available.

No schema, source-registry, dependency or stored export-format change is included.
Source rollback removes the check while retaining current exports and saved work;
no migration or state repair is required. Preview performs bounded full export
work, so it costs roughly a download's preparation and is not a cheap background
health check. Repair remains the user's decision; it never removes work or source
references automatically. `make check` passes **1059 application tests** with nine optional skips and all
**194 transcription tests**, compilation, both Compose graphs and publication
inspection. Follow the [review policy](QUALITY_GATES.md#review-policy) before merge.

## Offline Courtroom Binder 4.0

Choose **Export Offline Courtroom Binder** to take a copy of the matter into
a disconnected room. The binder contains original evidence and work product.
Protect the entire ZIP and extracted folder. Later membership changes cannot
recall copies already downloaded. The standard work-product export still
excludes originals.

1. Save the comparisons, dated notes and clips you intend to present. Check
   both original passages and the exact playback boundaries. The deck includes
   undismissed dual-cited notes, cited events and dated entries, and rendered
   clips. Review status stays visible. Review the deck privately before
   using it, especially when it includes unconfirmed material.
2. Download the complete ZIP. Keep the SHA-256
   of `manifest.json` separately from the folder on a trusted device. The
   download also reports this value in `X-Courtroom-Manifest-SHA256`.
   Save the independent Merkle root shown beside the download link as well.
   API clients obtain it from `X-Exculpata-Root-SHA256`. Each HTTP download
   gets a fresh root, even on unchanged evidence. Keep it with the download
   date and filename. Use the trusted verifier described below on the unopened
   ZIP, then extract it into a clean folder. An altered viewer could falsely
   report success.
3. Open `index.html` in a browser that permits local files, WebCrypto and
   folder selection. The initial badge checks the embedded evidence list,
   proof chains, citation digests, coverage and receipt math. Paste the
   independently retained Merkle root. Click **Verify
   folder** and select the extracted folder. This authorizes local reads of
   sibling files. Nothing is uploaded. Check that all files pass and that
   the displayed manifest hash matches the separately retained value.
4. Verification leaves the preview empty. Choose an exhibit to inspect
   privately or click **Present deck** to open the verified deck on the
   private screen. Use the arrow keys to step,
   **Show page** to widen a crop and **Exit** to return. A missing or
   altered file disables the deck. Re-extract a trusted archive or regenerate
   it from the authorized workspace. Never repair a mismatch by replacing
   the recorded digest with the digest of the suspect copy.

The canonical manifest lists every member except itself, including the
viewer. The viewer commits to the evidence list excluding itself and the v2 sidecar.
The independent v2 root binds that viewer, every original, the manifest
metadata and hashes of all other members except the v2 sidecar itself.
An attacker able to replace both can recompute both digests. A trusted
external hash is essential for authenticating a copy. For independent
verification with the matching Exculpata Python package installed, use
`verify_courtroom_binder(folder, expected_sha256=trusted_hash)` from
`case_intelligence.courtroom_integrity`. It returns a boolean and needs
neither a running server nor a model. It also replays the underlying
production and reference audits. The browser checks their commitments and
counts without re-parsing native load files. Verification cannot establish
recognition accuracy, completeness of production, credibility or legal meaning.

The uncompressed binder budget is 250 MiB. The optional `?scope=cited`
selection narrows originals only. It still includes work product and omits
proofs whose recorded inventory extends beyond those originals. The viewer
reports the omitted count. Omit the parameter or use `?scope=all` for all
originals. Unknown or repeated scope values block export. Only answers saved
with a proof can supply one.
Page previews depend on local rendering support. Unresolved coordinates leave
the full page visible. Trimming requires FFmpeg and a supported recording
interval from one second to ten minutes. Check the actual rendered clip list
before travel. Where trimming is unavailable, a comparison can mark the
source interval on the original. Browser codec support and fullscreen
permissions vary. A raw recording position is relative to that recording,
and only explicitly dated, comparable clocks produce a signed difference.

### Two screens

Keep the entire main browser window on a private monitor. Disable screen
mirroring and system notifications. The console's notes, questions, answer
branches, receipt details and **Present deck** are private work product.
Notes entered into the offline console last only for the open page. Edit
saved questions in the authorized workspace before exporting.

1. After verification, choose **Launch Jury Display**. Move the blank
   pop-up to the second monitor. Confirm **Display ready** before publishing.
   Double-click its background for full screen where supported.
2. Select a stamped page or clip in the console. Use Ctrl+K or Cmd+K to
   search the exhibit list. **Denies or forgets** retrieves the original
   quotation in the console. Check its context. **Publish Exhibit** is a
   separate action. Only verified PNGs or rendered audio and video clips
   are eligible. The display uses a digest prefix as the exhibit stamp.
3. Use **Zoom Callout Box** when a measured box exists. **Side-by-Side
   Impeachment** accepts two pages or a page and a clip. Two different
   clips require reviewer confirmation that their trimmed start instants
   coincide. Playback uses elapsed-time correction in the receiving
   browser. Check synchronization and sound on the actual hardware.
   It provides no automatic clock calibration or frame-accurate guarantee.
4. **Blank display** or Escape clears the projection. Verify blanking in
   the room. A disconnected receiver also clears itself after missing the
   console's heartbeat. Close both windows when finished. The receiver checks
   a separate per-launch authentication key and increasing command numbers
   alongside the Merkle paths. An invalid or replayed display command locks
   the receiver. Verify the folder again and launch a new display.

The browser must support WebCrypto, BroadcastChannel, local file reads,
blob windows and the selected codecs. Restrictive browser policies can
prevent local-window messaging or audio playback. Rehearse with a
synthetic matter on the exact presentation equipment. Never mirror the
private screen as a workaround. A browser or operating system under hostile
control falls outside this trust model.

### Independent proof and selective disclosure

**To prove membership in a previously downloaded binder, use that exact
private ZIP and its separately recorded root.** A new HTTP request always
commits a new snapshot. The response includes `X-Exculpata-Root-SHA256`
and identifies the commitment in `X-Exculpata-Root-Kind`.

| Download | Root kind | What to retain |
| --- | --- | --- |
| Private binder | `private-binder` | Binder root and `X-Courtroom-Manifest-SHA256` |
| Independent HTTP disclosure | `independent-disclosure` | Its new root and `X-Exculpata-Proof-SHA256` |

**Opening a retained binder** uses the same root for all three commands.

Use a trusted copy of [the standalone verifier](../tools/verify_exculpata_proof.py)
with Python 3.12. Retain the root separately and check the unopened ZIP
before extracting anything. The verifier reads the ZIP in memory and
compares the bundled script byte for byte against the trusted copy.
Run the trusted copy from the same release, outside the package.

```sh
python3 -I -S tools/verify_exculpata_proof.py binder.zip --root "$TRUSTED_ROOT"
python3 -I -S tools/verify_exculpata_proof.py binder.zip --root "$TRUSTED_ROOT" \
  --select "$RECORD_ID" --output selected.zip
python3 -I -S tools/verify_exculpata_proof.py selected.zip --root "$TRUSTED_ROOT" --selective
```

The selector verifies the private binder, constructs a new opening and
verifies that ZIP against the retained root before writing it. Verify
the resulting file with `--selective` before sharing. It requires a selective opening with
membership paths and rejects full binders and private seeds. The only
permitted ZIP members are the verifier, the proof and the exact originals
named by that proof. The verifier rejects unsafe and duplicate paths,
symlinks, unsupported ZIP metadata, altered bytes and contents exceeding
250 MiB. Keep the exported ZIP intact. Repacking can change its format.

For local integration, `portable_proof.verify_zip(source, expected_root=root,
selective=True)` accepts a path, ZIP bytes or a seekable binary stream.
It returns the verified proof or raises `ValueError`. The CLI and
`verify_directory` also support extracted folders. Use a fresh empty
folder. In an extracted opening, verification covers all top-level files
and the originals tree. The CLI warns about unrelated subfolders outside
that scope. Never share such a folder. Verify the selective ZIP itself.

Select a record ID from the private `proof.json` file. Repeat `--select`
to include additional records. The
new archive opens those records, their supporting dependencies and the
**complete original bytes** for every selected source. A callout does
not redact the rest of the page or document. Examine the selected originals,
embedded text, attachments and metadata before distribution. Keep the
private ZIP, its seed and work product separate. Offline selection has no
connection to the current workspace. Recheck access, roles and source
versions there before sharing a historical opening.

**For a new independent snapshot**, use **Export independent disclosure**
in the source details for a discovery production. The authenticated route
`GET /matters/{slug}/courtroom-binder?disclose={document_id}` prepares a
fresh blinded snapshot and returns one selection with its dependencies.
The export rechecks originals, role revisions and membership after packaging.
Use the root from **that response** to verify the downloaded ZIP.

```sh
python3 -I -S tools/verify_exculpata_proof.py independent-disclosure.zip \
  --root "$INDEPENDENT_ROOT" --selective
```

Background, investigation and charging sources stay private. Check
classifications on legacy unclassified sources, which can still be selected
explicitly. A source label cannot establish privilege.

The v2 tree uses SHA-256 with distinct leaf, parent, key and padding domains,
128-bit sparse positions and per-export blinded empty subtrees. Each path
has 128 sibling digests. Keep the matching trusted verifier for any earlier
96-bit rehearsal archives. The two formats cannot exchange roots or paths.
Public proofs omit the full tree's
seed, inventory counts, unselected filenames, private binder record and
unselected original bytes. A matching commitment authenticates the records
in the opening. It cannot establish that a chosen subset is complete.

Label-gap openings include the two adjacent production records and the
claimed interval. Replay checks prefix, digit width and both endpoints.
This attests to the recorded comparison, never to nonproduction. Check
unresolved ranges and later deliveries. Stream calibration openings carry
the source table, cited rows and offsets. Replay intersects each clock's
stated uncertainty ranges. Associating those clocks with selected clips
remains a human decision.

The verifier independently recomputes supported receipt arithmetic, including
rounding, upstream results, clock differences and minimal negative cycles of
integer difference constraints. Movement conflicts remain conditional on
the input locations, times, speed bounds and identities. The binder records
a gap for movement proofs beyond portable replay limits. A selective verifier
checks committed locators and original digests. It cannot reconstruct OCR,
transcription, geodesic assumptions or the meaning of an extracted assertion.
Native extraction, production and reference audits still require the live
application verifier. Private notes and other matter files are covered by
the full snapshot commitment and omitted from public openings.

### Comparing a supplement before trial

Keep both complete private exports, their independent Merkle roots and
manifest hashes. Verify each ZIP with a trusted matching copy of the
standalone verifier. Both exports must cover the same matter and scope.
Use two distinct download roots. A selective opening lacks the information
needed to check for removals.

```sh
python3 -I -S tools/verify_exculpata_proof.py later.zip --root "$LATER_ROOT" \
  --previous earlier.zip --previous-root "$EARLIER_ROOT" --diff changes.json
```

The first run writes a new private receipt outside both folders. Run
the same command again to verify the exact bytes of an existing receipt.
The verifier refuses replacement. It also accepts clean extracted folders.
Do not put a saved receipt inside a binder.

In the later verified viewer, choose **Compare a supplement**. Supply
the earlier independent root and extracted folder. Select a saved receipt
to check, or leave that field empty to calculate a new one. Click
**Compare verified folders**. Inspect each added, removed and changed
record. **Save private comparison receipt** downloads the same canonical
JSON the Python command produces. Changing a root invalidates the result.
The browser reads the earlier viewer as data and never runs it.

The receipt compares the following records.

| Section | Identity and scope |
| --- | --- |
| Exhibits | Document ID, committing to the complete original file entry including digest, version, labels, location and source role |
| Calculations | Portable solver record IDs, saved answer receipt IDs within each proof slot, and comparison clocks within each slide |
| Chapters | Chapter ID, including saved edits, questions, order within the chapter, branch targets and anchors |
| Gaps | Label gaps, solver and answer gap occurrences, omitted-proof count when nonzero, unresolved slide clocks and panel fallback notices |

A replacement with the same Bates label and a new document ID appears
as a removal and an addition. A content-addressed record can change IDs
on edit. Renumbering answer files or reordering slides can also cause
changes. Check both versions. An answer receipt and its separately
disclosable calculation can both appear. Retain the complete private
binders to interpret the identifiers. The receipt contains identifiers
and digests and can reveal relationships between exports. Keep it private.

The receipt schema uses `v1-to-v2` for the two snapshots in the order
supplied by the reviewer. It checks current v4 full binders with the
same verifier and blinded v2 commitments. It cannot establish chronology,
explain why something changed, authenticate who supplied a root, apply
a patch or reapprove a changed finding. It does not compare every line
of work product, every preview or the contents of generic notes. The
full roots still authenticate those files. Each expanded binder must
fit the 250 MiB limit, and comparison needs additional memory for file
contents and decoded records. Use the verifier matching an older release
for a historical export.

### Discovery in the private binder

With discovery-production sources, the counsel screen links to
`review/discovery.json`. The linked report includes the selected inspection
coverage, layer and revision locators, recording findings by track, linked
production families, movement analysis, financial results and open gaps.
It excludes duplicate Office layer text and page OCR. The original exhibits
can still contain hidden text, prior revisions or privileged annotations.
Protect the whole ZIP and the extracted folder. A selective opening that
includes an exhibit supplies **the whole original**, including any material
that a viewer hides. Inspect every selected dependency before disclosure.

The standalone verifier replays signed running balances in chains of up
to 4,999 entries per calculation, conditional FIFO, LIFO and lowest
intermediate balance steps, exact ownership bounds and the affine clock
constraints. It checks cited originals by digest. It cannot independently
read a statement, decide which deposit to trace, authenticate column
meanings, infer an owner, or establish whether a silence was deliberate.
An unresolved carry or unreadable input requires review. Check the gaps in
the private report before relying on a calculation or preparing a subset.
Independent clock replay requires integral millisecond operands and bounds
in the portable safe-integer range.

The 250 MiB limit for all expanded binder members still applies. A long
recording may fit the inspection workflow and exceed the offline export
limit. Confirm the receipt and each intended exhibit before leaving the
connected workspace.

For an automated synthetic rehearsal, run the trial loopback test with a
fresh temporary directory. Set `TRUSTED_ROOT` to the **Synthetic trusted
binder root** printed from the HTTP header. Supply its extracted binder
to the Node and Playwright drill.

```sh
drill=$(mktemp -d)
.venv/bin/python -m pytest -s tests/test_trial_prep_loopback.py --basetemp="$drill/run"
BINDER_DIRECTORY=$(find "$drill/run" -type d -name binder -print -quit)
node scripts/courtroom-offline-drill.cjs "$BINDER_DIRECTORY" "$TRUSTED_ROOT"
```

The drill uses a temporary copy, Chromium with networking disabled and
an in-memory response containing the extracted viewer. It exercises the
folder picker, the actual second window, a cropped page beside video,
blanking, private notes, a wrong root, unsigned proof fields, replayed display
commands and independent one-bit changes to every sibling in a frame path,
an original and a receipt. It does not test a particular browser's local-file
policy, a physical projector or an operating system's window placement.
