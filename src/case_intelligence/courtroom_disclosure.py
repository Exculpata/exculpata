"""Assemble v2 openings from the verified courtroom snapshot, never model output."""
from __future__ import annotations

from collections import defaultdict
import hashlib
import io
from pathlib import PurePosixPath
import zipfile

from .portable_proof import PROOF_MEMBER, binder_commitment, canonical, disclosure_zip, merkle_evidence
from .export_contracts import ExportArtifact, ExportProblem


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
        if "max_ppm" in alignment:
            model = alignment["streams"][stream]
            row.update(kind="affine", max_ppm=alignment["max_ppm"], exact_ppm=model["exact_ppm"],
                       exact_offset_ms=model["exact_offset_ms"])
        yield dict(id=_identifier(row["kind"], row), **row)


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


def _balance_records(book):
    """Each link commits an ordered segment of at most 4,999 signed entries."""
    source = book["document_id"]
    grouped = defaultdict(list)
    for item in book["entries"]:
        grouped[item["page"]].append(item)
    before, prior = source, book["opening"]
    for page in book["pages"]:
        entries = grouped[page["page"]]
        if page["opening"] != prior:
            raise ValueError("Unverified carry.")
        for at in range(0, len(entries) or 1, 4999):
            part = entries[at:at + 4999]
            inputs = [dict(id=before, value=prior)]
            inputs.extend(dict(id=source, value=entry["amount"]) for entry in part)
            result = part[-1]["balance"] if part else page["closing"]
            row = dict(kind="calculation", operation="running_balance", precision=-1, inputs=inputs, result=result)
            before, prior = _identifier("balance", row), result
            yield dict(id=before, **row)
        if page["closing"] != prior:
            raise ValueError("Unverified closing balance.")
        page["proof_id"] = before


def _financial_records(flows):
    from .flow_ledger import disclosure_calculations

    yield from disclosure_calculations(flows)
    for book in flows["statements"]:
        if book["balanced"]:
            yield from _balance_records(book)
    for trace in flows["traces"]:
        keys = ("amount", "traced", "balance", "remaining", "page", "row")
        steps = [{k: step[k] for k in keys} for step in trace["steps"]]
        row = dict(kind="trace", source=trace["document_id"], steps=steps, **{
            k: trace[k] for k in ("currency", "model", "remaining", "spent_traced")})
        trace["proof_id"] = _identifier("trace", row)
        yield dict(id=trace["proof_id"], **row)
    for chain in flows["ownership_bounds"]:
        fields = ("shares", "outstanding", "split", "issued", "options", "convertible", "other_rights", "unknown_pool")
        steps = [dict(page=step["source"]["page"], row=step["source"]["row"],
                      **{k: step[k] for k in fields}) for step in chain["steps"]]
        row = dict(kind="interest", source=chain["document_id"], steps=steps,
                   exact_lower_percent=chain["exact_lower_percent"], exact_upper_percent=chain["exact_upper_percent"])
        chain["proof_id"] = _identifier("interest", row)
        yield dict(id=chain["proof_id"], **row)


def _inspection(report):
    """Do not duplicate extracted text, historical passages or hidden annotations."""
    keys = ("document_id", "source_version_id", "sha256", "occurrence", "classification", "status",
            "findings", "children", "gaps", "revisions", "coverage", "tracks", "alignment")
    result = {key: report[key] for key in keys if key in report}
    for key in ("layers", "pages"):
        if key in report:
            result[key] = [{k: v for k, v in item.items() if k not in ("text", "ocr")} for item in report[key]]
    return result


def _compile(backend, mid, store, documents, delta, rows, gaps):
    from .trial_dossier import review_plan
    from .movement_solver import disclosure_core

    compiled = dict(schema="exculpata.discovery.v1", classification="Private conditional review",
                    families=delta["families"], inspections=[], movement={}, flows={}, gaps=gaps)
    for name, args in review_plan(store, documents):
        if not args:
            continue
        ids = [args["document_id"]] if "document_id" in args else args["document_ids"]
        if name != "inspect_artifact":
            for key in ids:
                if documents[key].state != "ready":
                    gaps.append(f"{key}: unresolved source excluded from {name}. Check the original.")
            ids = [key for key in ids if documents[key].state == "ready"]
            if not ids:
                continue
        try:
            result = backend.trial_analysis(mid, name, document_ids=frozenset(ids), theory="", witness="")
        except ValueError:
            gaps.extend(f"{key}: {name} could not verify this selection. Review the original." for key in ids)
            continue
        if name == "inspect_artifact":
            compiled["inspections"].append(_inspection(result))
            gaps.extend(f"{ids[0]}: {gap}" for gap in result["gaps"])
            for item in calibration_records(ids[0], result):
                if any(abs(a[key]) >= 2**53 for a in item["anchors"]
                       for key in ("local_ms", "master_ms", "uncertainty_ms")) or any(
                           abs(n) >= 2**53 for n in item["offsets"]):
                    gaps.append(f"{ids[0]}: clock exceeds independent portable replay limits.")
                else:
                    rows.append(item)
            continue
        result.pop("spans", None)
        gaps.extend(result["gaps"])
        if name == "solve_movement":
            compiled["movement"] = result
            for proof in result["proofs"]:
                try:
                    rows.append(disclosure_core(proof))
                except ValueError:
                    gaps.append("A movement proof exceeded portable replay limits. Review the source table.")
        elif name == "reconcile_flows":
            compiled["flows"] = result
            rows.extend(_financial_records(result))
    gaps[:] = list(dict.fromkeys(gaps))
    return compiled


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
        docs = {doc.document_id: doc for doc in documents if doc.document_id in discovery}
        compiled = _compile(backend, matter.matter_id, bench.source_store(matter), docs, delta, rows, gaps)
    else:
        compiled = None
    return selected, chapters, rows, gaps, roles, compiled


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
