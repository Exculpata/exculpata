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

## Validation and recovery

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

## Offline Courtroom Binder 3.0

Choose **Export Offline Courtroom Binder** to take a copy of the matter into
a disconnected room. The binder contains original evidence and work product.
Protect the entire ZIP and extracted folder. Later membership changes cannot
recall copies already downloaded. The standard work-product export still
excludes originals.

1. Save the comparisons, dated notes and clips you intend to present. Check
   both original passages and the exact playback boundaries. The deck includes
   undismissed dual-cited notes, cited events and dated entries, and rendered
   clips. Review status stays visible. Review the deck privately before
   projecting it, especially when it includes unconfirmed material.
2. Download and extract the complete ZIP into a clean folder. Keep the SHA-256
   of `manifest.json` separately from the folder on a trusted device. The
   download also reports this value in `X-Courtroom-Manifest-SHA256`.
3. Open `index.html` in a browser that permits local files, WebCrypto and
   folder selection. The initial badge checks the embedded evidence list,
   proof chains, citation digests, coverage and receipt math. Click **Verify
   folder** and select the extracted folder. This authorizes local reads of
   sibling files. Nothing is uploaded. Check that all files pass and that
   the displayed manifest hash matches the separately retained value.
4. Click **Present deck** after verification. Use the arrow keys to step,
   **Show page** to widen a crop and **Exit** to return. A missing or
   altered file disables the deck. Re-extract a trusted archive or regenerate
   it from the authorized workspace. Never repair a mismatch by replacing
   the recorded digest with the digest of the suspect copy.

The canonical manifest lists every member except itself, including the
viewer. The viewer commits to the evidence subset excluding its own bytes.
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
reports the omitted count. Only answers saved with a proof can supply one.
Page previews depend on local rendering support. Unresolved coordinates leave
the full page visible. Trimming requires FFmpeg and a supported recording
interval from one second to ten minutes. Check the actual rendered clip list
before travel. Where trimming is unavailable, a comparison can mark the
source interval on the original. Browser codec support and fullscreen
permissions vary. A raw recording position is relative to that recording,
and only explicitly dated, comparable clocks produce a signed difference.
