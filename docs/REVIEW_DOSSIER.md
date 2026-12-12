# Review dossier

Open **Home → Review dossier** in a matter. Inspect source roles before
relying on the counts. Upcoming work, coverage limits and proposed questions
are private working material. Each observation needs review against its
cited originals.

## Follow one change through the matter

1. Keep deliveries in separate collections. Give produced originals the
   **Discovery production** role. Tag the charging document separately.
   Use the [trial review guide](TRIAL_REVIEW.md) to link attributed accounts
   to the same event, state each account's relationship to the allegation
   and save an assessment or edit a question.
2. Open the dossier. Compare the digests and dates for repeated labels.
   A supported load file takes precedence over a filename candidate.
   A single label such as `CH0001` is comparable across collections.
   Confirm collection order, label prefixes and zero padding. Review
   ambiguous rows, overlapping or multi-page ranges in the production
   summary before treating a gap as a missing record. An unresolved range
   or conflicting mapping withholds the member from single-label comparison.
   A malformed or unverifiable load file can withhold its entire collection.
   Compare the load file and originals before relying on a filename candidate.
3. Upload the supplement to a **new** collection. Refresh the dossier and
   inspect **Production changes**. For example, an initial `CH0001` and
   `CH0006` leave a gap. A new delivery of `CH0002` and `CH0003` closes
   half of it. A different PDF at `CH0001` also flags linked work for
   review. Check the old and new passages before changing any assessment.
   Identical bytes alone cannot corroborate an account. A different hash
   alone cannot explain a change. A delivery can match one earlier digest
   and differ from another at the same label. In that case the comparison
   reports both a confirmation and a change for review.
4. Use **Open trial review** to inspect competing accounts. Prepare a
   chapter or revisit an affected draft. A downloaded binder is a fixed
   snapshot. Rebuild it after reviewing the supplement. The app cannot
   revoke a previously downloaded file.

The dependency list follows recorded citations into answers, receipts,
proofs, saved trial reviews, notebook references and clips. It cannot infer
which uncited interpretations have become less persuasive. Missing references,
unsupported attachments and unresolved clocks remain leads. Confirm what was
actually requested, received and reviewed.

## Inspect, pause and resume

Supported uploads start [local inspection](ORIGINAL_INSPECTION.md) at intake.
The dossier computes the remaining comparisons when opened. A pending result
means the check has not finished. Refresh to see updated results. For table
formats and explicit premises see [movement and financial review](SOLVERS.md).

**Review sweep** lists the steps before you start. Choose a step budget
from 1 to 1,000. A single worker visits the read-only Case Assistant tools
and saves proposals after each completed step. A pending inspection pauses
at the same source. Resume after processing finishes. Review proposals in
the dossier and follow the links to check drafts against their sources.

Cancellation takes effect between tool calls. Starting a fresh sweep
replaces your current checkpoint. After a service restart, resume an
interrupted run explicitly. Changes to the input selection, source versions,
roles or linked accounts can make a checkpoint stale. Start a new review
after checking the changes. A run has an eight-hour cooperative time budget
and a checkpoint limit of 8 MiB. A failed run can retain earlier steps.
Completion can include reported gaps. No sweep applies an assessment or
sends case material to a model.

| Review in the workbench | Read-only Case Assistant tool |
| --- | --- |
| Elements, linked accounts, challenges and proposed chapters | `stress_test_theory` |
| Production labels, replacements, arrivals and gaps | `compare_productions` |
| Original, attachments, signal inspection and calibration | `inspect_artifact` |
| Communications, timing, positions and conditional travel conflicts | `solve_movement` |
| Financial transfers, holdings, uncertainty and receipts | `reconcile_flows` and `reconcile_ledger` |

The authenticated dossier supports a JSON representation with
`Accept: application/json`. Workbench projections can include saved edits
and private dependencies. The assistant's discovery tools exclude private
edits and restrict results to the authorized selection. The app checks
the signed-in identity and case access before sending dossier headers
and each nonempty body chunk. Loss of access can interrupt a download.
Bytes already sent cannot be recalled. State changes require CSRF protection.

## Choose the right export

- **Review appendix** includes only checked rows. Reopening the current
  sources and recomputing each selected identifier protects against stale
  forms. The ZIP contains Word, Markdown and CSV with citations and digests.
  Review the wording and any sensitive references before distribution.
- **Courtroom binder** contains private work product. Use a separate
  [verified selection](EXPORT_READINESS.md) for limited distribution.
  Selecting a source can disclose all its bytes, including metadata,
  underlying PDF text and embedded attachments. A calculation or time
  conflict can require multiple originals. Inspect every disclosed file.
- **Encrypted handoff** transfers private matter data to a trusted
  recipient. Follow the [handoff guide](PORTABLE_HANDOFF.md) for destination
  checks and recovery. Keep passphrases and trusted digests separate from
  the files they protect.
