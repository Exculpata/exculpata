# Case Assistant

Exculpata's **Case Assistant** implements the single-assistant workflow described in
[VISION.md](../VISION.md): attorneys prompt in plain words, and one matter-scoped
assistant decides how to search discovery, read originals, query structured files,
compute exact math, cite every source, and flag where the record has gaps—without
forcing reviewers to choose a processing mode.

Case Assistant is **enabled by default** whenever an OpenAI-compatible or Ollama
answer endpoint is configured (and `CASE_INTELLIGENCE_CASE_ASSISTANT=1` is written
for new node installations). Zero-endpoint installations without a configured
answer model continue using the standard non-generative fallback automatically.
Operators can explicitly opt out to legacy single-turn grounded generation with
`CASE_INTELLIGENCE_CASE_ASSISTANT=0`.

See the [review dossier](REVIEW_DOSSIER.md) for the local investigation tools,
linked examination drafts, supplemental review and checkpointed sweep.

## Architecture and boundaries

The Case Assistant runs inside the application shell (`modules.answers`) and obeys
every [ideal architecture contract](IDEAL.md) invariant:

- **Application authority (A1):** Every tool call checks live
  `authorize(matter_id, actor_id)` before reading data and enforces the active
  matter and selected source-set scope. Model output never grants access, mutates
  records silently, or executes arbitrary code.
- **Per-matter model grants (L1):** External model calls require both an operator-configured
  HTTPS endpoint behind the CONNECT relay and an explicit owner/admin matter grant
  (see [model configuration](MODEL_CONFIGURATION.md)).
- **Traceable, verified output (E2/E3):** Premise and derivation checks verify
  raw factual premises against cited originals and computed values against
  exact `CalculationReceipt`s instead of dropping computed numbers. Automated
  verification does not prove legal or semantic correctness;
  [review each claim against the originals](GENERATED_ANSWER_REVIEW.md).

Implementation modules:

- [`src/case_intelligence/case_assistant_tools.py`](../src/case_intelligence/case_assistant_tools.py) —
  matter-scoped read-only tool runtime, exact `Decimal`/date calculator, and
  `CalculationReceipt` audit trail.
- [`src/case_intelligence/case_assistant.py`](../src/case_intelligence/case_assistant.py) —
  multi-turn OpenAI/Ollama tool-calling loop and premise/derivation verifier.
- [`src/case_intelligence/workbench_assistant.py`](../src/case_intelligence/workbench_assistant.py) —
  workbench integration, live plain-language stage labels, and expandable work trace.
- [`src/case_intelligence/case_assistant_proposals.py`](../src/case_intelligence/case_assistant_proposals.py) —
  reviewer-gated case-memory proposals and read-back.
- [`src/case_intelligence/case_assistant_eval.py`](../src/case_intelligence/case_assistant_eval.py) —
  live synthesis evaluation runner against the 405-document synthetic stock-case suite.

## Long investigations

The [v3 investigation evaluation](EVAL.md#multi-turn-defense-workflow-v3)
includes 25-, 31- and 40-turn chains and scores real tool observations,
preserved calculation receipts, citations, missing records and abstention.
Its reference policy is a repeatable check on the software. Use the
separate live command to measure a configured model.

An operator can set `CASE_INTELLIGENCE_ASSISTANT_MAX_TURNS` from 4 to
40 and `CASE_INTELLIGENCE_ASSISTANT_MAX_CALLS` from 10 to 120. The
Workbench still defaults to 12 turns and 40 tool calls locally and 18
turns and 80 calls for configured hosted providers. A turn can contain
several tool calls. To allow 40 turns with batches, budget enough calls
too. These are upper bounds. A response can finish earlier. Cancellation,
grant loss, request and job deadlines and provider limits still apply.
The direct `CaseAssistant.investigate` interface defaults to 40 turns.

When tool history grows, the server preserves complete recent tool batches
and summarizes older results. A transient working state travels with the
last tool result as data. It records each checked window, observed gaps,
unavailable source IDs, inspected locators and digests, and the arithmetic
that passed premise checks. Each receipt links to its inputs and prior
receipts. A digest labelled *observed text* covers exactly the observed
view. Unit and image digests identify their respective evidence. A view
digest alone cannot prove an original file or authorize a new read.
Repeated windows do not establish complete coverage.

Every model call, including formatting repair, rechecks matter access.
The server recomputes the state independently of a model's final JSON.
The final proof and its original-byte checks govern the saved answer.
The working state lives for one investigation and introduces no persistent
fact table. Compaction has a **soft** character threshold. A large batch
or many distinct references can exceed the model context. A provider
failure or an exhausted budget requires review of remaining work.

## Reviewing saved context

Open **Review dossier → Matter memory** and select the sections to
inspect. The page shows at most ten rows per selected section with
previous and next controls. Matter purpose stays visible while selected.
Use **Clear selection and refresh** to read a new revision after edits.
A changed hidden section also expires the old receipt. Selection here
controls this view only. It does not change Assistant notebook consent,
source selection, exports or grants. The view reads active saved work
directly. Research, source-check and sweep entries use the viewer’s own
jobs. The active conversation and review notebook belong to the matter.

Treat recorded proposals, calculations, prior gaps and historical links
as context. Check their original references again for the current task.
Selecting **Confirmed people, places and other entities** or **Confirmed
events and attributed accounts** when compiling a Report includes
reviewer annotations with separately resolved original passages.
An edited or missing linked identity requires review. An extracted
mention needs confirmation of that occurrence. Trial review shows
explicit roles separately from source attributions. A shared alias
never establishes that two accounts describe the same person.

## Matter-scoped read-only tools

The assistant selects from fixed, read-only, allowlisted tools (unknown
tools, cross-matter reads, unauthorized actors, and dynamic code execution fail closed):

| Tool | Purpose |
| --- | --- |
| `list_sources` | Enumerate matter sources, produced Bates or Team IDs (including interior Bates numbers and overlapping ranges via `bates` or `query`), status, and unreadable/failed files so record gaps are surfaced honestly. |
| `search_discovery` | Search authorized passages. Exact queries use the same [verified grammar](EXACT_SEARCH_RESULTS.md) as Find sources, including wildcard, proximity, field, case and produced Bates controls. |
| `read_source` | Read exact original source spans by `document_id` or directly by produced Bates label/range or Team ID (`bates`), mapping exact page offsets when a produced Bates span matches the document's page count and disclosing document-level fallback otherwise. |
| `get_case_knowledge` | Read permitted notes, saved identities, assertions and timelines with review status. Use them as context only. |
| `calculate` | Execute exact `Decimal` and calendar-date operations (`sum`, `subtract`, `multiply`, `divide`, `percent`, `days_between`, `running_balance`) with zero `eval`/`exec`, returning a source-cited `CalculationReceipt`. Division by zero and `NaN` fail closed. |
| `reconcile_ledger` | Join dated ledger entries from selected sources by account, asset and date. Inspect each balance, percentage, receipt and missing period together. |
| `query_table` | Filter, sort (`sort_by`/`sort_order`), group (`group_by`), and compute exact `Decimal` column aggregates (`count`, `sum`, `min`, `max`, `avg`) with per-group `CalculationReceipt`s over structured CSV/TSV/spreadsheet tables. |
| `read_email_thread` | Read chronologically ordered messages across a matter email thread with attachment-coverage notices preserved. |
| `read_transcript_window` | Read timestamped windows around media transcript segments with speaker labels and provenance preserved. |
| `inspect_production` | Inspect production counts by media type, failed/unreadable sources, DAT/OPT/LFP/DII load-file coverage, and lossless Bates-gap findings within authorized scope. |

### Following an exact hit

Ask can require the same letter case as the question. It counts each
passage once across satisfied Boolean branches and returns the requested
slice. Continuing after a source change requires a fresh search. When
only metadata or an exclusion matches, the result identifies a document
to open. A `document_anchor_only` link supplies no positive text witness
for a finding or calculation. Read the source to inspect its contents.
Coverage gaps identify unavailable sources within the authorized search
scope. Restricted searches withhold names and counts from outside it.

## Checking a financial answer

Ask in plain language whether a holding crossed a threshold or which recorded
transfers changed a balance. The assistant can pass the selected document IDs
and an optional exact account label to `reconcile_ledger`. It reads the sources
under current matter access and checks the original bytes before returning any
calculation. The tool accepts no caller-supplied amounts, formulas or citations.

- Dated rows may come from CSV, TSV, a single-sheet workbook, a PDF table,
  extracted email text or a recognized scan. For spreadsheets the extracted
  columns must match independently parsed native cells. A dated adjustment can
  read `2025-04-03 Amber shares (12)`. Parentheses denote a negative quantity.
  Only observations backed by extracted text can enter arithmetic. Compare
  recognized figures against the inspected original, especially minus signs.
- Dates must be calendar-valid `YYYY-MM-DD`. Account labels match exactly.
  `position` and `balance` are snapshots. `shares` and `amount` are signed
  changes. Transfers debit `from_account` and credit `to_account`. Cash flows
  without an opening statement measure net movement. A positive `split` factor
  scales both previous balances and outstanding shares before the day's
  entries. An explicit `outstanding` count on that date replaces the estimate.
  A snapshot and a movement on the same day have ambiguous ordering.
  That ambiguity or a redacted movement withholds subsequent balances until
  another usable snapshot.
- A matching transaction identifier can connect duplicate confirmations.
  Conflicting numbers, unrecognized rows, missing intervening months and
  assumptions about unlabeled units require review. An unresolved share count
  withholds a percentage. No movement is inferred for absent periods. A peak
  in the selected records cannot establish a peak across missing periods.
- Each derived operand cites a prior receipt ID and its exact result. Receipts
  use decimal strings. Precision `-1` preserves exact intermediate balances.
  Ownership ratios display up to twelve decimal places. The proof verifier
  reruns the join and checks the input chain and its gaps.
- For a single table, `query_table` records the worksheet, filters, sort
  order, aggregation and group for each receipt in the proof. Replay reads
  the original CSV, TSV or workbook cells and checks every group and operand.
  Even a zero count requires the complete table. A display limit shortens
  the row preview only. Text filters match substrings, so check for similar
  account labels or use `reconcile_ledger` for exact account matching.

## Work trace and live stages

While the assistant works, the UI renders plain-language live stage labels
(searching discovery, reading sources, running calculations, checking support)
and stores an expandable **work trace** beside the answer so reviewers can inspect
every tool call, source read, `CalculationReceipt`, and record gap that informed
the response.

## Replaying a saved answer

Expand **Work trace** and use **Download proof with cited passages**. Save
the displayed SHA-256 digest in an independent, protected record when
accepting the answer. The proof contains sensitive text and the inventory
visible to that investigation. Handle it like the underlying discovery.

The workbench binds original file hashes, version IDs and exact excerpts to
each retained finding and receipt. It rechecks the sources before saving,
showing or exporting that proof. If checks fail, the historical message
remains available to the record system and the live answer is withheld.
The proof records the selected inventory at answer time. It cannot describe
later productions. Unsearched means no passage for that source was retained
in the proof. A search hit alone gives no assurance of coverage. Unavailable
records, partial coverage and gaps detected by reconciliation stay visible
even if the assistant omits them. Review suggestions and competing accounts
require separate assessment.

For an independent local check, supply an original file path or original
bytes for every cited document ID. A reference audit also requires every
ready source in the selected inventory. Pass the previously retained digest
as `saved_root`. Supply a separately captured inventory as `inventory` to
compare scope as well.

```python
import json
from case_intelligence.proof_bundle import verify_proof_bundle

proof = json.loads(proof_path.read_bytes())
if not verify_proof_bundle(proof, originals_by_document_id, expected_root=saved_root):
    raise ValueError("Withhold this answer and check the originals.")
```

Without an independent root the verifier can reconstruct supported native
text and PDF locations from the originals. It rejects recognition-derived
material that requires a trusted record. A retained root authenticates the
prior extraction, including OCR and transcript text, visual observations
and assigned Bates ranges. The verifier does not rerun recognition. Check
these observations against the page or recording. Cryptographic consistency
cannot establish that a source is accurate, the evidence is complete or
a statement follows logically from the cited passage. A reviewer still
decides whether a finding is supported.

## Reviewer-gated case-memory proposals

The assistant can read saved matter context via `get_case_knowledge`.
An unrestricted read can include identities awaiting review. Check
origin and status. With selected sources, identity and assertion context
requires a confirmed record with current support entirely inside the
selection. Extracted mentions must have been reviewed. Neither an alias
nor an assertion is an original citation.

Use an explicit identity ID or a single matching full name or alias
for graph and cross-reference requests. Names match without regard to
case. If several identities share a name, the Assistant reports ambiguity.
A literal search can still find that name without expanding any aliases.
A scoped graph omits mixed narratives and role names, filters accounts
and keeps counts of omissions.

The assistant can emit cited inline proposals in four categories.

- `case_theory`
- `contradiction`
- `timeline_event`
- `disclosure_review` — potential exculpatory or impeachment **candidates for review** across neutral categories (`inconsistent_statement`, `witness_benefit`, `alternate_suspect`, `credibility_issue`). Automated flags always require an inspected original citation and never assert legal conclusions or disclosure duties.

Proposals are never committed automatically. An authorized reviewer inspects the
cited originals and explicitly saves (`needs_review`), marks reviewed (`confirmed`),
or dismisses (`dismissed`) each candidate inline (preserving
[E4 — never silently overwrite reviewed work](IDEAL.md#evidence-integrity-and-human-work)).
Saved candidates can be exported with their original citations through the matter
notebook export (`Markdown`, `DOCX`, or `CSV`).

## Synthetic synthesis evaluation

`case_assistant_eval.py` exercises the real multi-turn Case Assistant against the
synthetic 405-document stock-case benchmark (`--suite stock-ownership`, default) and
an expanded 8-case suite (`--suite extended`) adding Bates-gap production inspection,
email-thread attachment-gap disclosure, timestamped transcript-window contradictions,
and structured CSV ledger aggregation to score cross-document synthesis, exact math
receipts, source citations, and honest gap reporting against an operator-configured
model endpoint. See [eval](EVAL.md) and the archived design notes under `specs/archive/case-assistant*.md`.
