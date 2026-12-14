"""Admission of portable proofs under the workbench's live matter and source authority."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, replace
import hashlib
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
import threading

from fastapi import Request

from .case_assistant_calculations import AssistantAccessError, SourceRef
from .proof_bundle import (
    ProofBundle, SCHEMA, canonical, coverage_gaps, coverage_manifest, proof_root, receipt_unit, unpack_proof, verify_proof_bundle,
)
from .native_pdf import extract_pdf_pages
from .production_proof import check_active_volume, required_originals
from .source_locations import SourceScanItem
from .visual_evidence import VisualEvidenceUnavailable, render_cited_page, supports_visual_render

_LOG = logging.getLogger(__name__)
_PROOF_CACHE_MAX = 256
_PROOF_CACHE_LOCK = threading.Lock()


@dataclass(frozen=True, slots=True)
class _VerifiedProofEntry:
    selected_ids: frozenset[str]
    expected_inventory_canonical: bytes
    bound_ids: frozenset[str]
    span_checks: tuple[tuple[str, str, str], ...]
    has_reference_audit: bool
    proof: Mapping[str, object] | None = None


_VERIFIED_PROOFS: OrderedDict[tuple[str, str, str], _VerifiedProofEntry] = OrderedDict()


def _cache_get(key: tuple[str, str, str]) -> _VerifiedProofEntry | None:
    with _PROOF_CACHE_LOCK:
        entry = _VERIFIED_PROOFS.get(key)
        if entry is not None:
            _VERIFIED_PROOFS.move_to_end(key)
        return entry


def _cache_put(key: tuple[str, str, str], entry: _VerifiedProofEntry) -> None:
    with _PROOF_CACHE_LOCK:
        _VERIFIED_PROOFS[key] = entry
        _VERIFIED_PROOFS.move_to_end(key)
        while len(_VERIFIED_PROOFS) > _PROOF_CACHE_MAX:
            _VERIFIED_PROOFS.popitem(last=False)


def _cache_evict(key: tuple[str, str, str]) -> None:
    with _PROOF_CACHE_LOCK:
        _VERIFIED_PROOFS.pop(key, None)


def _units(doc):
    if doc.media_type == "application/pdf":
        return doc.page_count
    if doc.units_file:
        return sum(1 for _ in doc.iter_parsed_units())
    return len(doc.units)


def _inventory_row(d) -> dict:
    return dict(
        document_id=d.document_id, source_name=d.display_name, source_version_id=d.version_id,
        original_sha256=d.digest, status=d.state, units=_units(d),
        media_type=d.media_type, page_count=d.page_count, relative_path=d.relative_path,
    )


def inventory_for(store, scope):
    return [
        _inventory_row(d)
        for d in sorted(store.documents.values(), key=lambda doc: doc.document_id)
        if scope is None or d.document_id in scope
    ]


def _scoped_inventory(store, scope: frozenset[str], row_cache: dict[str, dict | None]) -> list[dict]:
    rows = []
    for doc_id in sorted(scope):
        if doc_id not in row_cache:
            try:
                row_cache[doc_id] = _inventory_row(store.get(doc_id))
            except KeyError:
                row_cache[doc_id] = None
        row = row_cache[doc_id]
        if row is not None:
            rows.append(row)
    return rows


def _original(bench, store, doc, scratch):
    if doc.origin == "registered":
        item = SourceScanItem(doc.relative_path, Path(doc.relative_path).name, doc.media_type,
                              doc.size, doc.stable_device, doc.stable_inode, doc.stable_mtime_ns)
        path = scratch / doc.document_id
        path.mkdir()
        return bench.source_registry.stage(doc.source_location_id, item, path).path
    return store.source_path(doc.document_id, verify_digest=True)


def _file_digest(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Invalid original file.")
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _resolve_original(bench, store, doc_id: str, scratch_holder: list[TemporaryDirectory | None],
                      originals_cache: dict[str, Path]) -> Path:
    cached = originals_cache.get(doc_id)
    if cached is not None:
        return cached
    doc = store.get(doc_id)
    if doc.origin == "registered":
        if scratch_holder[0] is None:
            scratch_holder[0] = TemporaryDirectory(prefix="ci-replay-")
        path = _original(bench, store, doc, Path(scratch_holder[0].name))
        if _file_digest(path) != doc.digest:
            raise ValueError("Registered original changed.")
    else:
        path = store.source_path(doc_id, verify_digest=True)
    originals_cache[doc_id] = path
    return path


def _has_native_pdf_page_text(original: Path, page_number: int, cache: dict[Path, set[int]]) -> bool:
    pages = cache.get(original)
    if pages is None:
        pages = {page.page_number for page in extract_pdf_pages(original) if page.text.strip()}
        cache[original] = pages
    return page_number in pages


def _span(bench, matter, store, doc, wc, *, original: Path | None = None,
          native_pdf_pages: dict[Path, set[int]] | None = None):
    data = dict(document_id=wc.document_id, source_version_id=wc.source_version_id,
                original_sha256=doc.digest, source_name=wc.source_name, location=wc.location,
                unit_number=wc.unit_number, line_start=wc.line_start, line_end=wc.line_end,
                chunk_id=wc.chunk_id, evidence_kind=wc.evidence_kind, support_token=wc.support_token,
                excerpt=wc.excerpt, excerpt_digest=hashlib.sha256(wc.excerpt.encode()).hexdigest())
    if supports_visual_render(doc.media_type) and not wc.chunk_id.startswith("img-p"):
        try:
            page = render_cited_page(bench, matter, store, doc, page=wc.unit_number, excerpt=wc.excerpt)
        except VisualEvidenceUnavailable:
            return data
        if page.bbox:
            if (
                page.bbox_basis == "ocr"
                and doc.media_type == "application/pdf"
                and original is not None
                and native_pdf_pages is not None
                and _has_native_pdf_page_text(original, wc.unit_number, native_pdf_pages)
            ):
                return data
            data.update(bbox=[str(v) for v in page.bbox], bbox_basis=page.bbox_basis)
    return data


def _compile(backend, runtime, result, matter, store, scratch):
    population = inventory_for(store, runtime.allowed_document_ids)
    allowed = {row["document_id"] for row in population}
    spans, tokens, originals = [], {}, {}
    native_pdf_pages: dict[Path, set[int]] = {}

    def indices(refs):
        items = []
        for ref in refs:
            wc = backend.citation_for_ref(ref)
            if wc is None or wc.matter_id != matter.matter_id or wc.document_id not in allowed:
                raise ValueError("Unresolved proof citation.")
            if wc.support_token not in tokens:
                doc = store.get(wc.document_id)
                if wc.document_id not in originals:
                    originals[wc.document_id] = _original(backend.bench, store, doc, scratch)
                current = backend.bench._current_workflow_citation(matter, wc, store)
                if current is None or wc.excerpt != current.excerpt or wc.location != current.location:
                    raise ValueError("Stale proof citation.")
                tokens[wc.support_token] = len(spans)
                spans.append(_span(
                    backend.bench, matter, store, doc, current,
                    original=originals[wc.document_id], native_pdf_pages=native_pdf_pages,
                ))
            items.append(tokens[wc.support_token])
        return list(dict.fromkeys(items))

    claims = []
    for finding in result.findings:
        claim = dict(text=finding.text, spans=indices(finding.citations),
                     calculation_ids=list(finding.calculation_ids))
        if finding.visual_machine_derived:
            claim["visual_image_digests"] = list(finding.visual_image_digests)
        claims.append(claim)
    receipts = []
    audit = None
    for rec in result.receipts.values():
        inputs = [dict(label=item.label if rec.operation in ("production_summary", "reference_audit") else str(i),
                       value=item.value, spans=indices(item.source_refs), receipt_id=item.receipt_id)
                  for i, item in enumerate(rec.inputs)]
        receipts.append(dict(receipt_id=rec.receipt_id, operation=rec.operation, inputs=inputs,
                             result=rec.result, unit=receipt_unit(rec.operation), precision=rec.precision))
        if table := runtime.table_query(rec.receipt_id):
            query, refs = table
            receipts[-1]["table"] = {**query, "spans": indices(refs)}
        if rec.operation == "production_summary" and (binding := runtime.production_query(rec.receipt_id)):
            check_active_volume(backend.bench.workspace, matter.matter_id, store, population, binding)
            for key in required_originals(binding, population):
                if key not in originals:
                    originals[key] = _original(backend.bench, store, store.get(key), scratch)
            receipts[-1]["production"] = binding
        if rec.operation == "reference_audit":
            from .reference_audit_proof import bind_reference_audit
            if audit is None:
                for row in population:
                    key = row["document_id"]
                    if row["status"] == "ready" and key not in originals:
                        originals[key] = _original(backend.bench, store, store.get(key), scratch)
                audit = bind_reference_audit(backend.bench, matter, store, population)
            receipts[-1]["audit"] = audit
    queries = [
        dict(account=q["account"], first_receipt=q["first_receipt"], gaps=q["gaps"],
             spans=indices(SourceRef(**ref) for ref in q["source_refs"]))
        for q in runtime.ledger_queries
    ]
    coverage = coverage_manifest(population, spans)
    bundle = ProofBundle(schema=SCHEMA, matter_id=matter.matter_id, inventory=population, spans=spans,
                         receipts=receipts, claims=claims, coverage=coverage, ledger=queries,
                         gaps=coverage_gaps(population, coverage, queries), root_sha256="")
    bundle["root_sha256"] = proof_root(bundle)
    if not verify_proof_bundle(bundle, originals, expected_root=bundle["root_sha256"], inventory=inventory_for(store, runtime.allowed_document_ids)):
        raise ValueError("Evidence failed replay.")
    return bundle


def bind_assistant_proof(backend, runtime, result):
    """Build from inspected references only. A failed proof cannot leave a usable claim or proposal."""
    if runtime.actor_id != backend.actor_id or not backend.authorize(runtime.matter_id, runtime.actor_id):
        raise AssistantAccessError("Matter access denied.")
    matter = backend.bench._matter_by_id(runtime.matter_id)
    store = backend.bench.source_store(matter)
    try:
        with store.mutation_guard(), TemporaryDirectory(prefix="ci-proof-") as scratch:
            bundle = _compile(backend, runtime, result, matter, store, Path(scratch))
            if not backend.authorize(runtime.matter_id, runtime.actor_id):
                raise AssistantAccessError("Matter access denied.")
    except AssistantAccessError:
        raise
    except (ValueError, OSError, KeyError, ArithmeticError):
        _LOG.warning("Assistant evidence proof did not replay. Findings withheld.")
        return replace(result, answerable=False, summary="The original evidence could not be verified.",
                       findings=(), receipts={}, citations=(), raw_proposals=(), competing_accounts=(),
                       omitted_findings=result.omitted_findings + len(result.findings),
                       gaps=("Evidence changed or could not be independently verified. Review the originals.",))
    return replace(result, proof_bundle=bundle, gaps=tuple(dict.fromkeys((*bundle["gaps"], *result.gaps))))


def _check_projection(proof, payload):
    """Reject a changed presentation even when the independent proof still replays."""
    assistant = payload["case_assistant"]
    if not set(proof["gaps"]).issubset(assistant["gaps"]):
        raise ValueError("A verified coverage caution is missing.")
    spans = proof["spans"]
    dependencies = {}

    def check_citations(citations, expected):
        wanted = {spans[i]["support_token"]: spans[i] for i in expected}
        for citation in citations:
            span = wanted.pop(citation["support_token"], None)
            if (span is None or citation["matter_id"] != proof["matter_id"]
                    or any(citation[field] != span[field] for field in (
                        "source_name", "location", "document_id", "source_version_id", "chunk_id",
                        "unit_number", "line_start", "line_end", "evidence_kind", "excerpt_digest"
                    ))):
                raise ValueError("The displayed citation changed.")
        if wanted:
            raise ValueError("A citation is missing.")

    rows = iter(assistant["receipts"])
    for receipt in proof["receipts"]:
        refs = set()
        for item in receipt["inputs"]:
            refs.update(dependencies[item["receipt_id"]] if item["receipt_id"] else item["spans"])
        dependencies[receipt["receipt_id"]] = refs
        if not refs:
            continue
        row = next(rows, None)
        values = [item["value"] for item in receipt["inputs"]]
        expression = f"{receipt['operation']}({', '.join(values)}) = {receipt['result']}"
        if (not row or any(row[k] != receipt[k] for k in ("receipt_id", "operation", "result"))
                or row["expression"] != expression or row["input_count"] != len(values)
                or row["inputs"] != [{"value": v} for v in values]):
            raise ValueError("The displayed calculation changed.")
        check_citations(row["citations"], refs)
    if next(rows, None) is not None:
        raise ValueError("Unexpected calculation.")
    for claim, saved in zip(proof["claims"], payload["claims"], strict=True):
        if (claim["text"] != saved["text"] or claim["calculation_ids"] != saved["calculation_ids"]
                or claim.get("visual_image_digests") != saved.get("visual_image_digests")):
            raise ValueError("The displayed finding changed.")
        refs = set(claim["spans"])
        for key in claim["calculation_ids"]:
            refs.update(dependencies[key])
        check_citations(saved["citations"], refs)


def _support_text(bench, matter, store, token: str, support_cache: dict[str, tuple[str, str]]) -> tuple[str, str]:
    cached = support_cache.get(token)
    if cached is not None:
        return cached
    doc, units, index = bench._find_support(matter, token, store=store)
    result = (doc.document_id, units[index].text)
    support_cache[token] = result
    return result


def _replay_saved_proof_locked(
    bench,
    matter,
    actor: str,
    store,
    payload: Mapping[str, object],
    *,
    row_cache: dict[str, dict | None],
    originals_cache: dict[str, Path],
    support_cache: dict[str, tuple[str, str]],
    scratch_holder: list[TemporaryDirectory | None],
    cache_key: tuple[str, str, str] | None = None,
):
    stored = payload["case_assistant"]["proof_bundle"]
    proof = unpack_proof(stored)
    if proof["matter_id"] != matter.matter_id:
        raise ValueError("Wrong matter.")
    selected = frozenset(item["document_id"] for item in proof["inventory"])
    current = _scoped_inventory(store, selected, row_cache)
    has_audit = any(r["operation"] == "reference_audit" for r in proof["receipts"])
    bound = {s["document_id"] for s in proof["spans"]}
    bindings = [r["production"] for r in proof["receipts"] if "production" in r]
    for binding in bindings:
        check_active_volume(bench.workspace, matter.matter_id, store, current, binding)
        bound.update(required_originals(binding, current))
    if has_audit:
        bound.update(r["document_id"] for r in current if r["status"] == "ready")
    originals = {
        key: _resolve_original(bench, store, key, scratch_holder, originals_cache)
        for key in sorted(bound)
        if key in selected
    }
    if not verify_proof_bundle(proof, originals, expected_root=stored["root_sha256"], inventory=current):
        raise ValueError("Proof is no longer current.")
    if has_audit:
        from .reference_audit_proof import verify_current_reference_audits
        verify_current_reference_audits(bench, matter, actor, store, proof)
    span_checks = []
    for span in proof["spans"]:
        doc_id, excerpt = _support_text(bench, matter, store, span["support_token"], support_cache)
        if doc_id != span["document_id"] or excerpt != span["excerpt"]:
            raise ValueError("Passage changed.")
        span_checks.append((span["support_token"], doc_id, excerpt))
    _check_projection(proof, payload)
    # Volume membership is live catalog state, separate from source versions.
    if cache_key is not None and not bindings:
        _cache_put(
            cache_key,
            _VerifiedProofEntry(
                selected_ids=selected,
                expected_inventory_canonical=canonical(proof["inventory"]),
                bound_ids=frozenset(bound & selected),
                span_checks=tuple(span_checks),
                has_reference_audit=has_audit,
                proof=proof if has_audit else None,
            ),
        )
    return proof


def replay_saved_proof(bench, matter, actor, payload):
    """Revalidate a stored answer against current versions without editing retained history."""
    bench.workspace.membership(matter.matter_id, actor)
    stored = payload["case_assistant"]["proof_bundle"]
    root_sha = str(stored.get("root_sha256") or "") if isinstance(stored, Mapping) else ""
    cache_key = (matter.matter_id, root_sha, hashlib.sha256(canonical(payload)).hexdigest()) if root_sha else None
    store = bench.source_store(matter)
    scratch_holder: list[TemporaryDirectory | None] = [None]
    try:
        with store.mutation_guard():
            proof = _replay_saved_proof_locked(
                bench, matter, actor, store, payload,
                row_cache={}, originals_cache={}, support_cache={},
                scratch_holder=scratch_holder, cache_key=cache_key,
            )
            bench.workspace.membership(matter.matter_id, actor)
            return proof
    except (ValueError, OSError, KeyError, TypeError, IndexError):
        if cache_key is not None:
            _cache_evict(cache_key)
        raise
    finally:
        if scratch_holder[0] is not None:
            scratch_holder[0].cleanup()


def _withhold_notice():
    notice = "Evidence changed or is unavailable. This historical answer requires a fresh review."
    return {
        "kind": "not-supported",
        "answerable": False,
        "claims": [],
        "introduction": notice,
    }, notice


def _withhold_message(message):
    payload, notice = _withhold_notice()
    return replace(message, content=notice, payload=payload)


def _withhold_all_proofs(messages):
    return tuple(
        _withhold_message(m)
        if (m.payload.get("case_assistant") or {}).get("proof_bundle")
        else m
        for m in messages
    )


def project_proof_messages(bench, matter, actor, messages):
    if not any((message.payload.get("case_assistant") or {}).get("proof_bundle") for message in messages):
        return tuple(messages)
    try:
        bench.workspace.membership(matter.matter_id, actor)
    except (KeyError, ValueError):
        return _withhold_all_proofs(messages)
    store = bench.source_store(matter)
    row_cache: dict[str, dict | None] = {}
    originals_cache: dict[str, Path] = {}
    support_cache: dict[str, tuple[str, str]] = {}
    scratch_holder: list[TemporaryDirectory | None] = [None]
    projected = []
    try:
        with store.mutation_guard():
            for message in messages:
                stored = (message.payload.get("case_assistant") or {}).get("proof_bundle")
                if stored:
                    cache_key = None
                    try:
                        if not isinstance(stored, Mapping):
                            raise ValueError("Missing proof.")
                        root_sha = str(stored.get("root_sha256") or "")
                        if not root_sha:
                            raise ValueError("Missing proof root.")
                        cache_key = (
                            matter.matter_id,
                            root_sha,
                            hashlib.sha256(canonical(message.payload)).hexdigest(),
                        )
                        entry = _cache_get(cache_key)
                        if entry is not None:
                            current = _scoped_inventory(store, entry.selected_ids, row_cache)
                            if canonical(current) != entry.expected_inventory_canonical:
                                raise ValueError("Proof population changed.")
                            for key in sorted(entry.bound_ids):
                                _resolve_original(bench, store, key, scratch_holder, originals_cache)
                            if entry.has_reference_audit and entry.proof is not None:
                                from .reference_audit_proof import verify_current_reference_audits
                                verify_current_reference_audits(bench, matter, actor, store, entry.proof)
                            for token, expected_doc, expected_excerpt in entry.span_checks:
                                doc_id, excerpt = _support_text(bench, matter, store, token, support_cache)
                                if doc_id != expected_doc or excerpt != expected_excerpt:
                                    raise ValueError("Passage changed.")
                        else:
                            _replay_saved_proof_locked(
                                bench, matter, actor, store, message.payload,
                                row_cache=row_cache, originals_cache=originals_cache,
                                support_cache=support_cache, scratch_holder=scratch_holder,
                                cache_key=cache_key,
                            )
                    except (ValueError, OSError, KeyError, TypeError, IndexError):
                        if cache_key is not None:
                            _cache_evict(cache_key)
                        message = _withhold_message(message)
                projected.append(message)
            bench.workspace.membership(matter.matter_id, actor)
    except (KeyError, ValueError):
        return _withhold_all_proofs(messages)
    finally:
        if scratch_holder[0] is not None:
            scratch_holder[0].cleanup()
    return tuple(projected)


def install_proof_route(app, *, bench, response_lease_matter, require_lease, auth_context, download, audit):
    from fastapi import Depends, HTTPException
    from .proof_bundle import canonical
    from .export_contracts import ExportArtifact

    @app.get("/matters/{slug}/conversations/{conversation_id}/messages/{message_id}/proof",
             dependencies=[Depends(require_lease)])
    def download_proof(request: Request, slug: str, conversation_id: str, message_id: str):
        matter = response_lease_matter(request, slug)
        context = auth_context(request)
        try:
            bench.workspace.membership(matter.matter_id, context.principal_id)
            messages = bench.workspace.messages(matter.matter_id, conversation_id)
            message = next(m for m in messages if m.message_id == message_id and m.role == "assistant")
            proof = replay_saved_proof(bench, matter, context.principal_id, message.payload)
        except (KeyError, StopIteration) as exc:
            raise HTTPException(404, "Proof unavailable.") from exc
        except (TypeError, ValueError, OSError, IndexError) as exc:
            raise HTTPException(409, "Original evidence changed or could not be verified.") from exc
        audit(request, "assistant_proof_export", "success", context=context, matter=matter,
              object_type="message", object_id=message.message_id)
        return download(request, ExportArtifact(filename="evidence_proof.json", media_type="application/json",
                                                body=canonical(proof)))
