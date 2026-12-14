# Exact document search

**Find sources** and the Case Assistant's exact search use `exact-v3`.
A ranked answer can still use semantic retrieval. Its result limit has no
effect on exact membership. The browser and assistant can both run on the
local SQLite projection with no model service. A configured and ready
PostgreSQL deployment runs the same query plan against a derived GIN index.

The default form asks for names, places, or details. Optional refinements let
reviewers include an exact phrase, leave out words, and choose a collection or
saved source set. [Nearby-detail controls](EXACT_SEARCH_PROXIMITY.md) add two
words or phrases, a maximum count of intervening words, and either/first-before
order. These fields treat words literally, including words such as
"and". Reviewers do not need Boolean syntax. A separate collapsed **Advanced
search** form accepts the grammar directly. Results lead with source names,
original-text excerpts with safely escaped highlights, page/section links,
and an **Open source** action. Counts and preparation gaps use plain language.
Each search form preserves its own mode when submitted with Enter. Advanced
search has its own collection and source-set controls.

## Current behavior

The route authorizes the matter before reading its population. Collection and
source-set filters intersect, including an empty intersection. Unknown and
foreign scopes fail closed. Matching and counting use only this scoped
population. Ready sources with searchable text are eligible. Not-ready and
empty-text sources appear as separate exclusion counts. PDFs with missing or
unverified page coverage are excluded entirely, including for negation queries,
and a visible warning says their incomplete pages were left out. Exact counts
apply only to the eligible fully covered extracted population. A blank extracted
page cannot be distinguished from a page needing OCR by this stored metadata;
the exclusion is deliberately conservative. A failed candidate read invalidates the result. A damaged source cannot
supply a verified match.
DOCX, email, CSV, TSV and XLSX counts represent the exact number of extracted
sections. Their records must retain that count and consecutive section numbers
in extraction order. Missing, duplicate or misnumbered sections invalidate the
entire scan, including positive and negation queries, instead of producing an
apparently exact zero or an exclusion-only match. Text-file line counts and
image-frame counts are not interpreted as section counts.

AND, OR, and NOT apply across all extracted units of one document. For example,
`red AND bicycle NOT blue` rejects a document with `blue` on its final page,
even if the other words occur earlier. Phrases require consecutive normalized
tokens within one unit. See the [versioned grammar](EXACT_SEARCH.md).

## Advanced expressions

| Input | Meaning |
| --- | --- |
| `"blue c?rt" AND NOT draft` | Two consecutive words with one variable character in the second, excluding documents containing draft |
| `gate ONEAR/3 r*d` | Gate precedes a matching word with at most three intervening words in the same unit |
| `(iron NEAR/0 cart) OR "red wheel"` | Neighbors in either order, or a consecutive phrase |
| `role:discovery_production AND collection:"Set One"` | Current role and collection of an eligible source |
| `bates:JG0009..JG0017` | Inclusive numeric intersection with a uniquely associated, current production reference |
| `kind:email AND from:finch@example.test AND date:2031-04-01` | Extracted email header and its own stated calendar date |
| `to:*@example.test OR speaker:Elm` | Header recipient or stored transcript cluster label |

`*` matches zero or more characters and `?` one character in a canonical
word or field. Wildcards do not cross word boundaries in a phrase. The
**Match uppercase and lowercase exactly** control preserves letter case. Otherwise matching uses
Unicode case folding. Canonical composition and apostrophe normalization
retain the original source offsets. A folded character can expand.
Dates require valid YYYY-MM-DD values. Bates ranges require one prefix,
increasing suffixes and at most 64 digits per endpoint. The two endpoints
of an actual production must support the printed interval. A wildcard
can match an interior printed label of a consistent numeric range. An
internal team identifier cannot stand in for a production reference.

An absent label fails a positive field test. A negative predicate proves
only absence in the available searchable representation. Speaker labels
do not establish real identities. A date in a filename or a mention of
a sender in the message body cannot supply a header field. Blank,
incomplete or pending documents remain outside all predicates.
The parser permits 512 characters, 128 tokens and nesting to depth 16.
Distances range from 0 to 100 intervening words. BEFORE and ONEAR mean
the same ordered test. Operands must be disjoint text terms or phrases.

The browser totals count verified documents. Indexed pages contain 25,
50 or 100 documents, ordered by stable document ID. The legacy reference
scanner orders by folded display name and ID.
More than 100 matches remain browsable. Up to three units containing positive
query terms from a satisfied Boolean proof explain each result, with visibly
shortened text previews. One supporting unit per positive part of that proof
is preferred before filling the display cap. A failed OR branch does not
supply misleading highlights. These
preview limits never limit matching or document membership. Phrase previews
anchor on complete consecutive-token phrase occurrences, preserving original
Unicode text. Page links use the position in the extracted-unit sequence, so
unreadable PDF pages do not shift the linked match. Negation-only
matches explicitly state that an excluded word, phrase or combination was
absent. This also covers grouped negation such as `NOT (red AND bicycle)` when
one of those words is present, and alternatives between negated conditions.
DOCX previews
label extracted locations as sections, matching source review. Source links use the
current version's existing source-review token. Transcript links carry the
matching timestamp, server-visible extracted-unit ordinal for transcript pagination, and segment anchor.

## Projection and read fences

The SQLite authority owns the membership, versions and original files.
Search projections can be discarded and reconstructed. Local matter storage
uses a private `verified-exact.sqlite3` database, WAL and synchronous FULL.
Migration 0008 creates PostgreSQL projection tables with a matter deletion
cascade and pg_trgm GIN. Each record binds the matter and document ID,
version, original SHA-256, extraction layout, eligible metadata and unit
bytes. An update replaces all postings for just that source in one
transaction. A cold start reconciles the authority and projected bindings.
After the first persistent search, a live subscription applies each
committed source delta immediately. A missed revision, failed update or
replaced index triggers reconciliation. The original remains admitted
when an index write fails. Pending rows can be resumed in bounded
transactions. A private read-only search starts no subscription.

Padded word trigrams and field keys select possible matches. A candidate
must pass a current original check, extraction binding, compressed posting
checksum, ordered token and byte-boundary comparison and Boolean evaluation.
Returned spans count UTF-8 bytes within the extracted unit, with the end
excluded. A PDF span refers to its extracted page text, never an offset in
the PDF container. Unsupported pruning, particularly for broad wildcards
and negations, can require reading every eligible document. Short words
can use their word boundaries. No similarity score participates.

Numbered page links carry a fingerprint of the query, scope and projection
state. The underlying storage API also offers an authenticated keyset cursor.
The read-only administrative path rebuilds in memory and fingerprints the
authorized content. A changed page returns HTTP 409. A failed original
or unreadable projection returns HTTP 503 without a partial total. A
request checks membership again before release. Scope changes also
invalidate pages. This remains a live view. Preserve sources and versions
separately for later proof.

The workbench holds the matter source mutation lock through verification.
Search can defer changes in the same matter. The scale program also
exercises independent committed readers and a collision retry behind a
publication fence. A production request that rereads many large originals
can take substantially longer than a selective lookup in that drill.
On a collision, the retry can reuse a small set of candidate IDs when
the generation, population, new keys, high-water mark and index identity
prove that only appends occurred. Independent committed reads can
recheck earlier candidates and new sources before taking the publication
lock. They revalidate the index lifetime and authorization under the lock
before release. A second collision requires a fully locked retry. A scope,
cursor, workspace attribute override or accumulator requires the locked
path on the first retry. Other changes require a fresh lookup. An index never makes an unavailable original available.

In the [100,000-document synthetic drill](../specs/exculpata-omega.md)
using memory-backed storage, 50 selective exact probes measured 12.391 ms
p95. Two concurrent readers measured 32.821 ms p95. Index updates for a
1,000-document supplement measured 20.434 ms p95, separately from intake.
The process-kill drill retains synchronization and tests recovery.
Actual disk sync times and contention can exceed these figures. Broad
wildcards, pure negation and larger proof or delivery workloads can
require substantially more time.
An ordinary selective query does not inspect every noncandidate.
Check storage integrity and run an authority-backed audit after any
unexplained file change. Discard the derived projection and rebuild it
from a verified registry if that audit reports an error.

## Read limits

The indexed path bounds each admitted source to 10 million extracted
characters and 128 million serialized characters, with a maximum of
8 million serialized characters per derived record. Positional frames
have a 64 MiB decoded limit. The [bounded reader](DERIVED_TEXT_READING.md)
checks each input record before decoding it. A source exceeding a bound
makes the result unavailable. A short cooperative reference scanner is
still available for a fully volatile import with no durable bindings,
and as an explicit testing backend. Its defaults additionally cap the
request at 10,000 documents and five seconds. Mixed committed and
uncommitted inventories fail closed.

Synthetic file-backed regressions cover a result at its configured character
limit, overflow before an unread large tail, a slow read that expires before
decoding, serialized whitespace exhaustion, and oversized complete or unfinished
first records. Existing cross-unit Boolean proofs and proximity results retain
their semantics; invalid source tails still invalidate the entire scan.
Decoded unit numbers, text and displayed locator types are validated inside the
source-reading boundary. Corrupt locators produce the documented unavailable
response rather than a server error or an apparently exact partial total.
Line ranges reject an endpoint before their start while retaining valid
single-line ranges and zero-based legacy transcript offsets.
Pagination fingerprints include both media timestamp endpoints, even when line
locators and text remain unchanged; retiming a media projection invalidates the
previous result fingerprint and requires a fresh search.
Timed media projections must also have consecutive segment numbers, paired
timestamps, nondecreasing start times, strictly later endpoints and endpoints
within the producer's two-second duration allowance. These checks apply to
inline and file-backed projections; corrupt or mixed timed/untimed locators
make the scan unavailable before it can return misleading seek links. Equal
starts and overlapping segments remain valid. Wholly untimed legacy media
keeps its ordinary unit links, and PDF page numbering retains its separate
coverage rules.
Timed transcripts must also retain the exact integer segment count recorded by
the transcript installer. A syntactically valid projection missing its final
segment makes the scan unavailable, even when the remaining timestamps and
numbers are valid. This prevents both false exact zeroes and exclusion-only
matches caused by a lost segment. The count check applies to timed projections;
untimed legacy media retains its existing count interpretation. Synthetic
regressions use the production transcript projector and installer, remove the
last file-backed record, and check both positive and negation queries.

## Validation and limits

Synthetic tests run the frozen known-answer corpus through the result service,
enumerate 137 matches with stable pagination, cover different-page NOT and phrase
boundaries, exclusions, invalid syntax, scope intersections, foreign-matter
canaries, source mutations, and budget/read failures. The route test forbids
calling the ranked retriever. Plain-form tests cover literal operator words,
include/phrase/exclude combinations, filter intersections, retained pagination
inputs, empty-input guidance, original-text previews, skipped-page links,
late phrase matches after isolated words, button-free advanced submissions,
transcript timestamps, conservative partial-PDF coverage, satisfied-branch
explanations, and a preview-stage deadline regression. Browser checks cover
the first-use form, a successful search, no-result guidance, keyboard submission
with visible focus, and a 390-pixel viewport without horizontal overflow.
The shared grammar's truth tables remain required.
Production ingestion adapters supply synthetic DOCX, email, CSV, TSV and XLSX
projections for section-count/numbering corruption tests. The DOCX route checks
the section label and follows its extracted-unit link into source review;
plain and advanced exclusion-only routes check the explicit absence explanation.
On macOS these DOCX fixtures run the production section parser in process to
avoid the existing child address-space limit incompatibility, then use the
normal ingestion/projection adapter. On Linux they use the extraction subprocess.

The synthetic paired oracle runs against SQLite and a fresh PostgreSQL
schema. Run `python scripts/omega-search-oracle.py --postgres --queries 10000`
with `CASE_REVIEW_POSTGRES_TEST_DSN` pointing at the test database.
The [measurement log](../specs/exculpata-omega.md) distinguishes synthetic
recall, crash and timing measurements from deployment acceptance.

Concurrent browser searches first check membership in a short synchronous
dependency, keeping storage work off the async event loop. Authorized requests
with validated search inputs then use non-queuing asynchronous admission before expensive dispatch. The app permits
one active request per authorized matter ID and at most four per app instance.
Extra authorized requests receive HTTP 429 with a short retry hint. Inaccessible
matters return the same 404 whether idle or busy. This keeps waiting scans from
occupying every shared request worker. The matter source-version lock remains independent.

## Form and source-review behavior

Typed controls, matter
membership, saved scope and query syntax are checked before scan admission.
Empty forms and invalid submissions keep their normal form/error responses
while another scan is busy. Valid concurrent scans still receive a retryable
429 before scan worker dispatch. The authorization lookup remains a short
synchronous dependency, and slots use the authorized matter ID.

Transcript previews format the production transcript projection's millisecond
positions as recording timestamps and retain seek links and segment anchors.
A unit explaining several positive conditions shares its bounded excerpt
allowance across those conditions, including both ends of long proximity spans.
Ellipses mark omitted text. The coverage exclusions and page fingerprint still apply.

Empty media projections with a retained nonzero segment count invalidate the scan,
even when no timestamped record remains. Nonempty stored excerpt digests must
match the decoded text before matching; altered projections cannot supply new
evidence or hide the original text behind an exact total. Legacy units without
an excerpt digest remain readable. Synthetic regressions truncate a production
transcript to an empty array and alter text while retaining its stored digest.

Legacy media projections retain millisecond offsets in the line fields. Search
previews use those offsets for the timestamp label and recording seek URL, and
use the extracted passage position for the transcript segment anchor. Synthetic
route checks open primary and additional later-passage links, including a zero
offset, without treating a legacy unit number as a segment ordinal.

Transcript passage links carry a server-visible passage ordinal as well as the playback offset, so matching passages beyond the first 200 segments open on the correct page even at zero or overlapping timestamps. TXT projections must retain consecutive extracted chunk numbers; a missing middle chunk makes the exact scan unavailable instead of returning an exact zero or accepting a negated term.

Ready TXT ingestion persists the retained chunk count in the existing completed/total extraction-unit fields, while `page_count` remains the original line count. Exact scans verify that count, including the final record; whitespace-only omitted chunks do not become invented searchable units. Legacy TXT metadata used line progress counts: a complete final line range remains sufficient, while an unverifiable tail requires reprocessing to establish a chunk count. Timed transcript text must be nonblank, matching the ingestion invariant. Recording links accept the same two-second endpoint allowance as transcript ingestion, then bound player seek to the actual recording duration.

TXT line ranges must also match the extractor's 20-line block boundaries, stay
within the original line count, and advance without overlap. Aligned gaps from
omitted whitespace-only blocks remain valid. Missing, impossible or shortened
ranges invalidate the scan before any positive or negated exact total is shown.

PDF projections must not repeat a page record. Duplicate pages invalidate the
scan even when the distinct page numbers cover the entire source; they cannot
inflate matching-passage counts or contribute extra evidence. Recording overflow
guidance consistently describes matching transcript passages.
