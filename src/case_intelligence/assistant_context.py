"""Per-investigation receipts, observed coverage and lossless compaction keys.

The provider can suggest a new tool call. It cannot edit this ledger. Every
view is rebuilt from runtime references and verifier-approved calculations.
"""
from __future__ import annotations

from hashlib import sha256
import json
import re
from typing import Mapping, Sequence

from .case_assistant_calculations import AssistantAccessError
from .case_assistant_verification import index_inspected_refs, is_directive, resolve_inspected_ref


def _hash(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _ref_key(ref):
    return ref.document_id, ref.location, ref.source_version_id


def _calculations(receipts, refs):
    by_key, by_location = index_inspected_refs(refs)
    positions = {_ref_key(ref): i for i, ref in enumerate(refs)}
    rows = {}
    for rid, receipt in receipts.items():
        sources, parents, inputs = set(), [], []
        for item in receipt.inputs:
            indices = set()
            if item.receipt_id:
                parents.append(item.receipt_id)
                indices.update(rows[item.receipt_id]["source_indices"])
            for ref in item.source_refs:
                verified = resolve_inspected_ref(by_key, by_location, *_ref_key(ref))
                if verified is None:
                    raise AssistantAccessError("A calculation lost its inspected source.")
                indices.add(positions[_ref_key(verified)])
            sources.update(indices)
            inputs.append([item.value, item.receipt_id, sorted(indices)])
        rows[rid] = dict(operation=receipt.operation, result=receipt.result, unit=receipt.unit,
                         precision=receipt.precision, prior_receipts=parents, source_indices=sorted(sources),
                         input_count=len(inputs), inputs_sha256=_hash(inputs))
    return rows


class InvestigationContext:
    """Transient server state. A receipt never grants authority to read a document."""

    def __init__(self, runtime):
        self.runtime = runtime
        self.scope = runtime.matter_id, runtime.actor_id, runtime.allowed_document_ids
        self.checks = []
        self.gaps = {}
        self.unavailable = {}
        self.unavailable_count = 0
        self.visual = {}
        self.texts = {}

    def authorize(self):
        rt = self.runtime
        if (self.scope != (rt.matter_id, rt.actor_id, rt.allowed_document_ids)
                or not rt.backend.authorize(rt.matter_id, rt.actor_id)):
            raise AssistantAccessError("Matter access or investigation scope changed.")

    def record(self, tool, data):
        """Keep each scope window separate. Overlap cannot inflate a reviewed count."""
        allowed = self.scope[2]
        observed = {}
        for key in ("total", "count", "total_matches", "offset", "limit", "next_offset",
                    "next_char_offset", "has_more", "truncated", "total_pages", "omitted",
                    "scoped_coverage_incomplete", "upstream_not_shown", "upstream_omitted",
                    "unavailable_count", "excluded_unavailable_count", "missing_reference_count"):
            if key in data and type(data[key]) in (int, bool, type(None)):
                observed[key] = data[key]
        step = len(self.checks) + 1
        failed = "error" in data
        self.checks.append(dict(step=step, tool=tool if not failed else "failed check", ok=not failed, **observed))
        if failed:
            self.gaps[f"Step {step} failed. No result was accepted."] = None
        for row in data.get("unavailable_sources") or ():
            key = row.get("document_id")
            if not key or (allowed is not None and key not in allowed):
                raise AssistantAccessError("Unavailable source outside the investigation scope.")
            self.unavailable[key] = dict(row)
        self.unavailable_count = max(self.unavailable_count, len(self.unavailable),
                                     observed.get("unavailable_count") or 0,
                                     observed.get("excluded_unavailable_count") or 0)
        for key in ("gaps", "coverage_gaps"):
            for gap in data.get(key) or ():
                if isinstance(gap, str) and gap.strip() and not is_directive(gap):
                    self.gaps[gap] = None
                else:
                    self.gaps[f"Step {step} has a coverage warning. Reopen the saved tool result."] = None

    def snapshot(self, refs, receipts, *, proof=None, exhausted=False):
        self.authorize()
        inspected = []
        allowed = self.scope[2]
        for ref in refs:
            if allowed is not None and ref.document_id not in allowed:
                raise AssistantAccessError("Inspected source outside the authorized selection.")
            key = _ref_key(ref)
            text = self.texts.get(key, "")
            view = sha256(text.encode()).hexdigest()
            image = self.visual.get(key)
            digest = ref.excerpt_digest if re.fullmatch("[a-f0-9]{64}", ref.excerpt_digest or "") else ""
            inspected.append(dict(document_id=ref.document_id, source_name=ref.source_name,
                                  source_version_id=ref.source_version_id, location=ref.location,
                                  sha256=image or digest or view, view_sha256=view,
                                  digest_basis="image" if image else "unit" if digest else "observed text"))
        gaps = dict(self.gaps)
        if self.unavailable_count:
            gaps[f"{self.unavailable_count} unavailable source(s) recorded during investigation."] = None
        if exhausted:
            gaps["Investigation turn budget reached."] = None
        for gap in (*self.runtime.ledger_gaps, *(proof or {}).get("gaps", ())):
            if not is_directive(gap):
                gaps[gap] = None
        coverage = dict(unavailable=self.unavailable_count, unavailable_ids=sorted(self.unavailable),
                        inspected=len(inspected), checks=list(self.checks), restricted=allowed is not None)
        state = dict(schema="investigation-v1", inspected=inspected, coverage=coverage,
                     verified_receipts=_calculations(receipts, refs), gaps=list(gaps))
        if proof:
            state["proof_root_sha256"] = proof["root_sha256"]
        state["sha256"] = _hash(state)
        return state


_COMPACT_SCALAR_KEYS = (
    "document_id", "source_name", "bates", "found", "entity_id",
    "total", "count", "omitted", "has_more", "missing_reference_count", "unavailable_count",
    "scoped_coverage_incomplete", "upstream_not_shown", "upstream_omitted", "excluded_unavailable_count",
)


def _compact_tool_payload(tool_name: str, raw_content: str) -> str:
    """Deterministically summarize an older tool response while preserving identifiers and receipts."""
    try:
        parsed = json.loads(raw_content)
    except (json.JSONDecodeError, TypeError):
        return json.dumps({"compacted": True, "tool": tool_name, "preview": raw_content[:240]}, ensure_ascii=False)
    if not isinstance(parsed, Mapping):
        return json.dumps({"compacted": True, "tool": tool_name, "preview": str(parsed)[:240]}, ensure_ascii=False)
    stub: dict[str, object] = {"compacted": True, "tool": tool_name}
    for key in _COMPACT_SCALAR_KEYS:
        if key in parsed and isinstance(parsed[key], (str, int, float, bool)):
            stub[key] = parsed[key]
    calc = parsed.get("calculation")
    if isinstance(calc, Mapping):
        stub["calculation"] = {
            k: calc[k] for k in ("receipt_id", "operation", "expression", "result", "unit") if k in calc
        }
    elif "receipt_id" in parsed:
        for k in ("receipt_id", "operation", "expression", "result", "unit"):
            if k in parsed and isinstance(parsed[k], (str, int, float)):
                stub[k] = parsed[k]
    groups = parsed.get("groups")
    if isinstance(groups, Sequence) and not isinstance(groups, (str, bytes)):
        compact_groups: list[dict[str, object]] = []
        for grp in groups:
            if not isinstance(grp, Mapping):
                continue
            g_entry: dict[str, object] = {}
            for gk in ("group", "key", "label", "count"):
                if gk in grp and isinstance(grp[gk], (str, int, float)):
                    g_entry[gk] = grp[gk]
            g_calc = grp.get("calculation")
            if isinstance(g_calc, Mapping):
                g_entry["calculation"] = {
                    k: g_calc[k] for k in ("receipt_id", "operation", "result", "unit") if k in g_calc
                }
            if g_entry:
                compact_groups.append(g_entry)
        if compact_groups:
            stub["groups"] = compact_groups
    refs: list[dict[str, object]] = []
    for bucket in ("source_refs", "hits", "pages", "sources"):
        items = parsed.get(bucket)
        if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
            continue
        for item in items:
            if not isinstance(item, Mapping):
                break
            entry = {
                k: item[k]
                for k in ("document_id", "source_name", "location", "source_version_id")
                if item.get(k)
            }
            if entry:
                refs.append(entry)
    if refs:
        stub["refs"] = refs
    return json.dumps(stub, ensure_ascii=False)


def _compact_tool_messages(
    messages: Sequence[Mapping[str, object]], *,
    keep_recent_tool_turns: int = 4, char_budget: int = 120_000, state=None,
) -> list[dict[str, object]]:
    """Compact older role='tool' messages when total message volume exceeds char_budget."""
    total_chars = sum(len(str(m.get("content") or "")) for m in messages)
    if total_chars <= char_budget:
        return [dict(m) for m in messages]
    tool_indices = [i for i, m in enumerate(messages) if str(m.get("role") or "") == "tool"]
    keep_set = set(tool_indices[-max(0, int(keep_recent_tool_turns)) :]) if keep_recent_tool_turns > 0 else set()
    if keep_set:
        # A provider may issue a batch of calls. Preserve the entire batch
        # containing the oldest retained tool response, including page bodies.
        first = min(keep_set)
        start = first
        while start > 0 and messages[start - 1].get("role") == "tool":
            start -= 1
        if start > 0 and messages[start - 1].get("tool_calls"):
            keep_set.update(range(start, first))
    out: list[dict[str, object]] = []
    for idx, msg in enumerate(messages):
        copied = dict(msg)
        if str(copied.get("role") or "") == "tool" and idx not in keep_set:
            copied.pop("_image_attachment", None)
            copied["content"] = _compact_tool_payload(str(copied.get("name") or ""), str(copied.get("content") or ""))
        out.append(copied)
    if state is not None and tool_indices:
        # A tool result is data. Never promote labels to system instructions.
        latest = out[tool_indices[-1]]
        payload = json.loads(latest["content"])
        payload["working_state"] = state()
        latest["content"] = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return out
