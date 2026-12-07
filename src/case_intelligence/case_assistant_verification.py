"""Sanitized verification diagnostics, canonical reference matching, and lossless date/time grounding."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import logging
import re
from types import MappingProxyType
from typing import Mapping, Sequence, TypeVar

_LOGGER = logging.getLogger("case_intelligence.case_assistant")

VERIFIER_OMISSION_REASONS: tuple[str, ...] = (
    "invalid_finding_shape",
    "unresolved_source_ref",
    "missing_or_ungrounded_receipt",
    "unsupported_numeric_token",
    "unbacked_answerable_claim",
    "unverified_abstention_summary",
)
RECEIPT_DROP_REASONS: tuple[str, ...] = (
    "empty_inputs",
    "unresolved_source_ref",
    "ungrounded_input_value",
)
WORKBENCH_OMISSION_REASONS: tuple[str, ...] = (
    "unresolved_citation_projection",
    "empty_citation_projection",
)
WORKBENCH_RECEIPT_DROP_REASONS: tuple[str, ...] = (
    "unresolved_premise_projection",
)

NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(?:-\s*[$€£]?(?:\d[\d,.]*|\.\d+)(?:[eE][+-]?\d+)?|(?:\d[\d,./:-]*|\.\d+)(?:[eE][+-]?\d+)?)\b"
)
_ACCOUNTING_NEG_RE = re.compile(
    r"\(\s*(?:[$€£]\s*(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*\.\d{2}))\s*\)"
)
_ISO_DT_PARTS_RE = re.compile(
    r"(?<![A-Za-z0-9_])(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2})?)(?:Z|[+-]\d{2}:?\d{2})?(?![A-Za-z0-9_])"
)
_DASH_RE = re.compile(r"\s*[\u2010-\u2015\u2212-]\s*")
_MONTH_MAP: Mapping[str, int] = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}
_MONTH_ALT = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)
_ISO_DATE_RE = re.compile(r"(?<![A-Za-z0-9_])(\d{4})-(\d{2})-(\d{2})(?=$|[^A-Za-z0-9_]|T\d{2}:)")
_MDY_DATE_RE = re.compile(
    rf"\b({_MONTH_ALT})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b",
    re.IGNORECASE,
)
_DMY_DATE_RE = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_ALT})\.?,?\s+(\d{{4}})\b",
    re.IGNORECASE,
)
_HMS_TIME_RE = re.compile(r"(?:(?<![A-Za-z0-9_:])|(?<=\dT))([01]?\d|2[0-3]):([0-5]\d):([0-5]\d)(?![0-9:])")
_HM_TIME_RE = re.compile(r"(?:(?<![A-Za-z0-9_:])|(?<=\dT))([01]?\d|2[0-3]):([0-5]\d)(?![0-9:])")

_RefT = TypeVar("_RefT")


def new_reason_counts(reasons: Sequence[str]) -> dict[str, int]:
    return {reason: 0 for reason in reasons}


def freeze_reason_counts(counts: Mapping[str, int], reasons: Sequence[str]) -> Mapping[str, int]:
    return MappingProxyType({reason: int(counts.get(reason, 0)) for reason in reasons})


def _format_nonzero_reasons(counts: Mapping[str, int], reasons: Sequence[str]) -> str:
    parts = [f"{reason}={int(counts.get(reason, 0))}" for reason in reasons if int(counts.get(reason, 0)) > 0]
    return ",".join(parts) if parts else "none"


def log_verifier_diagnostics(
    omitted_by_reason: Mapping[str, int],
    receipts_dropped_by_reason: Mapping[str, int],
) -> None:
    """Log sanitized verifier drop counts only (never source text, prompts, numbers, or model output)."""
    omitted_total = sum(int(v) for v in omitted_by_reason.values())
    dropped_total = sum(int(v) for v in receipts_dropped_by_reason.values())
    if omitted_total <= 0 and dropped_total <= 0:
        return
    _LOGGER.warning(
        "Case Assistant verification drops: omitted_findings=%d (%s) dropped_receipts=%d (%s)",
        omitted_total,
        _format_nonzero_reasons(omitted_by_reason, VERIFIER_OMISSION_REASONS),
        dropped_total,
        _format_nonzero_reasons(receipts_dropped_by_reason, RECEIPT_DROP_REASONS),
    )


def log_workbench_diagnostics(
    omitted_by_reason: Mapping[str, int],
    receipts_dropped_by_reason: Mapping[str, int],
) -> None:
    """Log sanitized Workbench citation-projection drop counts only."""
    omitted_total = sum(int(v) for v in omitted_by_reason.values())
    dropped_total = sum(int(v) for v in receipts_dropped_by_reason.values())
    if omitted_total <= 0 and dropped_total <= 0:
        return
    _LOGGER.warning(
        "Case Assistant workbench projection drops: omitted_findings=%d (%s) dropped_receipts=%d (%s)",
        omitted_total,
        _format_nonzero_reasons(omitted_by_reason, WORKBENCH_OMISSION_REASONS),
        dropped_total,
        _format_nonzero_reasons(receipts_dropped_by_reason, WORKBENCH_RECEIPT_DROP_REASONS),
    )


def build_verification_diagnostics_payload(
    *,
    verifier_omitted_findings: int,
    verifier_omitted_by_reason: Mapping[str, int],
    verifier_receipts_dropped_by_reason: Mapping[str, int],
    workbench_omitted_findings: int,
    workbench_omitted_by_reason: Mapping[str, int],
    workbench_receipts_dropped_by_reason: Mapping[str, int],
) -> dict[str, object]:
    """Return split, content-free diagnostics distinguishing core verifier drops from Workbench projection drops."""
    v_reasons = {r: int(verifier_omitted_by_reason.get(r, 0)) for r in VERIFIER_OMISSION_REASONS}
    vr_reasons = {r: int(verifier_receipts_dropped_by_reason.get(r, 0)) for r in RECEIPT_DROP_REASONS}
    w_reasons = {r: int(workbench_omitted_by_reason.get(r, 0)) for r in WORKBENCH_OMISSION_REASONS}
    wr_reasons = {r: int(workbench_receipts_dropped_by_reason.get(r, 0)) for r in WORKBENCH_RECEIPT_DROP_REASONS}
    return {
        "verifier_omitted_findings": int(verifier_omitted_findings),
        "verifier_omitted_by_reason": v_reasons,
        "verifier_receipts_dropped": sum(vr_reasons.values()),
        "verifier_receipts_dropped_by_reason": vr_reasons,
        "workbench_omitted_findings": int(workbench_omitted_findings),
        "workbench_omitted_by_reason": w_reasons,
        "workbench_receipts_dropped": sum(wr_reasons.values()),
        "workbench_receipts_dropped_by_reason": wr_reasons,
    }


def source_ref_dict(
    document_id: str,
    source_name: str,
    location: str,
    source_version_id: str = "",
) -> dict[str, str]:
    """Build a canonical, copyable source reference dictionary for tool responses."""
    return {
        "document_id": document_id,
        "source_name": source_name,
        "location": location,
        "source_version_id": source_version_id,
    }


def normalize_location_dashes(location: str) -> str:
    """Normalize Unicode dash variants (e.g. en-dash '–' vs ASCII '-') for secondary exact-doc lookup."""
    return _DASH_RE.sub("-", " ".join(location.split()).strip())


def index_inspected_refs(
    refs: Sequence[_RefT],
) -> tuple[dict[tuple[str, str, str], _RefT], dict[tuple[str, str], list[_RefT]]]:
    by_vkey: dict[tuple[str, str, str], _RefT] = {}
    by_doc_loc: dict[tuple[str, str], list[_RefT]] = {}
    for ref in refs:
        doc_id = str(getattr(ref, "document_id", ""))
        loc = str(getattr(ref, "location", ""))
        ver = str(getattr(ref, "source_version_id", ""))
        vkey = (doc_id, loc, ver)
        if vkey not in by_vkey:
            by_vkey[vkey] = ref
            by_doc_loc.setdefault((doc_id, loc), []).append(ref)
    return by_vkey, by_doc_loc


def resolve_inspected_ref(
    by_vkey: Mapping[tuple[str, str, str], _RefT],
    by_doc_loc: Mapping[tuple[str, str], Sequence[_RefT]],
    doc_id: str,
    location: str,
    version_id: str = "",
) -> _RefT | None:
    """Resolve a reference strictly against inspected spans, allowing unambiguous dash normalization only."""
    if not doc_id or not location:
        return None
    if version_id:
        exact = by_vkey.get((doc_id, location, version_id))
        if exact is not None:
            return exact
        target_norm = normalize_location_dashes(location)
        norm_matches = [
            ref
            for (d, loc, ver), ref in by_vkey.items()
            if d == doc_id and ver == version_id and normalize_location_dashes(loc) == target_norm
        ]
        return norm_matches[0] if len(norm_matches) == 1 else None
    matches = by_doc_loc.get((doc_id, location), ())
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        return None
    target_norm = normalize_location_dashes(location)
    norm_matches = [
        ref
        for (d, loc), refs in by_doc_loc.items()
        if d == doc_id and normalize_location_dashes(loc) == target_norm
        for ref in refs
    ]
    return norm_matches[0] if len(norm_matches) == 1 else None


SOURCE_REF_ITEM_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["document_id", "source_name", "location"],
    "properties": {
        "document_id": {"type": "string", "minLength": 1, "maxLength": 128},
        "source_name": {"type": "string", "minLength": 1, "maxLength": 256},
        "location": {"type": "string", "minLength": 1, "maxLength": 200},
        "source_version_id": {"type": "string", "maxLength": 128},
        "excerpt_digest": {"type": "string", "maxLength": 128},
    },
}


def inspected_locations_for_doc(refs: Sequence[_RefT], doc_id: str, *, limit: int = 5) -> list[str]:
    """Return unique inspected location labels for one document_id (metadata only, never source text)."""
    locs: list[str] = []
    for ref in refs:
        if str(getattr(ref, "document_id", "")) == doc_id:
            loc = str(getattr(ref, "location", ""))
            if loc and loc not in locs:
                locs.append(loc)
                if len(locs) >= limit:
                    break
    return locs


def resolve_calc_source_refs(
    inspected_refs: Sequence[_RefT],
    refs: Sequence[_RefT],
) -> tuple[tuple[_RefT, ...], str]:
    """Resolve calculation input source_refs strictly against inspected spans; return (canonical_refs, error)."""
    if not refs:
        return (), ""
    by_vkey, by_doc_loc = index_inspected_refs(inspected_refs)
    canonical: list[_RefT] = []
    for ref in refs:
        doc_id = str(getattr(ref, "document_id", "")).strip()
        loc = str(getattr(ref, "location", "")).strip()
        ver = str(getattr(ref, "source_version_id", "")).strip()
        resolved = resolve_inspected_ref(by_vkey, by_doc_loc, doc_id, loc, ver)
        if resolved is None:
            avail = inspected_locations_for_doc(inspected_refs, doc_id)
            if avail:
                hint = ", ".join(repr(item) for item in avail)
                return (), (
                    f"Source reference location {loc!r} for document_id {doc_id!r} did not match an inspected span. "
                    f"Copy an exact inspected location ({hint}) from read_source, query_table, or search_discovery."
                )
            return (), (
                f"Source reference for document_id {doc_id!r} has not been inspected yet. "
                "Call read_source, query_table, or search_discovery first and copy its exact source_ref."
            )
        canonical.append(resolved)
    return tuple(canonical), ""


def norm_num(token: str) -> str:
    clean = (
        re.sub(r"\s+", "", token)
        .replace("$", "")
        .replace("€", "")
        .replace("£", "")
        .replace("%", "")
        .replace(",", "")
        .rstrip(".:/-")
    )
    if clean.startswith("(") and clean.endswith(")") and len(clean) > 2:
        inner = clean[1:-1]
        if inner and not inner.startswith("-"):
            clean = f"-{inner}"
    try:
        value = Decimal(clean)
        if value.is_finite():
            if value == 0:
                return "0"
            if abs(value.adjusted()) > 24:
                return clean.casefold()
            text = format(value.normalize(), "f")
            return text.rstrip("0").rstrip(".") if "." in text else text
    except InvalidOperation:
        pass
    return clean.casefold()


def extract_nums(text: str) -> set[str]:
    nums = {norm_num(m.group()) for m in NUMBER_RE.finditer(text)}
    for m in _ACCOUNTING_NEG_RE.finditer(text):
        raw_inner = m.group(1) or m.group(2)
        if raw_inner:
            nums.add(norm_num(f"-{raw_inner}"))
    for m in _ISO_DT_PARTS_RE.finditer(text):
        nums.add(norm_num(m.group(1)))
        nums.add(norm_num(m.group(2)))
    return nums


def _valid_date(year: int, month: int, day: int) -> tuple[int, int, int] | None:
    try:
        parsed = date(year, month, day)
    except ValueError:
        return None
    return (parsed.year, parsed.month, parsed.day)


def _iter_calendar_date_spans(text: str) -> list[tuple[int, int, tuple[int, int, int]]]:
    spans: list[tuple[int, int, tuple[int, int, int]]] = []
    for m in _ISO_DATE_RE.finditer(text):
        d = _valid_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d is not None:
            spans.append((m.start(), m.end(), d))
    for m in _MDY_DATE_RE.finditer(text):
        month = _MONTH_MAP.get(m.group(1).casefold())
        if month is not None:
            d = _valid_date(int(m.group(3)), month, int(m.group(2)))
            if d is not None:
                spans.append((m.start(), m.end(), d))
    for m in _DMY_DATE_RE.finditer(text):
        month = _MONTH_MAP.get(m.group(2).casefold())
        if month is not None:
            d = _valid_date(int(m.group(3)), month, int(m.group(1)))
            if d is not None:
                spans.append((m.start(), m.end(), d))
    return spans


def extract_calendar_dates(text: str) -> set[tuple[int, int, int]]:
    return {d for _, _, d in _iter_calendar_date_spans(text)}


def extract_hms_to_hm(text: str) -> set[str]:
    times: set[str] = set()
    for m in _HMS_TIME_RE.finditer(text):
        hour = int(m.group(1))
        minute = m.group(2)
        times.add(f"{hour:02d}:{minute}")
        times.add(f"{hour}:{minute}")
    return times


def date_input_grounded(value: str, source_texts: Sequence[str]) -> bool:
    """Return True only when value is a single validated calendar date present in source_texts."""
    stripped = str(value or "").strip()
    if not stripped:
        return False
    spans = _iter_calendar_date_spans(stripped)
    if len(spans) != 1 or spans[0][0] != 0 or spans[0][1] != len(stripped):
        return False
    target_date = spans[0][2]
    return any(target_date in extract_calendar_dates(src) for src in source_texts)


_CLOCK_OR_MEDIA_RE = re.compile(r"^(\d{1,3}):([0-5]\d)(?::([0-5]\d))?(?:\.\d+)?$")


def _time_variants(hour_or_min: int, second_or_min: str, third: str | None) -> set[str]:
    if third is not None:
        variants = {
            f"{hour_or_min:02d}:{second_or_min}:{third}",
            f"{hour_or_min}:{second_or_min}:{third}",
        }
        if third == "00":
            variants.add(f"{hour_or_min:02d}:{second_or_min}")
            variants.add(f"{hour_or_min}:{second_or_min}")
        return variants
    return {
        f"{hour_or_min:02d}:{second_or_min}",
        f"{hour_or_min}:{second_or_min}",
        f"{hour_or_min:02d}:{second_or_min}:00",
        f"{hour_or_min}:{second_or_min}:00",
    }


def time_input_grounded(value: str, source_texts: Sequence[str]) -> bool:
    """Return True when value is an HH:MM:SS/MM:SS timestamp or ISO-8601 datetime present in source_texts."""
    stripped = str(value or "").strip()
    if not stripped:
        return False
    clock_match = _CLOCK_OR_MEDIA_RE.fullmatch(stripped)
    if clock_match:
        a = int(clock_match.group(1))
        b = clock_match.group(2)
        c = clock_match.group(3)
        variants = _time_variants(a, b, c)
        variants.add(stripped.casefold())
        for src in source_texts:
            src_nums = extract_nums(src)
            if variants.intersection(src_nums) or variants.intersection(extract_hms_to_hm(src)):
                return True
        return False
    try:
        iso_dt = datetime.fromisoformat(stripped)
    except ValueError:
        return False
    if len(stripped) <= 10:
        return False
    target_date = (iso_dt.year, iso_dt.month, iso_dt.day)
    t_variants = _time_variants(iso_dt.hour, f"{iso_dt.minute:02d}", f"{iso_dt.second:02d}")
    for src in source_texts:
        if target_date not in extract_calendar_dates(src):
            continue
        src_nums = extract_nums(src)
        if t_variants.intersection(src_nums) or t_variants.intersection(extract_hms_to_hm(src)):
            return True
    return False


def text_numbers_grounded(
    text: str,
    allowed_nums: set[str],
    source_texts: Sequence[str],
    *,
    extra_date_texts: Sequence[str] = (),
) -> bool:
    """Verify every numeric token in text against allowed_nums, with exact calendar-date and HH:MM:SS->HH:MM matching."""
    if extract_nums(text).issubset(allowed_nums):
        return True
    source_dates: set[tuple[int, int, int]] = set()
    source_hm_times: set[str] = set()
    for src in source_texts:
        source_dates.update(extract_calendar_dates(src))
        source_hm_times.update(extract_hms_to_hm(src))
    for extra in extra_date_texts:
        source_dates.update(extract_calendar_dates(extra))
        source_hm_times.update(extract_hms_to_hm(extra))

    mask_spans: list[tuple[int, int]] = []
    if source_dates:
        for start, end, parsed_date in _iter_calendar_date_spans(text):
            if parsed_date in source_dates:
                mask_spans.append((start, end))
    if source_hm_times:
        for m in _HM_TIME_RE.finditer(text):
            token = f"{int(m.group(1)):02d}:{m.group(2)}"
            if token in source_hm_times or m.group(0) in source_hm_times:
                mask_spans.append((m.start(), m.end()))
    if not mask_spans:
        return False

    mask_spans.sort()
    parts: list[str] = []
    cursor = 0
    for start, end in mask_spans:
        if start < cursor:
            end = max(end, cursor)
            cursor = end
            continue
        parts.append(text[cursor:start])
        parts.append(" ")
        cursor = end
    parts.append(text[cursor:])
    scrubbed = "".join(parts)
    return extract_nums(scrubbed).issubset(allowed_nums)


def needs_citation_schema_repair(parsed: Mapping[str, object]) -> bool:
    """Return True when a model JSON draft contains findings with structurally unusable citations."""
    raw_findings = parsed.get("findings")
    if not isinstance(raw_findings, list) or not raw_findings:
        return False
    for item in raw_findings:
        if not isinstance(item, Mapping):
            return True
        cites = item.get("citations")
        if not isinstance(cites, list) or not cites:
            continue
        for cite in cites:
            if not isinstance(cite, Mapping):
                return True
            doc_id = str(cite.get("document_id", "")).strip()
            location = str(cite.get("location", "")).strip()
            if not doc_id or not location:
                return True
    return False
