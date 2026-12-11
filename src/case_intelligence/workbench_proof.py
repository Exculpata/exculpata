"""Admission of portable proofs under the workbench's live matter and source authority."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import logging
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import Request

from .case_assistant_calculations import AssistantAccessError, SourceRef
from .proof_bundle import (
    ProofBundle, SCHEMA, coverage_gaps, coverage_manifest, proof_root, receipt_unit, unpack_proof, verify_proof_bundle,
)
from .source_locations import SourceScanItem
from .visual_evidence import VisualEvidenceUnavailable, render_cited_page, supports_visual_render

_LOG = logging.getLogger(__name__)


def _units(doc):
    if doc.media_type == "application/pdf":
        return doc.page_count
    if doc.units_file:
        return sum(1 for _ in doc.iter_parsed_units())
    return len(doc.units)


def inventory_for(store, scope):
    return [
        dict(document_id=d.document_id, source_name=d.display_name, source_version_id=d.version_id,
             original_sha256=d.digest, status=d.state, units=_units(d),
             media_type=d.media_type, page_count=d.page_count, relative_path=d.relative_path)
        for d in sorted(store.documents.values(), key=lambda doc: doc.document_id)
        if scope is None or d.document_id in scope
    ]


def _original(bench, store, doc, scratch):
    if doc.origin == "registered":
        item = SourceScanItem(doc.relative_path, Path(doc.relative_path).name, doc.media_type,
                              doc.size, doc.stable_device, doc.stable_inode, doc.stable_mtime_ns)
        path = scratch / doc.document_id
        path.mkdir()
        return bench.source_registry.stage(doc.source_location_id, item, path).path
    return store.source_path(doc.document_id, verify_digest=True)


def _span(bench, matter, store, doc, wc):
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
            data.update(bbox=[str(v) for v in page.bbox], bbox_basis=page.bbox_basis)
    return data


def _compile(backend, runtime, result, matter, store, scratch):
    population = inventory_for(store, runtime.allowed_document_ids)
    allowed = {row["document_id"] for row in population}
    spans, tokens, originals = [], {}, {}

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
                spans.append(_span(backend.bench, matter, store, doc, current))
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


def replay_saved_proof(bench, matter, actor, payload):
    """Revalidate a stored answer against current versions without editing retained history."""
    bench.workspace.membership(matter.matter_id, actor)
    stored = payload["case_assistant"]["proof_bundle"]
    proof = unpack_proof(stored)
    if proof["matter_id"] != matter.matter_id:
        raise ValueError("Wrong matter.")
    store = bench.source_store(matter)
    with store.mutation_guard(), TemporaryDirectory(prefix="ci-replay-") as scratch:
        selected = frozenset(item["document_id"] for item in proof["inventory"])
        current = inventory_for(store, selected)
        bound = {s["document_id"] for s in proof["spans"]}
        if any(r["operation"] == "reference_audit" for r in proof["receipts"]):
            bound.update(r["document_id"] for r in current if r["status"] == "ready")
        originals = {key: _original(bench, store, store.get(key), Path(scratch)) for key in bound
                     if key in selected}
        if not verify_proof_bundle(proof, originals, expected_root=stored["root_sha256"], inventory=current):
            raise ValueError("Proof is no longer current.")
        if any(r["operation"] == "reference_audit" for r in proof["receipts"]):
            from .reference_audit_proof import verify_current_reference_audits
            verify_current_reference_audits(bench, matter, actor, store, proof)
        for span in proof["spans"]:
            doc, units, index = bench._find_support(matter, span["support_token"], store=store)
            if doc.document_id != span["document_id"] or units[index].text != span["excerpt"]:
                raise ValueError("Passage changed.")
        _check_projection(proof, payload)
        bench.workspace.membership(matter.matter_id, actor)
        return proof


def project_proof_messages(bench, matter, actor, messages):
    projected = []
    for message in messages:
        if (message.payload.get("case_assistant") or {}).get("proof_bundle"):
            try:
                replay_saved_proof(bench, matter, actor, message.payload)
            except (ValueError, OSError, KeyError, TypeError, IndexError):
                notice = "Evidence changed or is unavailable. This historical answer requires a fresh review."
                message = replace(message, content=notice, payload={
                    "kind": "not-supported", "answerable": False, "claims": [], "introduction": notice,
                })
        projected.append(message)
    return tuple(projected)


def install_proof_route(app, *, bench, response_lease_matter, require_lease, auth_context, download, audit):
    from fastapi import Depends, HTTPException
    from .proof_bundle import canonical
    from .work_product_exports import ExportArtifact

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
