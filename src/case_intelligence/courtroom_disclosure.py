"""Assemble v2 openings from the verified courtroom snapshot, never model output."""
from __future__ import annotations

from collections import defaultdict
import hashlib
import io
from pathlib import PurePosixPath
import zipfile

from .portable_proof import PROOF_MEMBER, binder_commitment, canonical, disclosure_zip, merkle_evidence
from .work_product_exports import ExportArtifact, ExportProblem


def _identifier(kind, value):
    return f"{kind}-{hashlib.sha256(canonical(value)).hexdigest()}"


def gap_records(delta):
    """Commit a review lead about adjacent labels without serializing other inventory."""
    labels = {row["label"]: row for row in delta["occurrences"]}
    for first, last in delta["remaining"]:
        prefix = first.rstrip("0123456789")
        def edge(value, step, prefix=prefix):
            digits = value[len(prefix):]
            item = labels[prefix + str(int(digits) + step).zfill(len(digits))]
            return dict(source=item["document_id"], label=item["label"],
                        basis=item["basis"], load_sha256=item["load_sha256"])
        row = dict(kind="label_gap", before=edge(first, -1), after=edge(last, 1), first=first, last=last)
        yield dict(id=_identifier("gap", row), **row)


def calibration_records(source, report):
    alignment = report.get("alignment", {})
    groups = defaultdict(list)
    for anchor in alignment.get("anchors", []):
        groups[anchor["stream"]].append({k: anchor[k] for k in
            ("local_ms", "master_ms", "uncertainty_ms", "support")})
    for stream, offsets in alignment.get("offsets", {}).items():
        row = dict(kind="calibration", stream=stream, source=source, offsets=offsets, anchors=groups[stream])
        yield dict(id=_identifier("calibration", row), **row)


def _public_presentation(evidence, selected):
    """Only rendered PNG pages, still images and bounded source clips qualify."""
    panels = {}
    for slide in evidence["deck"]:
        for panel in slide["panels"]:
            panels.setdefault(panel["path"], []).append(panel)
    pages = {(f["document_id"], f["page_number"]): f["path"]
             for f in evidence["files"] if f.get("page_number")}
    for chapter in evidence["chapters"]:
        for item in chapter["questions"]:
            anchor = item["anchor"]
            path = pages.get((anchor["document_id"], anchor["unit_number"]))
            if path:
                panels.setdefault(path, []).append(anchor)
    for entry in evidence["files"]:
        source = entry.get("document_id")
        if source not in selected:
            continue
        path = entry["path"]
        digest = entry["sha256"]
        if path.startswith("previews/") and entry.get("page_number"):
            for panel in panels.get(path, [{}]):
                yield dict(kind="frame", source=source, sha256=digest,
                           page=entry["page_number"], bbox=panel.get("bbox"))
        elif path.startswith("originals/") and entry["media_type"] == "image/png":
            yield dict(kind="frame", source=source, sha256=digest, page=1, bbox=None)
        elif path.startswith("clips/") and entry.get("source_sha256"):
            for panel in panels.get(path, []):
                if panel.get("trimmed") and panel["media_type"] in ("audio/wav", "video/mp4"):
                    yield dict(kind="clip", source=source, sha256=digest,
                               start_ms=entry["start_ms"], end_ms=entry["end_ms"],
                               media_type=panel["media_type"], subtitle=panel.get("excerpt", ""))


def _saved_records(proof, selected):
    # The entire v1 chain remains in the private commitment. Only typed
    # arithmetic with public premises can additionally open independently.
    locators, calculations = {}, {}
    for i, span in enumerate(proof["spans"]):
        if span["document_id"] in selected:
            locator = dict(kind="locator", source=span["document_id"], unit=span["location"],
                           digest=span["excerpt_digest"], token=span["support_token"])
            locators[i] = _identifier("locator", locator)
            yield dict(id=locators[i], **locator)
    from .case_assistant_table_ops import parse_decimal_value

    clock = {"days_between", "minutes_between", "seconds_between"}
    arithmetic = clock | {"sum", "subtract", "negate", "multiply", "divide", "percent", "running_balance",
                  "avg", "min", "max", "count"}
    for receipt in proof["receipts"]:
        if receipt["operation"] not in arithmetic:
            continue
        inputs = []
        for item in receipt["inputs"]:
            raw = item["value"]
            value = raw.strip() if receipt["operation"] in clock else format(parse_decimal_value(raw, "input"), "f")
            if item["receipt_id"] in calculations:
                inputs.append(dict(id=calculations[item["receipt_id"]], value=value))
            elif item["spans"] and all(i in locators for i in item["spans"]):
                first, *rest = [locators[i] for i in item["spans"]]
                inputs.append(dict(id=first, refs=rest, value=value))
            else:
                break
        else:
            row = dict(kind="calculation", inputs=inputs, operation=receipt["operation"],
                       precision=receipt["precision"], result=receipt["result"])
            key = _identifier("receipt", row)
            calculations[receipt["receipt_id"]] = key
            yield dict(id=key, **row)


def review_material(bench, matter, actor, documents):
    from .workbench_assistant import WorkbenchToolBackend

    backend = WorkbenchToolBackend(bench, actor)
    scope = frozenset(doc.document_id for doc in documents)
    bench.workspace.membership(matter.matter_id, actor)
    roles = {r.document_id: r.source_role for r in bench.workspace.source_organizations(matter.matter_id)
             if r.document_id in scope}
    selected = {key for key, role in roles.items() if role in ("unclassified", "discovery_production")}
    chapters, rows, gaps = [], [], []
    if "discovery_production" in roles.values():
        from .trial_theory import build_trial_review
        review = build_trial_review(backend, matter.matter_id, document_ids=scope, include_edits=True)
        chapters = review["chapters"]
        discovery = frozenset(key for key, role in roles.items() if role == "discovery_production")
        delta = backend.trial_analysis(matter.matter_id, "compare_productions",
                                       document_ids=discovery, theory="", witness="")
        rows.extend(gap_records(delta))
        gaps.extend(delta["gaps"])
        tables = [doc.document_id for doc in documents
                  if roles.get(doc.document_id) == "discovery_production" and doc.state == "ready"
                  and doc.display_name.lower().endswith((".csv", ".tsv", ".xlsx"))]
        if tables:
            from .artifact_inspection import is_calibration_document
            source_store = bench.source_store(matter)
            for doc in documents:
                if doc.document_id in discovery and is_calibration_document(source_store, doc):
                    report = backend.trial_analysis(matter.matter_id, "inspect_artifact",
                        document_ids=frozenset((doc.document_id,)), theory="", witness="")
                    rows.extend(calibration_records(doc.document_id, report))
                    gaps.extend(report["gaps"])
            from .case_assistant_ledger import verified_solver_spans
            from .flow_ledger import disclosure_calculations, reconcile_flows
            from .movement_solver import disclosure_core, solve_movement

            try:
                spans = verified_solver_spans(backend, matter.matter_id, actor, tables, scope)
                motion = solve_movement(spans)
                flows = reconcile_flows(spans)
                for proof in motion["proofs"]:
                    try:
                        rows.append(disclosure_core(proof))
                    except ValueError:
                        gaps.append("A movement proof exceeded portable replay limits. Review the source table.")
                rows.extend(disclosure_calculations(flows))
                gaps.extend(motion["gaps"])
                gaps.extend(flows["gaps"])
            except ValueError:
                gaps.append("An incomplete table prevented independent solver replay. Review the original.")
    return selected, chapters, rows, gaps, roles


def build_snapshot(metadata, proofs, selected, solver_rows):
    rows = [{"kind": "private", "id": "binder", "sha256": binder_commitment(metadata)}]
    for item in metadata["files"]:
        if item["path"].startswith("originals/") and item["document_id"] in selected:
            rows.append(dict(kind="original", id=item["document_id"], path=item["path"],
                             version=item["source_version_id"], media_type=item["media_type"],
                             sha256=item["sha256"]))
    # The same locator or rendered panel may occur in multiple notebook items.
    by_id = {}
    for panel in _public_presentation(metadata, selected):
        by_id[_identifier("display", panel)] = panel
    rows.extend(dict(id=key, **panel) for key, panel in by_id.items())
    saved = {}
    for proof in proofs:
        for record in _saved_records(proof, selected):
            saved[record["id"]] = record
    rows.extend(saved.values())
    rows.extend(solver_rows)
    try:
        return merkle_evidence(rows)
    except ValueError as exc:
        raise ExportProblem("The evidence graph failed replay. Review the sources and receipts.") from exc


def package_opening(archive: zipfile.ZipFile, proof, identifier):
    """Construct a new ZIP from admitted leaves. Never redact a private ZIP in place."""
    try:
        body = disclosure_zip(proof, [identifier], archive.read)
    except ValueError as exc:
        raise ExportProblem("The selected evidence cannot be disclosed.") from exc
    filename = PurePosixPath("independent-disclosure").with_suffix(".zip").name
    return ExportArtifact(filename=filename, media_type="application/zip", body=body)


def public_digest(body):
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        return hashlib.sha256(archive.read(PROOF_MEMBER)).hexdigest()
