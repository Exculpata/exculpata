"""Pure-stdlib query parsing, canonical anchor extraction, compound splitting, and snippet formatting."""
from __future__ import annotations

from datetime import date as _CalendarDate
from decimal import Decimal, InvalidOperation
import re
from typing import Iterable, Mapping, Sequence

DEFAULT_MAX_SUBQUERIES = 4
MAX_EXCERPT_SNIPPET_CHARS = 240

STOP_WORDS = frozenset({
    "a", "about", "after", "all", "also", "an", "and", "any", "anyone", "anything",
    "are", "as", "at", "be", "because", "been", "before", "between", "both", "but",
    "by", "can", "compare", "could", "did", "do", "document", "documents", "does",
    "during", "each", "either", "email", "emails", "ever", "every", "everything",
    "evidence", "file", "files", "find", "for", "from", "had", "happen", "happened",
    "happening", "has", "have", "her", "here", "him", "his", "how", "if", "in",
    "into", "is", "it", "its", "list", "made", "make", "may", "me", "more", "most",
    "no", "not", "nothing", "occur", "occurred", "occurring", "of", "on", "one",
    "only", "or", "other", "our", "out", "over", "record", "records", "review",
    "said", "say", "says", "search", "see", "she", "should", "show", "some",
    "someone", "something", "source", "sources", "statement", "statements", "such",
    "tell", "than", "that", "the", "their", "them", "then", "there", "these", "they",
    "this", "those", "through", "to", "under", "up", "us", "was", "we", "were",
    "what", "when", "where", "whether", "which", "while", "who", "whom", "whose",
    "why", "will", "with", "within", "without", "would", "you", "your",
})

GENERIC_RECORD_TERMS = frozenset({
    "agreement", "agreements", "appendix", "approval", "approvals",
    "attachment", "attachments", "authorization", "authorizations", "authorize",
    "authorized", "billing", "certificate", "certificates", "confirmation",
    "confirmations", "contract", "contracts", "copy", "copies", "correspondence",
    "draft", "drafts", "entry", "entries", "exhibit", "exhibits", "filing",
    "filings", "form", "forms", "invoice", "invoiced", "invoices", "item",
    "items", "ledger", "ledgers", "letter", "letters", "log", "logs",
    "manifest", "manifests", "memo", "memorandum", "memos", "message",
    "messages", "note", "notes", "notice", "notices", "order", "orders",
    "page", "pages", "paper", "papers", "receipt", "receipts", "report",
    "reports", "request", "requests", "row", "rows", "schedule", "schedules",
    "section", "sections", "sheet", "sheets", "summary", "summaries",
    "table", "tables", "thread", "threads",
})

NON_DISTINGUISHING_MODIFIERS = frozenset({
    "absent", "actual", "available", "complete", "current", "entire", "existing",
    "final", "full", "latest", "lost", "missing", "original", "recent",
    "related", "relevant", "supporting", "unlocated", "unproduced", "unsigned",
    "updated",
})

QUERY_INSTRUCTION_TERMS = frozenset({
    "bring", "bringing", "confirm", "confirming",
    "contain", "contained", "containing", "contains",
    "describe", "describing", "discovery", "display", "displaying",
    "examine", "examining", "exist", "existed", "existing", "exists",
    "explain", "explaining", "fetch", "fetched", "fetching",
    "finding", "found", "get", "getting", "give", "giving",
    "help", "helping", "identify", "identified", "identifying",
    "include", "included", "includes", "including",
    "inspect", "inspected", "inspecting", "kindly", "know", "knowing",
    "locate", "located", "locating", "look", "looking", "lookup",
    "mention", "mentioned", "mentioning", "mentions",
    "need", "needed", "needing", "obtain", "obtained", "obtaining",
    "outline", "please", "provide", "provided", "providing",
    "pull", "pulled", "pulling", "read", "reading",
    "retrieve", "retrieved", "retrieving", "reviewing",
    "searching", "seeing", "showing", "summarize", "summarizing",
    "surface", "surfacing", "telling", "trying",
    "uncover", "uncovering", "verify", "verifying",
    "view", "viewing", "want", "wanting",
})

_TOKEN_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)
_TOKEN_2PLUS_RE = re.compile(r"[a-z0-9]{2,}")
_MONEY_RE = re.compile(
    r"(?:\$\s*|\bUSD\s*)(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?\b"
    r"|\b(\d{1,3}(?:,\d{3})+)(?:\.(\d{1,2}))?\b"
    r"|\b(\d{4,})\.(\d{2})\b",
    re.IGNORECASE,
)
_MONEY_PREFIX_RE = re.compile(
    r"(?:\$\s*|\b[Uu][Ss][Dd]\s*)(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?\b"
)
_MONEY_COMMA_RE = re.compile(r"\b(\d{1,3}(?:,\d{3})+)(?:\.(\d{1,2}))?\b")
_MONEY_PLAIN_DEC_RE = re.compile(r"\b(\d{4,})\.(\d{2})\b")
_ID_RE = re.compile(
    r"\b(?=[A-Za-z0-9-]{4,}\b)(?=[A-Za-z0-9-]*[A-Za-z])(?=[A-Za-z0-9-]*\d)[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+\b"
    r"|\b(?=[A-Z0-9]{5,}\b)(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*\d)[A-Z0-9]+\b"
    r"|\b[A-Z]{1,3}-\d{2,}\b"
)
_ID_FAST_RE = re.compile(r"\b(?:[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+|[A-Z0-9]{5,})\b")
_MONTH_MAP: Mapping[str, int] = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_MONTH_NAME_PATTERN = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)
_DASH_DATE_RE = re.compile(
    r"(?<![A-Za-z0-9-])(\d{4}|\d{1,2})-(\d{1,2})-(\d{4}|\d{1,2})(?=$|[^A-Za-z0-9-]|[Tt]\d{2}:\d{2})"
)
_SLASH_ANY_DATE_RE = re.compile(
    r"(?<![A-Za-z0-9/])(\d{4}|\d{1,2})/(\d{1,2})/(\d{4}|\d{1,2})(?![A-Za-z0-9/])"
)
_MDY_LOWER_RE = re.compile(
    rf"\b({_MONTH_NAME_PATTERN})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b"
)
_DMY_LOWER_RE = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_NAME_PATTERN})\.?,?\s+(\d{{4}})\b"
)
_DMY_SEP_LOWER_RE = re.compile(
    rf"(?<![a-z0-9/-])(\d{{1,2}})[-/]({_MONTH_NAME_PATTERN})[-/](\d{{4}}|\d{{2}})(?![a-z0-9/-])"
)
_MDY_RE = re.compile(
    rf"\b({_MONTH_NAME_PATTERN})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b",
    re.IGNORECASE,
)
_DMY_RE = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_NAME_PATTERN})\.?,?\s+(\d{{4}})\b",
    re.IGNORECASE,
)
_DMY_SEP_RE = re.compile(
    rf"(?<![A-Za-z0-9/-])(\d{{1,2}})[-/]({_MONTH_NAME_PATTERN})[-/](\d{{4}}|\d{{2}})(?![A-Za-z0-9/-])",
    re.IGNORECASE,
)
_ISO_TIMESTAMP_RE = re.compile(
    r"(?<![A-Za-z0-9-])\d{4}-\d{1,2}-\d{1,2}[Tt]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:[Zz]|[+-]\d{2}:?\d{2})?"
)
_CLOCK_RE = re.compile(
    r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?(?:\s*([aApP]\.?[mM]\.?))?(?!\d)"
)
_COLON_CLOCK_HINT_RE = re.compile(r"\d:[0-5]\d")
_PROPER_TOKEN_RE = re.compile(r"\b([A-Z][a-z]{2,}(?:[-'][A-Z][a-z]+)?)\b")
_CLAUSE_SPLIT_RE = re.compile(
    r"[?;]"
    r"|\s+\b(?:versus|vs\.?)\b\s+"
    r"|(?:,\s*|\s+)\b(?:and|or)\s+(?:also\s+)?"
    r"(?=(?:what|where|when|who|which|how|whether|why|did|does|do|was|were|is|are|has|have|had|can|could|should|would|will)\b)",
    re.IGNORECASE,
)
_LEADING_CONJUNCTION_RE = re.compile(r"^(?:and|or|also|but)\s+", re.IGNORECASE)
_ANAPHORIC_PRONOUN_RE = re.compile(
    r"\b(?:it|its|that|this|these|those|they|them|their|he|him|his|she|her)\b",
    re.IGNORECASE,
)


_HAS_DIGIT_RE = re.compile(r"\d")
_MONTH_HINT_LOWER_RE = re.compile(rf"\b(?:{_MONTH_NAME_PATTERN})\b")
_MONTH_HINT_RE = re.compile(rf"\b(?:{_MONTH_NAME_PATTERN})\b", re.IGNORECASE)
_ISO_DATE_EXACT_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_MONEY_DECIMAL_EXACT_RE = re.compile(r"\d+\.\d{2}")


def _validated_iso_date(year: int, month: int, day: int) -> str | None:
    if not (1000 <= year <= 2999):
        return None
    try:
        parsed = _CalendarDate(year, month, day)
    except ValueError:
        return None
    return parsed.isoformat()


def _expand_two_digit_year(raw_year: str) -> int:
    if len(raw_year) == 4:
        return int(raw_year)
    yy = int(raw_year)
    return 2000 + yy if yy < 70 else 1900 + yy


def iter_canonical_date_matches(
    text: str,
    *,
    _ascii_lower: str | None = None,
) -> tuple[tuple[int, int, str], ...]:
    """Return non-overlapping (start, end, YYYY-MM-DD) date spans found in text."""
    source = text or ""
    if not source or not _HAS_DIGIT_RE.search(source):
        return ()
    has_dash = "-" in source
    has_slash = "/" in source
    if _ascii_lower is not None:
        month_source = _ascii_lower
        has_month = _MONTH_HINT_LOWER_RE.search(month_source) is not None
        use_lower_month = True
    elif source.isascii():
        month_source = source.lower()
        has_month = _MONTH_HINT_LOWER_RE.search(month_source) is not None
        use_lower_month = True
    else:
        month_source = source
        has_month = _MONTH_HINT_RE.search(source) is not None
        use_lower_month = False
    if not (has_dash or has_slash or has_month):
        return ()
    candidates: list[tuple[int, int, str]] = []
    if has_dash:
        src_len = len(source)
        for match in _DASH_DATE_RE.finditer(source):
            g1, g2, g3 = match.group(1), match.group(2), match.group(3)
            l1, l3 = len(g1), len(g3)
            if l1 == 4 and l3 <= 2:
                iso = _validated_iso_date(int(g1), int(g2), int(g3))
                if iso:
                    candidates.append((match.start(), match.end(), iso))
            elif l1 <= 2 and l3 == 4:
                end = match.end()
                if end < src_len and source[end] in "Tt":
                    continue
                first, second = int(g1), int(g2)
                if 1 <= first <= 12:
                    mo, day = first, second
                elif 13 <= first <= 31 and 1 <= second <= 12:
                    day, mo = first, second
                else:
                    continue
                iso = _validated_iso_date(int(g3), mo, day)
                if iso:
                    candidates.append((match.start(), end, iso))
    if has_slash:
        for match in _SLASH_ANY_DATE_RE.finditer(source):
            g1, g2, g3 = match.group(1), match.group(2), match.group(3)
            l1, l3 = len(g1), len(g3)
            if l1 == 4 and l3 <= 2:
                iso = _validated_iso_date(int(g1), int(g2), int(g3))
                if iso:
                    candidates.append((match.start(), match.end(), iso))
            elif l1 <= 2 and l3 in (2, 4):
                first, second = int(g1), int(g2)
                year = _expand_two_digit_year(g3)
                if 1 <= first <= 12:
                    mo, day = first, second
                elif 13 <= first <= 31 and 1 <= second <= 12:
                    day, mo = first, second
                else:
                    continue
                iso = _validated_iso_date(year, mo, day)
                if iso:
                    candidates.append((match.start(), match.end(), iso))
    if has_month:
        mdy_re = _MDY_LOWER_RE if use_lower_month else _MDY_RE
        dmy_re = _DMY_LOWER_RE if use_lower_month else _DMY_RE
        dmy_sep_re = _DMY_SEP_LOWER_RE if use_lower_month else _DMY_SEP_RE
        for match in mdy_re.finditer(month_source):
            mo = _MONTH_MAP.get(match.group(1) if use_lower_month else match.group(1).casefold())
            if mo:
                iso = _validated_iso_date(int(match.group(3)), mo, int(match.group(2)))
                if iso:
                    candidates.append((match.start(), match.end(), iso))
        for match in dmy_re.finditer(month_source):
            mo = _MONTH_MAP.get(match.group(2) if use_lower_month else match.group(2).casefold())
            if mo:
                iso = _validated_iso_date(int(match.group(3)), mo, int(match.group(1)))
                if iso:
                    candidates.append((match.start(), match.end(), iso))
        if has_dash or has_slash:
            for match in dmy_sep_re.finditer(month_source):
                mo = _MONTH_MAP.get(match.group(2) if use_lower_month else match.group(2).casefold())
                if mo:
                    iso = _validated_iso_date(
                        _expand_two_digit_year(match.group(3)), mo, int(match.group(1))
                    )
                    if iso:
                        candidates.append((match.start(), match.end(), iso))

    if not candidates:
        return ()
    if len(candidates) == 1:
        return (candidates[0],)
    candidates.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    selected: list[tuple[int, int, str]] = []
    last_end = -1
    for start, end, iso in candidates:
        if start < last_end:
            continue
        selected.append((start, end, iso))
        last_end = end
    return tuple(selected)


def _mask_spans(source: str, matches: tuple[tuple[int, int, str], ...]) -> str:
    if not matches:
        return source
    parts: list[str] = []
    pos = 0
    for start, end, _iso in matches:
        parts.append(source[pos:start])
        parts.append(" ")
        pos = end
    parts.append(source[pos:])
    return "".join(parts)


def strip_canonical_dates(text: str) -> str:
    """Replace recognized date spans with spaces while preserving non-date tokens."""
    source = text or ""
    matches = iter_canonical_date_matches(source)
    return _mask_spans(source, matches)


def extract_canonical_amounts(text: str, *, _ascii_lower: str | None = None) -> frozenset[str]:
    source = text or ""
    if not source:
        return frozenset()
    has_dollar = "$" in source
    has_comma = "," in source
    has_dot = "." in source
    lowered = _ascii_lower if _ascii_lower is not None else source.lower()
    has_usd = "usd" in lowered
    if not (has_dollar or has_comma or has_dot or has_usd):
        return frozenset()
    if not _HAS_DIGIT_RE.search(source):
        return frozenset()
    found: set[str] = set()
    if has_dollar or has_usd:
        for match in _MONEY_PREFIX_RE.finditer(source):
            whole, frac = match.group(1), match.group(2)
            whole_int = int(whole.replace(",", "")) if "," in whole else int(whole)
            cents = (int(frac) * 10 if len(frac) == 1 else int(frac)) if frac else 0
            found.add(f"{whole_int}.{cents:02d}")
    if has_comma:
        for match in _MONEY_COMMA_RE.finditer(source):
            whole, frac = match.group(1), match.group(2)
            whole_int = int(whole.replace(",", ""))
            if whole_int >= 1:
                cents = (int(frac) * 10 if len(frac) == 1 else int(frac)) if frac else 0
                found.add(f"{whole_int}.{cents:02d}")
    if has_dot:
        for match in _MONEY_PLAIN_DEC_RE.finditer(source):
            whole_int = int(match.group(1))
            if whole_int >= 1:
                found.add(f"{whole_int}.{int(match.group(2)):02d}")
    return frozenset(found)


def _extract_ids_from_masked(masked: str) -> frozenset[str]:
    found: set[str] = set()
    for raw in _ID_FAST_RE.findall(masked):
        if "-" in raw:
            if len(raw) < 4:
                continue
            compact = raw.replace("-", "")
            if compact.isalpha() or compact.isdigit():
                continue
            found.add(raw.lower())
        else:
            if raw.isalpha() or raw.isdigit():
                continue
            found.add(raw.lower())
    return frozenset(found)


def extract_canonical_ids(text: str) -> frozenset[str]:
    source = text or ""
    if not source or not _HAS_DIGIT_RE.search(source):
        return frozenset()
    no_ts = _ISO_TIMESTAMP_RE.sub(" ", source) if (":" in source and "-" in source) else source
    masked = strip_canonical_dates(no_ts)
    return _extract_ids_from_masked(masked)


def extract_canonical_dates(text: str) -> frozenset[str]:
    matches = iter_canonical_date_matches(text)
    if not matches:
        return frozenset()
    return frozenset(iso for _start, _end, iso in matches)


def extract_canonical_times(text: str) -> frozenset[str]:
    source = text or ""
    if not source or ":" not in source or not _COLON_CLOCK_HINT_RE.search(source):
        return frozenset()
    found: set[str] = set()
    for match in _CLOCK_RE.finditer(source):
        hh, mm = int(match.group(1)), int(match.group(2))
        ampm = match.group(3)
        if ampm:
            ampm_norm = ampm.replace(".", "").lower()
            if ampm_norm == "pm" and hh < 12:
                hh += 12
            elif ampm_norm == "am" and hh == 12:
                hh = 0
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            found.add(f"{hh:02d}:{mm:02d}")
    return frozenset(found)


def extract_canonical_anchors(
    text: str,
) -> tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[str]]:
    """Extract (amounts, ids, dates, times) in a single date-scan pass."""
    source = text or ""
    if not source or not _HAS_DIGIT_RE.search(source):
        return (frozenset(), frozenset(), frozenset(), frozenset())
    ascii_lower = source.lower() if source.isascii() else None
    amounts = extract_canonical_amounts(source, _ascii_lower=ascii_lower)
    times = extract_canonical_times(source)
    date_matches = iter_canonical_date_matches(source, _ascii_lower=ascii_lower)
    dates = frozenset(iso for _start, _end, iso in date_matches) if date_matches else frozenset()
    if ":" in source and "-" in source:
        no_ts = _ISO_TIMESTAMP_RE.sub(" ", source)
        masked = _mask_spans(source, date_matches) if no_ts == source else strip_canonical_dates(no_ts)
    else:
        masked = _mask_spans(source, date_matches)
    ids = _extract_ids_from_masked(masked)
    return amounts, ids, dates, times


def substantive_tokens(text: str) -> tuple[str, ...]:
    source = text or ""
    if not source:
        return ()
    folded = source.lower() if source.isascii() else source.casefold()
    return tuple(
        [tok for tok in _TOKEN_2PLUS_RE.findall(folded) if tok not in STOP_WORDS and not tok.isdigit()]
    )


def all_query_tokens(text: str) -> tuple[str, ...]:
    source = text or ""
    if not source:
        return ()
    folded = source.lower() if source.isascii() else source.casefold()
    return tuple(
        [tok for tok in _TOKEN_2PLUS_RE.findall(folded) if tok not in STOP_WORDS]
    )


def query_proper_nouns(query: str) -> frozenset[str]:
    """Identify capitalized non-initial tokens likely naming specific people, entities, or places."""
    if not query:
        return frozenset()
    found: set[str] = set()
    # Skip position 0 (sentence start), keep subsequent capitalized tokens not in stop/months.
    for match in _PROPER_TOKEN_RE.finditer(query):
        word = match.group(1)
        lowered = word.casefold()
        if lowered in STOP_WORDS or lowered in _MONTH_MAP:
            continue
        if match.start() == 0:
            continue
        # Skip right after sentence boundary punctuation (. ? ! :)
        prefix = query[: match.start()].rstrip()
        if prefix and prefix[-1] in ".?!:":
            continue
        found.add(lowered)
    return frozenset(found)


def has_searchable_content(clause: str) -> bool:
    return bool(
        all_query_tokens(clause)
        or extract_canonical_ids(clause)
        or extract_canonical_amounts(clause)
        or extract_canonical_dates(clause)
        or extract_canonical_times(clause)
    )


def is_meaningful_clause(clause: str) -> bool:
    return (
        len(substantive_tokens(clause)) >= 2
        or bool(
            extract_canonical_ids(clause)
            or extract_canonical_amounts(clause)
            or extract_canonical_dates(clause)
            or extract_canonical_times(clause)
        )
        or bool(query_proper_nouns(clause))
    )


def split_compound_clauses(cleaned: str) -> tuple[str, ...]:
    if not cleaned:
        return ()
    spans: list[tuple[int, int]] = []
    pos = 0
    for match in _CLAUSE_SPLIT_RE.finditer(cleaned):
        spans.append((pos, match.start()))
        pos = match.end()
    spans.append((pos, len(cleaned)))

    merged_spans: list[tuple[int, int]] = []
    parts: list[str] = []
    for start, end in spans:
        raw = cleaned[start:end]
        part = raw.strip(" ,;:-?.!")
        part = _LEADING_CONJUNCTION_RE.sub("", part).strip(" ,;:-?.!")
        if not part or not has_searchable_content(part):
            continue
        if (
            merged_spans
            and not is_meaningful_clause(part)
            and _ANAPHORIC_PRONOUN_RE.search(part)
        ):
            prev_start, _ = merged_spans[-1]
            combined = cleaned[prev_start:end].strip(" ,;:-?.!")
            combined = _LEADING_CONJUNCTION_RE.sub("", combined).strip(" ,;:-?.!")
            merged_spans[-1] = (prev_start, end)
            parts[-1] = combined
            continue
        merged_spans.append((start, end))
        parts.append(part)

    if len(parts) < 2:
        return ()
    meaningful_count = sum(1 for part in parts if is_meaningful_clause(part))
    if meaningful_count < 2:
        has_sentence_break = bool(re.search(r"[?;]\s*\S", cleaned))
        non_meaningful = [part for part in parts if not is_meaningful_clause(part)]
        if not (
            has_sentence_break
            and all(not _ANAPHORIC_PRONOUN_RE.search(part) for part in non_meaningful)
        ):
            return ()
    deduped: list[str] = []
    seen: set[str] = set()
    for part in parts:
        key = part.casefold()
        if key not in seen:
            seen.add(key)
            deduped.append(part)
    return tuple(deduped) if len(deduped) >= 2 else ()


def _money_fts_replacement(match: re.Match[str]) -> str:
    whole = (match.group(1) or match.group(3) or match.group(5) or "").replace(",", "")
    if match.group(1) is None:
        frac = match.group(4) if match.group(3) is not None else match.group(6)
        raw = whole + ("." + frac if frac else "")
        try:
            if Decimal(raw) < Decimal("1.00"):
                return match.group(0)
        except InvalidOperation:
            return match.group(0)
    return f" {whole} " if len(whole) >= 4 else " "


def fts_query_tokens(query: str) -> list[str]:
    text = _MONEY_RE.sub(_money_fts_replacement, query or "")
    text = _ISO_TIMESTAMP_RE.sub(" ", text)
    text = strip_canonical_dates(text)
    text = _CLOCK_RE.sub(" ", text)
    text = _ID_RE.sub(" ", text)
    toks = [
        tok
        for tok in _TOKEN_RE.findall(text.casefold())
        if len(tok) > 1 and tok not in STOP_WORDS
    ]
    for ident in sorted(extract_canonical_ids(query)):
        toks.append(f"id_{ident.replace('-', '_')}")
        toks.append(ident)
    for amt in sorted(extract_canonical_amounts(query)):
        toks.append(f"amt_{amt.replace('.', '_')}")
    for dt in sorted(extract_canonical_dates(query)):
        toks.append(f"dt_{dt.replace('-', '_')}")
    for tm in sorted(extract_canonical_times(query)):
        toks.append(f"tm_{tm.replace(':', '_')}")
    return list(dict.fromkeys(toks))[:24]


def decompose_query(
    query: str, *, max_subqueries: int = DEFAULT_MAX_SUBQUERIES
) -> tuple[tuple[str, str], ...]:
    """Deterministically break a complex question into bounded sub-queries (query, kind)."""
    cleaned = " ".join((query or "").split()).strip()
    if not cleaned:
        return ()
    budget = min(max(int(max_subqueries), 1), 6)
    clauses = split_compound_clauses(cleaned)
    if len(clauses) >= 2 and budget >= 2:
        return tuple((clause, "clause") for clause in clauses[:budget])

    subqueries: list[tuple[str, str]] = [(cleaned, "primary")]
    seen = {cleaned.casefold()}

    def _add(text: str, kind: str) -> None:
        norm = " ".join(text.split()).strip()
        if not norm or len(subqueries) >= budget:
            return
        key = norm.casefold()
        if key in seen or len(all_query_tokens(norm)) < 1:
            return
        seen.add(key)
        subqueries.append((norm, kind))

    # Sub-query for explicit exact anchors (IDs, dollar amounts, plus co-occurring dates) when buried inside a long question
    amounts = sorted(extract_canonical_amounts(cleaned))
    ids = sorted(extract_canonical_ids(cleaned))
    dates = sorted(extract_canonical_dates(cleaned))
    if (amounts or ids) and len(all_query_tokens(cleaned)) >= 5:
        anchor_parts = [*ids[:3], *(f"${a}" for a in amounts[:2]), *dates[:2]]
        _add(" ".join(anchor_parts), "exact_anchors")

    # If a comparative question names multiple evidence facets (e.g., emails, bank records, witness statements)
    if len(subqueries) < budget and re.search(
        r"\b(?:compare|contradict|impeach|reconcile|cross[- ]check|discrepancy)\b",
        cleaned,
        re.IGNORECASE,
    ):
        proper = sorted(query_proper_nouns(cleaned))
        if proper and len(proper) >= 2:
            _add(" ".join(proper[:4]), "entity_focus")

    return tuple(subqueries[:budget])


def short_excerpt(
    text: str,
    query: str,
    exact_targets: Sequence[str],
    limit: int = MAX_EXCERPT_SNIPPET_CHARS,
    *,
    query_terms: Sequence[str] | None = None,
) -> str:
    """Return a concise excerpt centered on the strongest exact key or query-term hit."""
    cleaned = " ".join((text or "").split()).strip()
    if len(cleaned) <= limit:
        return cleaned
    lowered = cleaned.casefold()
    hit_pos: int | None = None
    date_matches: tuple[tuple[int, int, str], ...] | None = None
    for target in exact_targets:
        if not target:
            continue
        if _ISO_DATE_EXACT_RE.fullmatch(target):
            if date_matches is None:
                date_matches = iter_canonical_date_matches(cleaned)
            for d_start, _d_end, d_iso in date_matches:
                if d_iso == target:
                    hit_pos = d_start
                    break
            if hit_pos is not None:
                break
        # Match raw or comma-formatted dollar amounts and exact IDs
        candidates = [target.casefold()]
        if _MONEY_DECIMAL_EXACT_RE.fullmatch(target):
            whole, frac = target.split(".")
            with_commas = f"{int(whole):,}"
            candidates.extend((
                f"${with_commas}.{frac}",
                f"{with_commas}.{frac}",
                f"${with_commas}",
            ))
            if int(whole) >= 1:
                candidates.extend((with_commas, whole))
        for cand in candidates:
            pos = lowered.find(cand)
            if pos >= 0:
                hit_pos = pos
                break
        if hit_pos is not None:
            break
    if hit_pos is None:
        q_terms = (
            query_terms
            if query_terms is not None
            else sorted(set(substantive_tokens(strip_canonical_dates(query))), key=lambda t: -len(t))
        )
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


def default_find_hint(
    passage_find_hint: str,
    passage_exact_ids: Iterable[str],
    passage_text: str,
    query: str,
    *,
    query_terms: Sequence[str] | None = None,
    query_dates: frozenset[str] | None = None,
) -> str:
    if passage_find_hint:
        return passage_find_hint
    q_lower = query.casefold()
    t_lower = passage_text.casefold()
    for ident in sorted(passage_exact_ids):
        if ident in q_lower and ident in t_lower:
            return ident
    terms = (
        query_terms
        if query_terms is not None
        else sorted(set(substantive_tokens(strip_canonical_dates(query))), key=lambda t: -len(t))
    )
    for term in terms:
        if term in t_lower:
            return term
    q_dates = query_dates if query_dates is not None else extract_canonical_dates(query)
    if q_dates:
        for d_start, d_end, d_iso in iter_canonical_date_matches(passage_text):
            if d_iso in q_dates:
                return passage_text[d_start:d_end]
    return ""
