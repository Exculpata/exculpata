"""Evidence-first local discovery search: structure-preserving indexing, exact/FTS5/hybrid retrieval, and explicit coverage."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import hashlib
import logging
import math
from pathlib import PurePosixPath
import re
import sqlite3
import threading
import time
from typing import Callable, Mapping, Sequence

from .extended_extract import extract_email_attachments
from .pilot_uploads import EMAIL_MEDIA_TYPES, SPREADSHEET_MEDIA_TYPES, PilotDocument, PilotStore, is_media_type

LOGGER = logging.getLogger(__name__)

MAX_INDEXED_ROWS_PER_SOURCE = 20_000
MAX_PARAGRAPH_CHARS = 780
PARAGRAPH_OVERLAP_CHARS = 120
MAX_EXCERPT_SNIPPET_CHARS = 240
DEFAULT_MAX_SUBQUERIES = 4
DEFAULT_MAX_RESULTS = 25
DEFAULT_MAX_SECONDS = 5.0
NO_HITS_NOTICE = "No hits in the searched material. This does not establish that the record contains no evidence."

_STOP_WORDS = frozenset({
    "a", "about", "after", "all", "also", "an", "and", "any", "are", "as", "at",
    "be", "because", "been", "before", "between", "both", "but", "by", "can",
    "compare", "could", "did", "do", "document", "documents", "does", "during",
    "each", "either", "email", "emails", "ever", "every", "evidence", "file",
    "files", "find", "for", "from", "had", "has", "have", "her", "here", "him",
    "his", "how", "if", "in", "into", "is", "it", "its", "list", "made", "make",
    "may", "me", "more", "most", "no", "not", "of", "on", "one", "only", "or",
    "other", "our", "out", "over", "record", "records", "review", "said", "say",
    "says", "search", "see", "she", "should", "show", "some", "source", "sources",
    "statement", "statements", "such", "tell", "than", "that", "the", "their",
    "them", "then", "there", "these", "they", "this", "those", "through", "to",
    "under", "up", "us", "was", "we", "were", "what", "when", "where", "whether",
    "which", "while", "who", "whom", "whose", "why", "will", "with", "within",
    "without", "would", "you", "your",
})
_TOKEN_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)
_MONEY_RE = re.compile(
    r"(?:\$\s*|\bUSD\s*)(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?\b"
    r"|\b(\d{1,3}(?:,\d{3})+)(?:\.(\d{1,2}))?\b"
    r"|\b(\d{4,})\.(\d{2})\b",
    re.IGNORECASE,
)
_ID_RE = re.compile(
    r"\b(?=[A-Za-z0-9-]{4,}\b)(?=[A-Za-z0-9-]*[A-Za-z])(?=[A-Za-z0-9-]*\d)[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+\b"
    r"|\b(?=[A-Z0-9]{5,}\b)(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*\d)[A-Z0-9]+\b"
    r"|\b[A-Z]{1,3}-\d{2,}\b"
)
_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_SLASH_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_MONTH_MAP: Mapping[str, int] = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_MDY_RE = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b",
    re.IGNORECASE,
)
_CLOCK_RE = re.compile(
    r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?(?:\s*(a\.?m\.?|p\.?m\.?))?(?!\d)",
    re.IGNORECASE,
)
_PROPER_TOKEN_RE = re.compile(r"\b([A-Z][a-z]{2,}(?:[-'][A-Z][a-z]+)?)\b")
_ROW_PREFIX_RE = re.compile(r"^Row\s+(\d+):\s*(.*)$")
_CSV_CELL_RE = re.compile(r"^(\d+):\s*(.*)$")
_XLSX_CELL_RE = re.compile(r"^([A-Za-z]+)\d+:\s*(.*)$")
_SHEET_LABEL_RE = re.compile(r"^(.+?),\s*rows\s+\d+[–-]\d+$", re.IGNORECASE)
_CLAUSE_SPLIT_RE = re.compile(
    r"[?;]|\s+\b(?:versus|vs\.?)\b\s+|,\s*\band\b\s+(?=(?:what|where|when|who|which|how|whether|why|did|does|do|was|were|is|are)\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SearchBudget:
    max_subqueries: int = DEFAULT_MAX_SUBQUERIES
    max_results: int = DEFAULT_MAX_RESULTS
    max_seconds: float = DEFAULT_MAX_SECONDS


@dataclass(frozen=True)
class IndexedPassage:
    passage_key: str
    dedupe_key: str
    matter_id: str
    document_id: str
    source_version_id: str
    source_name: str
    action_token: str
    unit_ordinal: int
    page_number: int
    line_start: int | None
    line_end: int | None
    excerpt_digest: str
    evidence_kind: str
    location: str
    text: str
    raw_text: str
    exact_amounts: frozenset[str]
    exact_ids: frozenset[str]
    exact_dates: frozenset[str]
    exact_times: frozenset[str]
    attachment_name: str = ""
    attachment_part_index: int = 0
    row_number: int | None = None
    sheet_name: str = ""
    find_hint: str = ""


@dataclass(frozen=True)
class UnsearchedItem:
    source_name: str
    kind: str
    reason: str
    document_id: str = ""


@dataclass(frozen=True)
class SubqueryRecord:
    query: str
    kind: str
    hit_count: int
    elapsed_ms: float


@dataclass(frozen=True)
class SearchLead:
    rank: int
    document_id: str
    source_version_id: str
    source_name: str
    location: str
    excerpt: str
    score: float
    matched_signals: tuple[str, ...]
    matched_subqueries: tuple[str, ...]
    unit_ordinal: int
    page_number: int
    line_start: int | None
    line_end: int | None
    excerpt_digest: str
    evidence_kind: str
    action_token: str
    attachment_name: str = ""
    attachment_part_index: int = 0
    row_number: int | None = None
    sheet_name: str = ""
    find_hint: str = ""
    support_token: str = ""
    open_href: str = ""
    support_href: str = ""
    bates_label: str = ""
    full_text: str = ""


@dataclass(frozen=True)
class SearchCoverage:
    searched_source_count: int
    total_source_count: int
    searched_passage_count: int
    extracted_attachment_count: int
    indexed_row_count: int
    unsearched_items: tuple[UnsearchedItem, ...]
    truncated_items: tuple[str, ...]
    subqueries_executed: int
    subquery_budget: int
    results_returned: int
    total_candidate_matches: int
    results_capped: bool
    time_budget_hit: bool
    retrieval_mode: str
    semantic_active: bool


@dataclass(frozen=True)
class MatterSearchResult:
    matter_id: str
    query: str
    outcome: str  # "leads_found" | "no_hits_in_searched_material"
    notice: str
    leads: tuple[SearchLead, ...]
    subqueries: tuple[SubqueryRecord, ...]
    coverage: SearchCoverage
    elapsed_ms: float
    pool_keys: tuple[tuple[str, str, str], ...] = ()  # diagnostic (source_name, location, text_prefix)


def extract_canonical_amounts(text: str) -> frozenset[str]:
    found: set[str] = set()
    for match in _MONEY_RE.finditer(text or ""):
        whole = match.group(1) or match.group(3) or match.group(5)
        if not whole:
            continue
        if match.group(1) is not None:
            frac = match.group(2)
        elif match.group(3) is not None:
            frac = match.group(4)
        else:
            frac = match.group(6)
        raw = whole.replace(",", "") + ("." + frac if frac else "")
        try:
            dec = Decimal(raw).quantize(Decimal("0.01"))
        except InvalidOperation:
            continue
        if dec >= Decimal("1.00"):
            found.add(f"{dec:.2f}")
    return frozenset(found)


def extract_canonical_ids(text: str) -> frozenset[str]:
    found: set[str] = set()
    for match in _ID_RE.finditer(text or ""):
        token = match.group(0).casefold()
        # Exclude plain ISO dates (YYYY-MM-DD) from generic identifiers.
        if _ISO_DATE_RE.fullmatch(token):
            continue
        found.add(token)
    return frozenset(found)


def extract_canonical_dates(text: str) -> frozenset[str]:
    found: set[str] = set()
    for match in _ISO_DATE_RE.finditer(text or ""):
        y, mo, d = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            found.add(f"{y:04d}-{mo:02d}-{d:02d}")
    for match in _SLASH_DATE_RE.finditer(text or ""):
        mo, d, y = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            found.add(f"{y:04d}-{mo:02d}-{d:02d}")
    for match in _MDY_RE.finditer(text or ""):
        mo = _MONTH_MAP.get(match.group(1).casefold())
        d, y = int(match.group(2)), int(match.group(3))
        if mo and 1 <= d <= 31:
            found.add(f"{y:04d}-{mo:02d}-{d:02d}")
    return frozenset(found)


def extract_canonical_times(text: str) -> frozenset[str]:
    found: set[str] = set()
    for match in _CLOCK_RE.finditer(text or ""):
        hh, mm = int(match.group(1)), int(match.group(2))
        ampm = (match.group(3) or "").replace(".", "").casefold()
        if ampm == "pm" and hh < 12:
            hh += 12
        elif ampm == "am" and hh == 12:
            hh = 0
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            found.add(f"{hh:02d}:{mm:02d}")
    return frozenset(found)


def _substantive_tokens(text: str) -> tuple[str, ...]:
    return tuple(
        tok
        for tok in _TOKEN_RE.findall((text or "").casefold())
        if len(tok) > 1 and tok not in _STOP_WORDS and not tok.isdigit()
    )


def _all_query_tokens(text: str) -> tuple[str, ...]:
    return tuple(
        tok
        for tok in _TOKEN_RE.findall((text or "").casefold())
        if len(tok) > 1 and tok not in _STOP_WORDS
    )


def _query_proper_nouns(query: str) -> frozenset[str]:
    """Identify capitalized non-initial tokens likely naming specific people, entities, or places."""
    if not query:
        return frozenset()
    found: set[str] = set()
    # Skip position 0 (sentence start), keep subsequent capitalized tokens not in stop/months.
    for match in _PROPER_TOKEN_RE.finditer(query):
        word = match.group(1)
        lowered = word.casefold()
        if lowered in _STOP_WORDS or lowered in _MONTH_MAP:
            continue
        if match.start() == 0:
            continue
        # Skip right after sentence boundary punctuation (. ? ! :)
        prefix = query[: match.start()].rstrip()
        if prefix and prefix[-1] in ".?!:":
            continue
        found.add(lowered)
    return frozenset(found)


def _split_long_text(text: str) -> tuple[str, ...]:
    stripped = (text or "").strip()
    if len(stripped) <= MAX_PARAGRAPH_CHARS + 180:
        return (stripped,) if stripped else ()
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", stripped) if p.strip()]
    if len(paragraphs) <= 1:
        # Fall back to line-grouped overlapping windows.
        lines = [ln for ln in stripped.splitlines() if ln.strip()]
        windows: list[str] = []
        buf: list[str] = []
        size = 0
        for ln in lines:
            if buf and size + len(ln) + 1 > MAX_PARAGRAPH_CHARS:
                windows.append("\n".join(buf))
                carry = buf[-2:] if len(buf) >= 2 else buf[-1:]
                buf = list(carry)
                size = sum(len(x) + 1 for x in buf)
            buf.append(ln)
            size += len(ln) + 1
        if buf:
            windows.append("\n".join(buf))
        return tuple(windows) or (stripped,)
    windows = []
    buf = []
    size = 0
    for para in paragraphs:
        if len(para) > MAX_PARAGRAPH_CHARS + 180:
            if buf:
                windows.append("\n\n".join(buf))
                buf, size = [], 0
            step = max(200, MAX_PARAGRAPH_CHARS - PARAGRAPH_OVERLAP_CHARS)
            for start in range(0, len(para), step):
                chunk = para[start : start + MAX_PARAGRAPH_CHARS].strip()
                if chunk:
                    windows.append(chunk)
                if start + MAX_PARAGRAPH_CHARS >= len(para):
                    break
            continue
        if buf and size + len(para) + 2 > MAX_PARAGRAPH_CHARS:
            windows.append("\n\n".join(buf))
            buf = [buf[-1]] if len(buf[-1]) <= 240 else []
            size = sum(len(x) + 2 for x in buf)
        buf.append(para)
        size += len(para) + 2
    if buf:
        windows.append("\n\n".join(buf))
    return tuple(windows) or (stripped,)


def _parse_tabular_unit_rows(
    unit_text: str,
    location_label: str,
    headers_by_sheet: dict[str, dict[str, str]],
    *,
    is_xlsx: bool,
) -> tuple[str, list[tuple[int, str, str]]]:
    """Parse individual rows from an extracted CSV/TSV/XLSX unit and attach column headers."""
    sheet_match = _SHEET_LABEL_RE.match((location_label or "").strip())
    sheet_name = sheet_match.group(1).strip() if sheet_match else "Table"
    headers = headers_by_sheet.setdefault(sheet_name, {})
    rows_out: list[tuple[int, str, str]] = []
    for raw_line in (unit_text or "").splitlines():
        m = _ROW_PREFIX_RE.match(raw_line.strip())
        if not m:
            continue
        row_num = int(m.group(1))
        body = m.group(2).strip()
        if not body:
            continue
        cells: list[tuple[str, str]] = []
        for piece in body.split(" | "):
            cell_re = _XLSX_CELL_RE if is_xlsx else _CSV_CELL_RE
            cm = cell_re.match(piece.strip())
            if cm:
                cells.append((cm.group(1).upper() if is_xlsx else cm.group(1), cm.group(2).strip()))
            elif piece.strip():
                cells.append((str(len(cells) + 1), piece.strip()))
        if not cells:
            continue
        if not headers:
            for col_key, col_val in cells:
                if col_val:
                    headers[col_key] = col_val
            row_text = f"{sheet_name} Row {row_num} (headers): " + " | ".join(v for _, v in cells if v)
            rows_out.append((row_num, row_text, f"Row {row_num}:"))
            continue
        formatted_cells = []
        for col_key, col_val in cells:
            col_name = headers.get(col_key, col_key)
            formatted_cells.append(f"{col_name}: {col_val}")
        row_text = f"{sheet_name} Row {row_num}: " + " | ".join(formatted_cells)
        rows_out.append((row_num, row_text, f"Row {row_num}:"))
    return sheet_name, rows_out


def _make_passage(
    *,
    passage_key: str,
    dedupe_key: str,
    matter_id: str,
    doc: PilotDocument,
    action_token: str,
    unit_ordinal: int,
    page_number: int,
    line_start: int | None,
    line_end: int | None,
    excerpt_digest: str,
    evidence_kind: str,
    location: str,
    text: str,
    raw_text: str = "",
    attachment_name: str = "",
    attachment_part_index: int = 0,
    row_number: int | None = None,
    sheet_name: str = "",
    find_hint: str = "",
) -> IndexedPassage:
    return IndexedPassage(
        passage_key=passage_key,
        dedupe_key=dedupe_key,
        matter_id=matter_id,
        document_id=doc.document_id,
        source_version_id=doc.version_id,
        source_name=doc.display_name,
        action_token=action_token,
        unit_ordinal=unit_ordinal,
        page_number=page_number,
        line_start=line_start,
        line_end=line_end,
        excerpt_digest=excerpt_digest,
        evidence_kind=evidence_kind,
        location=location,
        text=text,
        raw_text=raw_text or text,
        exact_amounts=extract_canonical_amounts(text),
        exact_ids=extract_canonical_ids(text),
        exact_dates=extract_canonical_dates(text),
        exact_times=extract_canonical_times(text),
        attachment_name=attachment_name,
        attachment_part_index=attachment_part_index,
        row_number=row_number,
        sheet_name=sheet_name,
        find_hint=find_hint,
    )


def _exact_keys_blob(passage: IndexedPassage) -> str:
    parts = [
        *(f"amt_{a.replace('.', '_')}" for a in sorted(passage.exact_amounts)),
        *(f"id_{i.replace('-', '_')}" for i in sorted(passage.exact_ids)),
        *(f"dt_{d.replace('-', '_')}" for d in sorted(passage.exact_dates)),
    ]
    return " ".join(parts)


class _MatterSearchIndex:
    """In-memory per-matter FTS5 + exact + optional cached semantic vector index."""

    def __init__(
        self,
        matter_id: str,
        fingerprint: str,
        passages: tuple[IndexedPassage, ...],
        searched_source_count: int,
        total_source_count: int,
        extracted_attachment_count: int,
        indexed_row_count: int,
        unsearched_items: tuple[UnsearchedItem, ...],
        truncated_items: tuple[str, ...],
    ) -> None:
        self.matter_id = matter_id
        self.fingerprint = fingerprint
        self.passages = passages
        self.searched_source_count = searched_source_count
        self.total_source_count = total_source_count
        self.extracted_attachment_count = extracted_attachment_count
        self.indexed_row_count = indexed_row_count
        self.unsearched_items = unsearched_items
        self.truncated_items = truncated_items
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._conn.execute(
            "CREATE VIRTUAL TABLE passages_fts USING fts5("
            "idx UNINDEXED, dedupe_key UNINDEXED, source_name, location, text, exact_keys, "
            "tokenize='porter unicode61')"
        )
        self._doc_freq: Counter[str] = Counter()
        self._passage_tokens: list[frozenset[str]] = []
        self._passage_bigrams: list[frozenset[tuple[str, str]]] = []
        self._amount_postings: dict[str, list[int]] = {}
        self._id_postings: dict[str, list[int]] = {}
        self._date_postings: dict[str, list[int]] = {}
        self._time_postings: dict[str, list[int]] = {}
        self._embeddings_key: str = ""
        self._embeddings: object | None = None
        self._state_lock = threading.Lock()
        self._refcount: int = 0
        self._retired: bool = False
        self._closed: bool = False

        rows_to_insert = []
        for idx, passage in enumerate(passages):
            rows_to_insert.append((
                idx,
                passage.dedupe_key,
                passage.source_name,
                passage.location,
                passage.text,
                _exact_keys_blob(passage),
            ))
            toks = _all_query_tokens(f"{passage.source_name} {passage.location} {passage.text}")
            tset = frozenset(toks)
            self._passage_tokens.append(tset)
            self._passage_bigrams.append(frozenset(zip(toks, toks[1:])))
            for tok in tset:
                self._doc_freq[tok] += 1
            for amt in passage.exact_amounts:
                self._amount_postings.setdefault(amt, []).append(idx)
            for ident in passage.exact_ids:
                self._id_postings.setdefault(ident, []).append(idx)
            for dt in passage.exact_dates:
                self._date_postings.setdefault(dt, []).append(idx)
            for tm in passage.exact_times:
                self._time_postings.setdefault(tm, []).append(idx)
        self._conn.executemany(
            "INSERT INTO passages_fts(idx, dedupe_key, source_name, location, text, exact_keys) VALUES (?, ?, ?, ?, ?, ?)",
            rows_to_insert,
        )
        self._n_passages = max(len(passages), 1)

    def idf(self, term: str) -> float:
        df = self._doc_freq.get(term, 0)
        return math.log((self._n_passages + 1.0) / (df + 0.5)) + 1.0

    def ensure_embeddings(self, embedder, embedder_key: str):
        with self._lock:
            if self._embeddings is not None and self._embeddings_key == embedder_key:
                return self._embeddings
            if not self.passages:
                self._embeddings = ()
                self._embeddings_key = embedder_key
                return self._embeddings
            texts = [
                f"{p.source_name} | {p.location}\n{p.text}"[:2200]
                for p in self.passages
            ]
            vectors = embedder.embed(texts)
            try:
                import numpy as np

                mat = np.asarray(vectors, dtype=np.float32)
                if mat.ndim == 2 and mat.shape[0] > 0:
                    norms = np.linalg.norm(mat, axis=1, keepdims=True)
                    safe_norms = np.where(norms > 1e-12, norms, 1.0)
                    mat = np.where(norms > 1e-12, mat / safe_norms, 0.0)
                self._embeddings = mat
            except ImportError:
                normalized_rows = []
                for row in vectors:
                    vals = [float(v) for v in row]
                    norm = math.sqrt(sum(v * v for v in vals))
                    if norm > 1e-12:
                        normalized_rows.append(tuple(v / norm for v in vals))
                    else:
                        normalized_rows.append(tuple(0.0 for _ in vals))
                self._embeddings = tuple(normalized_rows)
            self._embeddings_key = embedder_key
            return self._embeddings

    def fts_match(self, fts_query: str, limit: int) -> tuple[list[tuple[int, float]], bool]:
        """Return up to ``limit`` distinct dedupe units (keeping up to 2 top windows each) plus lane_capped."""
        if not fts_query or limit <= 0:
            return [], False
        with self._lock:
            cursor = self._conn.execute(
                "SELECT idx, dedupe_key, -bm25(passages_fts, 0.0, 0.0, 1.4, 0.8, 1.0, 2.0) AS score "
                "FROM passages_fts WHERE passages_fts MATCH ? ORDER BY score DESC",
                (fts_query,),
            )
            # Iterate cursor directly (zero raw .fetchall() calls) so multi-window units
            # cannot crowd out other matching sources before deduplication.
            results: list[tuple[int, float]] = []
            counts_by_dedupe: dict[str, int] = {}
            capped = False
            try:
                for row in cursor:
                    dkey = str(row[1])
                    prev_count = counts_by_dedupe.get(dkey, 0)
                    if prev_count == 0:
                        if len(counts_by_dedupe) >= limit:
                            capped = True
                            break
                        counts_by_dedupe[dkey] = 1
                        results.append((int(row[0]), max(float(row[2]), 0.01)))
                    elif prev_count < 2:
                        counts_by_dedupe[dkey] = prev_count + 1
                        results.append((int(row[0]), max(float(row[2]), 0.01)))
            finally:
                cursor.close()
            return results, capped

    def acquire(self) -> None:
        with self._state_lock:
            self._refcount += 1

    def release(self) -> None:
        should_close = False
        with self._state_lock:
            self._refcount = max(self._refcount - 1, 0)
            if self._retired and self._refcount == 0 and not self._closed:
                self._closed = True
                should_close = True
        if should_close:
            self._close_conn()

    def retire(self) -> None:
        should_close = False
        with self._state_lock:
            self._retired = True
            if self._refcount == 0 and not self._closed:
                self._closed = True
                should_close = True
        if should_close:
            self._close_conn()

    def _close_conn(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception as exc:
                LOGGER.debug("SQLite FTS5 index close failed (%s)", type(exc).__name__)

    def close(self) -> None:
        self.retire()


def build_matter_search_index(
    matter_id: str,
    store: PilotStore,
    *,
    document_ids: frozenset[str] | None = None,
    fingerprint: str = "",
) -> _MatterSearchIndex:
    """Build a matter-scoped, structure-preserving in-memory search index from PilotStore."""
    passages: list[IndexedPassage] = []
    unsearched: list[UnsearchedItem] = []
    truncated: list[str] = []
    searched_sources = 0
    extracted_attachments = 0
    indexed_rows = 0

    with store._lock:
        docs = [
            doc
            for doc in sorted(store.documents.values(), key=lambda d: (d.display_name.casefold(), d.document_id))
            if document_ids is None or doc.document_id in document_ids
        ]
        total_sources = len(docs)
        for doc in docs:
            if doc.state != "ready":
                unsearched.append(
                    UnsearchedItem(
                        source_name=doc.display_name,
                        kind="unreadable_source",
                        reason=doc.message or f"Source state is {doc.state}; cannot be searched.",
                        document_id=doc.document_id,
                    )
                )
                continue
            units = doc.parsed_units()
            if not units:
                unsearched.append(
                    UnsearchedItem(
                        source_name=doc.display_name,
                        kind="no_extracted_text",
                        reason=doc.message or "No searchable text was extracted from this source.",
                        document_id=doc.document_id,
                    )
                )
                continue
            searched_sources += 1
            action_token = store.action_token(doc)
            ev_kind = "transcript" if is_media_type(doc.media_type) else "document"

            if doc.media_type in SPREADSHEET_MEDIA_TYPES:
                is_xlsx = "spreadsheetml" in doc.media_type or doc.display_name.casefold().endswith(".xlsx")
                headers_by_sheet: dict[str, dict[str, str]] = {}
                doc_rows = 0
                row_cap_hit = False
                for ordinal, unit in enumerate(units, 1):
                    sheet_name, parsed_rows = _parse_tabular_unit_rows(
                        unit.text, unit.location, headers_by_sheet, is_xlsx=is_xlsx,
                    )
                    if not parsed_rows:
                        pkey = f"{doc.document_id}:u{ordinal}"
                        passages.append(_make_passage(
                            passage_key=pkey, dedupe_key=pkey, matter_id=matter_id,
                            doc=doc, action_token=action_token, unit_ordinal=ordinal,
                            page_number=unit.number, line_start=unit.line_start, line_end=unit.line_end,
                            excerpt_digest=unit.excerpt_digest, evidence_kind=ev_kind,
                            location=unit.location, text=unit.text,
                        ))
                        continue
                    for row_num, row_text, hint in parsed_rows:
                        if doc_rows >= MAX_INDEXED_ROWS_PER_SOURCE:
                            row_cap_hit = True
                            break
                        doc_rows += 1
                        indexed_rows += 1
                        loc = f"{sheet_name}, Row {row_num}"
                        pkey = f"{doc.document_id}:u{ordinal}:r{row_num}"
                        passages.append(_make_passage(
                            passage_key=pkey, dedupe_key=pkey, matter_id=matter_id,
                            doc=doc, action_token=action_token, unit_ordinal=ordinal,
                            page_number=unit.number, line_start=unit.line_start, line_end=unit.line_end,
                            excerpt_digest=unit.excerpt_digest, evidence_kind=ev_kind,
                            location=loc, text=row_text, raw_text=row_text,
                            row_number=row_num, sheet_name=sheet_name, find_hint=hint,
                        ))
                    if row_cap_hit:
                        break
                if row_cap_hit:
                    truncated.append(
                        f"{doc.display_name}: indexed first {MAX_INDEXED_ROWS_PER_SOURCE:,} rows; later rows were cut off."
                    )
                continue

            # Regular documents (TXT, PDF, DOCX, EML, transcripts, OCR images)
            for ordinal, unit in enumerate(units, 1):
                loc = unit.location
                base_dedupe = f"{doc.document_id}:u{ordinal}"
                windows = _split_long_text(unit.text)
                for w_idx, window_text in enumerate(windows):
                    pkey = f"{base_dedupe}:w{w_idx}" if len(windows) > 1 else base_dedupe
                    passages.append(_make_passage(
                        passage_key=pkey, dedupe_key=base_dedupe, matter_id=matter_id,
                        doc=doc, action_token=action_token, unit_ordinal=ordinal,
                        page_number=unit.number, line_start=unit.line_start, line_end=unit.line_end,
                        excerpt_digest=unit.excerpt_digest, evidence_kind=ev_kind,
                        location=loc, text=window_text, raw_text=unit.text,
                    ))

            # For .eml files, separately index named document attachments and report unsearched attachments
            if doc.media_type in EMAIL_MEDIA_TYPES and doc.stored_name:
                try:
                    verified_path = store.source_path(doc.document_id, verify_digest=True)
                except Exception:
                    verified_path = None
                if verified_path is not None and verified_path.is_file():
                    try:
                        att_extraction = extract_email_attachments(verified_path)
                    except ValueError as exc:
                        unsearched.append(
                            UnsearchedItem(
                                source_name=doc.display_name,
                                kind="email_attachment_error",
                                reason=f"Email attachment inspection failed: {exc}",
                                document_id=doc.document_id,
                            )
                        )
                    else:
                        first_unit = units[0]
                        for att in att_extraction.attachments:
                            extracted_attachments += 1
                            att_suffix = PurePosixPath(att.filename.replace("\\", "/")).suffix.casefold()
                            is_att_table = att_suffix in {".csv", ".tsv", ".xlsx"}
                            att_headers: dict[str, dict[str, str]] = {}
                            for sec_idx, sec in enumerate(att.sections, 1):
                                if is_att_table:
                                    s_name, parsed_rows = _parse_tabular_unit_rows(
                                        sec.text, sec.label, att_headers, is_xlsx=(att_suffix == ".xlsx"),
                                    )
                                    if parsed_rows:
                                        for row_num, row_text, hint in parsed_rows[:MAX_INDEXED_ROWS_PER_SOURCE]:
                                            indexed_rows += 1
                                            loc = f"Attachment: {att.filename} · {s_name}, Row {row_num}"
                                            pkey = f"{doc.document_id}:att:p{att.part_index}:{att.filename}:s{sec_idx}:{s_name}:r{row_num}"
                                            att_digest = hashlib.sha256(row_text.encode("utf-8")).hexdigest()
                                            passages.append(_make_passage(
                                                passage_key=pkey, dedupe_key=pkey, matter_id=matter_id,
                                                doc=doc, action_token=action_token, unit_ordinal=1,
                                                page_number=first_unit.number,
                                                line_start=None, line_end=None,
                                                excerpt_digest=att_digest,
                                                evidence_kind="document",
                                                location=loc, text=row_text, raw_text=row_text,
                                                attachment_name=att.filename,
                                                attachment_part_index=att.part_index,
                                                row_number=row_num,
                                                sheet_name=s_name, find_hint=hint,
                                            ))
                                        continue
                                loc = f"Attachment: {att.filename} · {sec.label}"
                                base_att = f"{doc.document_id}:att:p{att.part_index}:{att.filename}:s{sec_idx}:{sec.number}"
                                att_sec_digest = hashlib.sha256(sec.text.encode("utf-8")).hexdigest()
                                for w_idx, window_text in enumerate(_split_long_text(sec.text)):
                                    pkey = f"{base_att}:w{w_idx}"
                                    passages.append(_make_passage(
                                        passage_key=pkey, dedupe_key=base_att, matter_id=matter_id,
                                        doc=doc, action_token=action_token, unit_ordinal=1,
                                        page_number=first_unit.number,
                                        line_start=None, line_end=None,
                                        excerpt_digest=att_sec_digest,
                                        evidence_kind="document",
                                        location=loc, text=window_text, raw_text=sec.text,
                                        attachment_name=att.filename,
                                        attachment_part_index=att.part_index,
                                    ))
                        for un in att_extraction.unsearched:
                            unsearched.append(
                                UnsearchedItem(
                                    source_name=f"{doc.display_name} ▸ {un.filename}",
                                    kind="unsearched_attachment",
                                    reason=un.reason,
                                    document_id=doc.document_id,
                                )
                            )

    return _MatterSearchIndex(
        matter_id=matter_id,
        fingerprint=fingerprint,
        passages=tuple(passages),
        searched_source_count=searched_sources,
        total_source_count=total_sources,
        extracted_attachment_count=extracted_attachments,
        indexed_row_count=indexed_rows,
        unsearched_items=tuple(unsearched),
        truncated_items=tuple(truncated),
    )


def decompose_query(query: str, *, max_subqueries: int = DEFAULT_MAX_SUBQUERIES) -> tuple[tuple[str, str], ...]:
    """Deterministically break a complex question into bounded sub-queries (query, kind)."""
    cleaned = " ".join((query or "").split()).strip()
    if not cleaned:
        return ()
    budget = min(max(int(max_subqueries), 1), 6)
    subqueries: list[tuple[str, str]] = [(cleaned, "primary")]
    seen = {cleaned.casefold()}

    def _add(text: str, kind: str) -> None:
        norm = " ".join(text.split()).strip()
        if not norm or len(subqueries) >= budget:
            return
        key = norm.casefold()
        if key in seen or len(_all_query_tokens(norm)) < 1:
            return
        seen.add(key)
        subqueries.append((norm, kind))

    # Sub-query for explicit exact anchors (IDs, dollar amounts, dates) when buried inside a long question
    amounts = sorted(extract_canonical_amounts(cleaned))
    ids = sorted(extract_canonical_ids(cleaned))
    dates = sorted(extract_canonical_dates(cleaned))
    if (amounts or ids or dates) and len(_all_query_tokens(cleaned)) >= 5:
        anchor_parts = [*ids[:3], *amounts[:2], *dates[:2]]
        _add(" ".join(anchor_parts), "exact_anchors")

    # Split multi-clause or comparative questions
    clauses = [part.strip(" ,;:-") for part in _CLAUSE_SPLIT_RE.split(cleaned) if part.strip()]
    if len(clauses) >= 2:
        for clause in clauses:
            if len(_substantive_tokens(clause)) >= 2:
                _add(clause, "clause")

    # If a comparative question names multiple evidence facets (e.g., emails, bank records, witness statements)
    if len(subqueries) < budget and re.search(r"\b(?:compare|contradict|impeach|reconcile|cross[- ]check|discrepancy)\b", cleaned, re.IGNORECASE):
        proper = sorted(_query_proper_nouns(cleaned))
        if proper and len(proper) >= 2:
            _add(" ".join(proper[:4]), "entity_focus")

    return tuple(subqueries[:budget])


def _short_excerpt(text: str, query: str, exact_targets: Sequence[str], limit: int = MAX_EXCERPT_SNIPPET_CHARS) -> str:
    """Return a concise excerpt centered on the strongest exact key or query-term hit."""
    cleaned = " ".join((text or "").split()).strip()
    if len(cleaned) <= limit:
        return cleaned
    lowered = cleaned.casefold()
    hit_pos: int | None = None
    for target in exact_targets:
        if not target:
            continue
        # Match raw or comma-formatted dollar amounts and exact IDs
        candidates = [target.casefold()]
        if re.fullmatch(r"\d+\.\d{2}", target):
            whole, frac = target.split(".")
            with_commas = f"{int(whole):,}"
            candidates.extend((f"${with_commas}.{frac}", f"{with_commas}.{frac}", f"${with_commas}", with_commas, whole))
        for cand in candidates:
            pos = lowered.find(cand)
            if pos >= 0:
                hit_pos = pos
                break
        if hit_pos is not None:
            break
    if hit_pos is None:
        q_terms = sorted(set(_substantive_tokens(query)), key=lambda t: -len(t))
        for term in q_terms:
            pos = lowered.find(term)
            if pos >= 0:
                hit_pos = pos
                break
    if hit_pos is None:
        return cleaned[: limit - 1].rstrip() + "…"
    start = max(0, hit_pos - limit // 3)
    if start > 0:
        space = cleaned.find(" ", start)
        if 0 < space < hit_pos:
            start = space + 1
    end = min(len(cleaned), start + limit)
    if end < len(cleaned):
        rspace = cleaned.rfind(" ", start, end)
        if rspace > start + limit // 2:
            end = rspace
    snippet = cleaned[start:end].strip()
    if start > 0:
        snippet = "…" + snippet
    if end < len(cleaned):
        snippet = snippet + "…"
    return snippet


def _default_find_hint(passage: IndexedPassage, query: str) -> str:
    if passage.find_hint:
        return passage.find_hint
    for ident in sorted(passage.exact_ids):
        if ident in query.casefold():
            return ident
    for term in sorted(set(_substantive_tokens(query)), key=lambda t: -len(t)):
        if term in passage.text.casefold():
            return term
    return ""


class MatterSearchService:
    """Cached, matter-isolated evidence search with exact, FTS5, and optional local semantic lanes."""

    def __init__(self, *, max_cached_matters: int = 8) -> None:
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str], _MatterSearchIndex] = {}
        self._max_cached = max(1, int(max_cached_matters))

    def _get_index(
        self,
        matter_id: str,
        store: PilotStore,
        *,
        document_ids: frozenset[str] | None = None,
        fingerprint: str = "",
    ) -> _MatterSearchIndex:
        scope_tag = hashlib.sha256(",".join(sorted(document_ids)).encode()).hexdigest()[:12] if document_ids is not None else "all"
        if not fingerprint:
            with store._lock:
                parts = sorted(
                    f"{d.document_id}:{d.version_id}:{d.state}:{len(d.units)}"
                    for d in store.documents.values()
                    if document_ids is None or d.document_id in document_ids
                )
            fingerprint = hashlib.sha256("|".join(parts).encode()).hexdigest()[:24]
        cache_key = (matter_id, f"{fingerprint}:{scope_tag}")
        with self._lock:
            existing = self._cache.get(cache_key)
            if existing is not None:
                existing.acquire()
                return existing
        built = build_matter_search_index(matter_id, store, document_ids=document_ids, fingerprint=fingerprint)
        with self._lock:
            existing = self._cache.get(cache_key)
            if existing is not None:
                existing.acquire()
                built.retire()
                return existing
            # Retire stale entries for the same matter only after active readers finish
            stale = [k for k in self._cache if k[0] == matter_id and k != cache_key]
            for k in stale:
                old = self._cache.pop(k, None)
                if old is not None:
                    old.retire()
            while len(self._cache) >= self._max_cached:
                oldest_key = next(iter(self._cache))
                old = self._cache.pop(oldest_key, None)
                if old is not None:
                    old.retire()
            built.acquire()
            self._cache[cache_key] = built
        return built

    def _score_single_query(
        self,
        index: _MatterSearchIndex,
        query: str,
        *,
        retrieval_mode: str,
        embedder=None,
        embedder_key: str = "",
    ) -> tuple[dict[int, float], dict[int, set[str]], bool, bool, bool]:
        q_tokens = _all_query_tokens(query)
        q_sub = _substantive_tokens(query)
        q_amounts = extract_canonical_amounts(query)
        q_ids = extract_canonical_ids(query)
        q_dates = extract_canonical_dates(query)
        q_times = extract_canonical_times(query)
        q_proper = _query_proper_nouns(query)
        q_bigrams = frozenset(zip(q_tokens, q_tokens[1:]))

        scores: dict[int, float] = {}
        signals: dict[int, set[str]] = {}
        lex_hits: dict[int, float] = {}
        fts_capped = False

        if retrieval_mode in {"exact_fts", "hybrid"}:
            # 1. Exact postings (dollar amounts, identifiers, dates, times)
            exact_idxs: set[int] = set()
            for amt in q_amounts:
                for i in index._amount_postings.get(amt, ()):
                    exact_idxs.add(i)
                    signals.setdefault(i, set()).add("exact_amount")
            for ident in q_ids:
                for i in index._id_postings.get(ident, ()):
                    exact_idxs.add(i)
                    signals.setdefault(i, set()).add("exact_id")
            for dt in q_dates:
                for i in index._date_postings.get(dt, ()):
                    exact_idxs.add(i)
                    signals.setdefault(i, set()).add("exact_date")
            for tm in q_times:
                for i in index._time_postings.get(tm, ()):
                    exact_idxs.add(i)
                    signals.setdefault(i, set()).add("exact_time")

            # 2. FTS5 BM25 lane (capped by distinct dedupe units, never raw overlapping windows)
            unique_fts = list(dict.fromkeys(q_tokens))[:24]
            if unique_fts:
                fts_rows, fts_capped = index.fts_match(" OR ".join(f'"{t}"' for t in unique_fts), limit=120)
            else:
                fts_rows = []
            bm25_map = {idx: sc for idx, sc in fts_rows}
            max_bm25 = max(bm25_map.values(), default=1.0) or 1.0

            cand_indices = set(bm25_map) | exact_idxs
            total_q_idf = sum(index.idf(t) for t in set(q_sub)) or 1.0
            q_proper_in_corpus = {p for p in q_proper if index._doc_freq.get(p, 0) > 0}

            for idx in cand_indices:
                ptoks = index._passage_tokens[idx]
                matched_sub = set(q_sub).intersection(ptoks)
                matched_idf = sum(index.idf(t) for t in matched_sub)
                idf_coverage = matched_idf / total_q_idf
                bm25_norm = bm25_map.get(idx, 0.0) / max_bm25
                bigram_hits = len(q_bigrams.intersection(index._passage_bigrams[idx]))
                sig = signals.setdefault(idx, set())

                if idx in bm25_map:
                    sig.add("full_text")

                lex_score = (
                    0.45 * bm25_norm
                    + 0.55 * idf_coverage
                    + 0.14 * min(bigram_hits, 4)
                )
                if "exact_id" in sig:
                    lex_score += 2.2
                if "exact_amount" in sig:
                    lex_score += 2.0
                if "exact_date" in sig:
                    lex_score += 0.65
                if "exact_time" in sig:
                    lex_score += 0.45
                if q_proper and q_proper.intersection(ptoks):
                    lex_score += 0.35 * len(q_proper.intersection(ptoks))
                lex_hits[idx] = lex_score

            # Query-level honest no-hit gate: reject queries whose concrete anchors/entities
            # are completely absent from the corpus and whose best lexical candidate is weak.
            if lex_hits:
                top_idx = max(lex_hits, key=lambda i: lex_hits[i])
                top_sig = signals.get(top_idx, set())
                top_ptoks = index._passage_tokens[top_idx]
                top_matched = set(q_sub).intersection(top_ptoks)
                top_idf_cov = sum(index.idf(t) for t in top_matched) / total_q_idf
                top_distinctive = sum(1 for t in top_matched if index.idf(t) >= 2.2)
                any_exact_id_hit = any("exact_id" in signals.get(i, ()) for i in lex_hits)
                any_exact_amt_hit = any("exact_amount" in signals.get(i, ()) for i in lex_hits)
                any_proper_hit = bool(q_proper_in_corpus)

                no_hit = False
                if q_ids and not any_exact_id_hit and top_idf_cov < 0.45 and top_distinctive < 2:
                    no_hit = True
                elif q_amounts and not any_exact_amt_hit and top_idf_cov < 0.50 and top_distinctive < 2:
                    no_hit = True
                elif len(q_proper) >= 2 and not any_proper_hit and top_idf_cov < 0.55:
                    no_hit = True
                elif len(q_proper) == 1 and not any_proper_hit and top_idf_cov < 0.40 and top_distinctive < 2:
                    no_hit = True
                elif len(set(q_sub)) >= 3 and len(top_matched) < 2 and top_idf_cov < 0.25 and not (top_sig & {"exact_id", "exact_amount", "exact_date", "exact_time"}):
                    no_hit = True
                if no_hit:
                    lex_hits.clear()
                    fts_capped = False

        semantic_active = False
        sem_capped = False
        sem_hits: dict[int, float] = {}
        sem_z_scores: dict[int, float] = {}
        if retrieval_mode in {"semantic", "hybrid"} and embedder is not None and index.passages:
            doc_vecs = index.ensure_embeddings(embedder, embedder_key or type(embedder).__name__)
            q_vec = embedder.embed([query])[0]
            semantic_active = True
            try:
                import numpy as np

                qv = np.asarray(q_vec, dtype=np.float32)
                q_norm = float(np.linalg.norm(qv))
                if q_norm > 1e-12:
                    qv = qv / q_norm
                    sims_arr = doc_vecs @ qv
                    sims = [float(x) for x in sims_arr]
                else:
                    sims = [0.0 for _ in range(len(index.passages))]
            except Exception:
                q_vals = [float(v) for v in q_vec]
                q_norm = math.sqrt(sum(v * v for v in q_vals))
                if q_norm > 1e-12:
                    q_unit = [v / q_norm for v in q_vals]
                    sims = []
                    for row in doc_vecs:
                        r_vals = [float(v) for v in row]
                        r_norm = math.sqrt(sum(v * v for v in r_vals))
                        if r_norm > 1e-12:
                            sims.append(sum((a / r_norm) * b for a, b in zip(r_vals, q_unit)))
                        else:
                            sims.append(0.0)
                else:
                    sims = [0.0 for _ in range(len(index.passages))]
            if sims:
                small_pop = len(sims) < 8
                mean_sim = sum(sims) / len(sims)
                var_sim = sum((s - mean_sim) ** 2 for s in sims) / max(len(sims), 1)
                std_sim = math.sqrt(var_sim) or 1e-6
                # Deduplicate overlapping windows by dedupe_key before capping at 120 distinct units
                # so one multi-window unit cannot crowd out other matching sources.
                sem_dedupe_seen: set[str] = set()
                for idx in sorted(range(len(sims)), key=lambda i: -sims[i]):
                    sim = sims[idx]
                    z = (sim - mean_sim) / std_sim
                    # Calibrated semantic relevance: population z-score for larger matters, direct cosine floor when n < 8
                    if not ((small_pop and sim >= 0.74) or (not small_pop and sim >= 0.72 and z >= 1.65)):
                        break
                    dkey = index.passages[idx].dedupe_key
                    if dkey in sem_dedupe_seen:
                        continue
                    if len(sem_dedupe_seen) >= 120:
                        sem_capped = True
                        break
                    sem_dedupe_seen.add(dkey)
                    sem_hits[idx] = sim
                    sem_z_scores[idx] = z
                    signals.setdefault(idx, set()).add("semantic")

        if retrieval_mode == "exact_fts":
            scores = dict(lex_hits)
        elif retrieval_mode == "semantic":
            # Strictly semantic-only with small-population cosine fallback and z-score peak gate
            small_pop = len(index.passages) < 8
            for idx, sim in sem_hits.items():
                z = sem_z_scores.get(idx, 0.0)
                if (small_pop and sim >= 0.78) or (not small_pop and z >= 2.25 and sim >= 0.75):
                    scores[idx] = sim + 0.05 * max(z, 0.0)
        else:
            # Hybrid fusion: preserve exact/lexical precision while letting strong semantic peaks rescue paraphrases
            small_pop = len(index.passages) < 8
            lex_ranked = sorted(lex_hits, key=lambda i: (-lex_hits[i], i))
            sem_ranked = sorted(sem_hits, key=lambda i: (-sem_hits[i], i))
            lex_rank_map = {idx: r for r, idx in enumerate(lex_ranked, 1)}
            sem_rank_map = {idx: r for r, idx in enumerate(sem_ranked, 1)}
            all_idxs = set(lex_rank_map) | set(sem_rank_map)
            for idx in all_idxs:
                in_lex = idx in lex_rank_map
                z = sem_z_scores.get(idx, 0.0)
                sim = sem_hits.get(idx, 0.0)
                # Semantic-only rescue requires a strong peak (or high cosine in small populations)
                sem_rescue_ok = (small_pop and sim >= 0.78) or (not small_pop and z >= 2.35 and sim >= 0.76)
                if not in_lex and not sem_rescue_ok:
                    continue
                rrf = 0.0
                if in_lex:
                    rrf += 1.35 / (30.0 + lex_rank_map[idx]) + 0.025 * lex_hits[idx]
                if idx in sem_rank_map:
                    # Stronger semantic weight when lexical overlap is thin (paraphrases)
                    sem_weight = 1.05 if not in_lex else 0.75
                    rrf += sem_weight / (30.0 + sem_rank_map[idx]) + 0.01 * max(z - 1.5, 0.0)
                sig = signals.get(idx, set())
                if "exact_id" in sig:
                    rrf += 0.18
                if "exact_amount" in sig:
                    rrf += 0.16
                if "exact_date" in sig:
                    rrf += 0.04
                if "exact_time" in sig:
                    rrf += 0.03
                scores[idx] = rrf

        return scores, signals, semantic_active, fts_capped, sem_capped

    def search(
        self,
        matter_id: str,
        store: PilotStore,
        query: str,
        *,
        budget: SearchBudget = SearchBudget(),
        document_ids: frozenset[str] | None = None,
        fingerprint: str = "",
        retrieval_mode: str = "exact_fts",
        embedder=None,
        embedder_key: str = "",
        enrich_lead: Callable[[IndexedPassage, SearchLead], SearchLead | None] | None = None,
    ) -> MatterSearchResult:
        index = self._get_index(matter_id, store, document_ids=document_ids, fingerprint=fingerprint)
        try:
            return self._search_with_index(
                index,
                matter_id,
                query,
                budget=budget,
                retrieval_mode=retrieval_mode,
                embedder=embedder,
                embedder_key=embedder_key,
                enrich_lead=enrich_lead,
            )
        finally:
            index.release()

    def _search_with_index(
        self,
        index: _MatterSearchIndex,
        matter_id: str,
        query: str,
        *,
        budget: SearchBudget,
        retrieval_mode: str,
        embedder=None,
        embedder_key: str = "",
        enrich_lead: Callable[[IndexedPassage, SearchLead], SearchLead | None] | None = None,
    ) -> MatterSearchResult:
        started = time.perf_counter()
        cleaned_query = " ".join((query or "").split()).strip()
        if index.matter_id != matter_id:
            raise PermissionError("Matter search isolation boundary violation.")

        effective_mode = retrieval_mode
        if effective_mode in {"hybrid", "semantic"} and embedder is None:
            effective_mode = "exact_fts"

        subquery_plan = decompose_query(cleaned_query, max_subqueries=budget.max_subqueries)
        combined_scores: dict[int, float] = {}
        combined_signals: dict[int, set[str]] = {}
        matched_subqueries: dict[int, list[str]] = {}
        subquery_records: list[SubqueryRecord] = []
        time_budget_hit = False
        semantic_active = False
        fts_lane_capped = False
        sem_lane_capped = False

        for sub_idx, (sub_q, sub_kind) in enumerate(subquery_plan):
            if sub_idx > 0 and (time.perf_counter() - started) >= budget.max_seconds:
                time_budget_hit = True
                break
            sub_t0 = time.perf_counter()
            sub_scores, sub_signals, sub_sem, sub_fts_capped, sub_sem_capped = self._score_single_query(
                index,
                sub_q,
                retrieval_mode=effective_mode,
                embedder=embedder,
                embedder_key=embedder_key,
            )
            semantic_active = semantic_active or sub_sem
            fts_lane_capped = fts_lane_capped or sub_fts_capped
            sem_lane_capped = sem_lane_capped or sub_sem_capped
            sub_ms = round((time.perf_counter() - sub_t0) * 1000.0, 2)
            subquery_records.append(SubqueryRecord(sub_q, sub_kind, len(sub_scores), sub_ms))
            # Weight primary query highest; sub-queries boost multi-facet recall cleanly
            weight = 1.0 if sub_kind == "primary" else (0.85 if sub_kind == "exact_anchors" else 0.65)
            for idx, sc in sub_scores.items():
                combined_scores[idx] = max(combined_scores.get(idx, 0.0), sc * weight) + (
                    0.15 * min(combined_scores.get(idx, 0.0), sc * weight)
                )
                combined_signals.setdefault(idx, set()).update(sub_signals.get(idx, set()))
                matched_subqueries.setdefault(idx, []).append(sub_q)

        # Deduplicate overlapping paragraph windows while keeping distinct rows, attachments, and units
        best_by_dedupe: dict[str, tuple[int, float]] = {}
        for idx, sc in combined_scores.items():
            dkey = index.passages[idx].dedupe_key
            prev = best_by_dedupe.get(dkey)
            if prev is None or sc > prev[1]:
                best_by_dedupe[dkey] = (idx, sc)

        ranked_pairs = sorted(
            best_by_dedupe.values(),
            key=lambda item: (-item[1], index.passages[item[0]].source_name.casefold(), index.passages[item[0]].unit_ordinal, item[0]),
        )
        total_matches = len(ranked_pairs)
        capped = total_matches > budget.max_results or fts_lane_capped or sem_lane_capped
        truncated_items = list(index.truncated_items)
        if fts_lane_capped:
            truncated_items.append(
                "Lexical candidate pool reached the 120-unit per-subquery limit; lower-ranked matches were cut off."
            )
        if sem_lane_capped:
            truncated_items.append(
                "Semantic candidate pool reached the 120-unit per-subquery limit; lower-ranked matches were cut off."
            )
        exact_targets = tuple(
            (*sorted(extract_canonical_ids(cleaned_query)), *sorted(extract_canonical_amounts(cleaned_query)), *sorted(extract_canonical_dates(cleaned_query)))
        )

        leads: list[SearchLead] = []
        for idx, sc in ranked_pairs:
            if len(leads) >= budget.max_results:
                break
            p = index.passages[idx]
            if p.matter_id != matter_id:
                raise PermissionError("Matter search isolation boundary violation.")
            snippet = _short_excerpt(p.text, cleaned_query, exact_targets)
            lead = SearchLead(
                rank=len(leads) + 1,
                document_id=p.document_id,
                source_version_id=p.source_version_id,
                source_name=p.source_name,
                location=p.location,
                excerpt=snippet,
                score=round(float(sc), 4),
                matched_signals=tuple(sorted(combined_signals.get(idx, ()))),
                matched_subqueries=tuple(dict.fromkeys(matched_subqueries.get(idx, ()))),
                unit_ordinal=p.unit_ordinal,
                page_number=p.page_number,
                line_start=p.line_start,
                line_end=p.line_end,
                excerpt_digest=p.excerpt_digest,
                evidence_kind=p.evidence_kind,
                action_token=p.action_token,
                attachment_name=p.attachment_name,
                attachment_part_index=p.attachment_part_index,
                row_number=p.row_number,
                sheet_name=p.sheet_name,
                find_hint=_default_find_hint(p, cleaned_query),
                full_text=p.text,
            )
            if enrich_lead is not None:
                enriched = enrich_lead(p, lead)
                if enriched is None:
                    continue
                lead = enriched
            leads.append(lead)

        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        outcome = "leads_found" if leads else "no_hits_in_searched_material"
        notice = (
            f"Showing {len(leads)} ranked lead{'s' if len(leads) != 1 else ''} for direct review (not verified findings)."
            if leads
            else NO_HITS_NOTICE
        )
        coverage = SearchCoverage(
            searched_source_count=index.searched_source_count,
            total_source_count=index.total_source_count,
            searched_passage_count=len(index.passages),
            extracted_attachment_count=index.extracted_attachment_count,
            indexed_row_count=index.indexed_row_count,
            unsearched_items=index.unsearched_items,
            truncated_items=tuple(truncated_items),
            subqueries_executed=len(subquery_records),
            subquery_budget=budget.max_subqueries,
            results_returned=len(leads),
            total_candidate_matches=total_matches,
            results_capped=capped,
            time_budget_hit=time_budget_hit,
            retrieval_mode=effective_mode,
            semantic_active=semantic_active,
        )
        pool_keys = tuple(
            (index.passages[idx].source_name, index.passages[idx].location, index.passages[idx].text)
            for idx, _ in ranked_pairs[:100]
        )
        return MatterSearchResult(
            matter_id=matter_id,
            query=cleaned_query,
            outcome=outcome,
            notice=notice,
            leads=tuple(leads),
            subqueries=tuple(subquery_records),
            coverage=coverage,
            elapsed_ms=elapsed_ms,
            pool_keys=pool_keys,
        )
