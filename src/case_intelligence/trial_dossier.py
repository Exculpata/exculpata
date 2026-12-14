"""Common local trial review projection. Rebuild before export and bind every choice to its sources."""
from __future__ import annotations

from collections import defaultdict
import csv
from hashlib import sha256
import json
from pathlib import PurePosixPath

from .case_assistant_calculations import AssistantAccessError, AssistantToolError, SourceRef
from .case_assistant_tools import MatterToolRuntime
from .discovery_analysis import analyze_records
from .evidence_timeline import narrative_candidate
from .matter_authority import authorize_matter, require_scope
from .production_delta import compare_productions, single_label
from .production_links import family_links
from .production_summary import parse_load_file, parse_dat_load_file, _resolve_dat_rows, verified_images
from .trial_review_repository import review_inputs
from .trial_theory import build_trial_review
from .discovery_formats import ARCHIVE_MEDIA_TYPES, MOBILE_MEDIA_TYPES

_TABLES = {".csv", ".tsv", ".xlsx"}
_INSPECT = {".docx", ".pptx", ".eml", ".pdf", ".jpg", ".jpeg", ".tif", ".tiff", *ARCHIVE_MEDIA_TYPES, *MOBILE_MEDIA_TYPES}


def commitment(value):
    return sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode("ascii")).hexdigest()


def _inputs(backend, matter_id, selection=None):
    workspace, actor = backend.bench.workspace, backend.actor_id
    scope = authorize_matter(workspace, matter_id, actor)
    matter = require_scope(scope, workspace, matter_id, actor)
    store = backend.bench.source_store(matter)
    unit = workspace.entity_repository()
    with store.mutation_guard(), unit.reading(matter_id, actor):
        roles, links = review_inputs(unit.connection, matter_id, selection)
        org = {o.document_id: o for o in workspace.source_organizations(matter_id) if o.document_id in roles}
        received = {c.collection_id: c.created_at for c in workspace.source_collections(matter_id)}
        docs = {doc_id: store.get(doc_id) for doc_id, row in roles.items()
                if row["source_role"] == "discovery_production" and doc_id in store.documents}
        order = {key: (received.get(row.collection_id, row.added_at), row.collection_id or "")
                 for key, row in org.items()}
        basis = commitment([roles, links, order, sorted((k, d.digest, d.state) for k, d in docs.items())])
    return scope, store, docs, order, basis


def agenda_for(backend, matter_id):
    _, store, docs, _, basis = _inputs(backend, matter_id)
    return basis, docs, review_plan(store, docs)


def review_plan(store, docs):
    """Share the scheduling hints across the local Assistant, dossier and private binder."""
    from .artifact_inspection import is_calibration_document, structured_candidate
    tables = sorted(k for k, doc in docs.items() if PurePosixPath(doc.display_name).suffix.lower() in _TABLES)
    table_ids = frozenset(tables)
    calibrations = {k for k in table_ids if is_calibration_document(store, docs[k])}
    artifacts = sorted(k for k, doc in docs.items() if PurePosixPath(doc.display_name).suffix.lower() in _INSPECT
                       or doc.media_type.startswith(("audio/", "video/"))
                       or k in calibrations or k in table_ids and structured_candidate(doc))
    agenda = [("stress_test_theory", {}), ("compare_productions", {})]
    timed = {k for k, doc in docs.items() if calibrations and
             (doc.media_type.startswith(("audio/", "video/")) or narrative_candidate(doc))}
    observations = sorted(set(tables) | timed | {k for k in artifacts if docs[k].media_type in MOBILE_MEDIA_TYPES.values()})
    if observations:
        agenda.append(("solve_movement", {"document_ids": observations}))
    financial = sorted((set(tables) - calibrations) | {k for k in artifacts if docs[k].media_type == "application/pdf"
                                      and structured_candidate(docs[k])})
    if financial:
        agenda.append(("reconcile_flows", {"document_ids": financial}))
    agenda.extend(("inspect_artifact", {"document_id": k}) for k in artifacts)
    return agenda


def _linked_labels(backend, mid, store, docs, order, families):
    labels, gaps = defaultdict(list), []
    unresolved, unverified = set(), set()
    paths = defaultdict(list)
    for key, doc in docs.items():
        paths[order[key], doc.relative_path].append(key)
    for key, doc in docs.items():
        suffix = PurePosixPath(doc.display_name).suffix.lower()
        if suffix not in {".csv", ".dat"}:
            continue
        try:
            backend.verify_original(mid, key)
            path = store.source_path(key, verify_digest=True)
            if doc.size > 16 * 1024**2:
                gaps.append(f"{doc.display_name} exceeds the load file comparison budget.")
                continue
            if suffix == ".csv":
                raw = path.read_bytes()
                if not raw.removeprefix(b"\xef\xbb\xbf").startswith(b"path,begin_bates,end_bates"):
                    continue
                rows = parse_load_file(raw)
            else:
                rows = _resolve_dat_rows([d for k,d in docs.items() if order[k] == order[key]],
                                         parse_dat_load_file(path, images=verified_images(families, key)), doc)
            backend.verify_original(mid, key)
            for row in rows:
                target = paths.get((order[key], row["path"]), ())
                if len(target) != 1:
                    unresolved.update(target)
                    gaps.append(f"{doc.display_name} names a missing or ambiguous member. Check {row['path']}.")
                elif row["end_bates"] and row["end_bates"] != row["begin_bates"]:
                    unresolved.add(target[0])
                    gaps.append(f"Review the multi-page range in {doc.display_name} against its production summary.")
                elif single_label(row["begin_bates"]):
                    labels[target[0]].append((row["begin_bates"], doc.digest))
                else:
                    unresolved.add(target[0])
                    gaps.append(f"{doc.display_name} has an unresolved label.")
        except (csv.Error, ValueError, OSError, KeyError):
            unverified.add(order[key])
            gaps.append(f"Could not verify the load file {doc.display_name}.")
    # A filename is a candidate only when no manifest claims the member.
    for key in docs:
        if key in unresolved or order[key] in unverified:
            labels[key] = []
    return labels, gaps


def _edges(backend, mid, docs):
    """Only the private workbench gets work-product dependencies, never a scoped tool caller."""
    workspace = backend.bench.workspace
    edges = defaultdict(set)
    def link(name, refs):
        for ref in refs:
            doc = docs.get(ref.get("document_id"))
            if doc and doc.version_id == ref.get("source_version_id"):
                edges[name].add(doc.digest)
    for thread in workspace.conversations(mid):
        for msg in workspace.messages(mid, thread.conversation_id):
            if msg.role != "assistant":
                continue
            for claim in msg.payload.get("claims", ()):
                link(f"Answer {msg.message_id}", claim.get("citations", ()))
            assistant = msg.payload.get("case_assistant") or {}
            for receipt in assistant.get("receipts", ()):
                name = f"Calculation {msg.message_id} / {receipt['receipt_id']}"
                link(name, receipt["citations"])
                edges[f"Answer {msg.message_id}"].add(name)
            if assistant.get("proof_bundle"):
                edges[f"Proof {msg.message_id}"].add(f"Answer {msg.message_id}")
    unit = workspace.entity_repository()
    with unit.reading(mid, backend.actor_id):
        for row in unit.connection.execute(
            "SELECT object_id,kind,source_refs_json FROM workbench_trial_review WHERE matter_id=?", (mid,)):
            link(f"{row['kind'].title()} {row['object_id']}", json.loads(row["source_refs_json"]))
        for row in unit.connection.execute(
            "SELECT item_id, document_id,source_version_id FROM workbench_notebook_reference WHERE matter_id=?", (mid,)):
            link(f"Exhibit card {row['item_id']}", [dict(row)])
        for row in unit.connection.execute(
            "SELECT clip_id,document_id,source_version_id FROM workbench_media_clip WHERE matter_id=?", (mid,)):
            link(f"Clip {row['clip_id']}", [dict(row)])
    return edges


def _delta(backend, mid, store, docs, order, *, private=False):
    families, problems = family_links(store, docs.values(), collections={k: stamp[1] for k, stamp in order.items()})
    labels, gaps = _linked_labels(backend, mid, store, docs, order, families)
    for issue in problems:
        gaps.append(f"{issue['document_id']} {issue['sha256']} row {issue['row']} — {issue['reason']}")
    groups = defaultdict(list)
    for key, doc in docs.items():
        name = PurePosixPath(doc.display_name)
        options = labels.get(key)
        if options is None:
            options = [(name.stem, "")] if single_label(name.stem) else []
        if len(options) != 1:
            gaps.append(f"{doc.display_name} has no unique single production label.")
            continue
        label, manifest = options[0]
        backend.verify_original(mid, key)
        groups[order[key]].append(dict(production=order[key][1], label=label, document_id=key,
            name=doc.display_name, source_version_id=doc.version_id, sha256=doc.digest,
            basis="load file" if manifest else "filename candidate", load_sha256=manifest))
    prior = []
    history = []
    deps = _edges(backend, mid, docs) if private else {}
    later = []
    for stamp in sorted(groups):
        later = groups[stamp]
        change = compare_productions(prior, later, deps)
        history.append(dict(production=stamp[1], received=stamp[0], **change))
        prior.extend(later)
    if not prior:
        gaps.append("No jointly comparable production labels. Tag discovery and check its load file.")
    if len({stamp[0] for stamp in groups}) != len(groups):
        gaps.append("Collections share an intake time. Confirm their order before relying on the comparison.")
    latest = history[-1] if history else compare_productions([], [])
    return {**latest, "history": history, "occurrences": prior, "families": families, "gaps": gaps,
            "notice": "Ordered by collection intake. Filename candidates are provisional. Unresolved ranges can cover apparent holes."}


def analyze(backend, matter_id, name, *, document_ids, theory="", witness="", private=False, wait=True):
    if name == "stress_test_theory":
        result = build_trial_review(backend, matter_id, document_ids=document_ids, theory=theory,
                                    witness=witness, include_edits=private)
        result["spans"] = [dict(ref, text=backend.citation_for_ref(SourceRef(**ref)).excerpt)
                           for ref in result["source_refs"]]
        return result
    scope, store, docs, order, fingerprint = _inputs(backend, matter_id, document_ids)
    if document_ids is not None and not document_ids.issubset(docs):
        raise AssistantAccessError("Only explicitly designated discovery can supply this review.")
    if name == "compare_productions":
        result = _delta(backend, matter_id, store, docs, order, private=private)
    elif name == "inspect_artifact" and len(docs) == 1:
        from .artifact_inspection import get_artifact_report
        result = get_artifact_report(backend, matter_id, next(iter(docs.values())), wait=wait)
    elif name in {"solve_movement", "reconcile_flows"}:
        result = analyze_records(backend, matter_id, name, docs, document_ids, wait=wait)
    else:
        raise AssistantToolError("Choose a supported review and original selection.")
    require_scope(scope, backend.bench.workspace, matter_id, backend.actor_id)
    if _inputs(backend, matter_id, document_ids)[-1] != fingerprint:
        raise AssistantToolError("Discovery changed during review. Refresh the selection.")
    return result


def _appendix(items, docs):
    rows = {}
    def offer(section, fact, refs):
        sources = [docs.get(ref.get("document_id")) for ref in refs]
        if not sources or any(doc is None for doc in sources):
            return
        locators = [f"{doc.display_name} · {ref.get('location') or ref.get('label') or 'original'} · "
                    f"version {doc.version_id} · SHA-256 {doc.digest}" for doc, ref in zip(sources, refs, strict=True)]
        row = dict(section=section, fact=fact, locator=" / ".join(dict.fromkeys(locators)), sha256=sources[0].digest)
        token = commitment([items["basis"], row])
        rows[token] = dict(row, id=token)
    for row in items["review"]["accounts"]:
        offer("Attributed accounts", f"{row['witness']} · {row['excerpt']}", [row])
    for diff in items["review"]["changes"]:
        offer("Witness comparison", "Earlier and later wording" if diff["ordered"] else "Check recording order",
              [diff["first"], diff["second"]])
    delta = items["delta"]
    labels = {row["label"]: row for row in delta["occurrences"]}
    for first, last in delta["remaining"]:
        prefix = first.rstrip("0123456789")
        def offset(label, step, first=first, prefix=prefix):
            return prefix + str(int(label[len(prefix):]) + step).zfill(len(first) - len(prefix))
        offer("Demand schedule", f"Check production of {first} through {last}. The supplied single labels leave a gap.",
              [labels[offset(first, -1)], labels[offset(last, 1)]])
    for row in delta["mutations"]:
        offer("Production changes", f"Different original digests at {row['label']}. Check both versions.",
              [row["before"], row["after"]])
    for row in items["references"]:
        offer("Demand schedule", f"Check record referenced as {row['cited_as']}.", row["referenced_in"])
    for artifact in items["artifacts"]:
        for f in artifact["findings"]:
            if "start_ms" in f and "end_ms" in f:
                offer("Recording review", f"{f['kind'].replace('_', ' ')} · {f['start_ms']}–{f['end_ms']} ms. Check the original.", [artifact])
    timeline = items["movement"].get("timeline", {})
    anchors = {item["support"]: item for item in timeline.get("anchors", [])}
    for item in timeline.get("events", []):
        refs = [item] + [anchors[key] for key in item["clock_support"]]
        note = " Check machine text and speaker separation." if item.get("asr") else ""
        offer("Calibrated timeline", f"{item['kind'].replace('_', ' ')} · local {item['start_ms']}–{item['end_ms']} ms · "
              f"shared start {item['master_start']} ms · shared end {item['master_end']} ms.{note}", refs)
    for statement in items["flows"].get("statements", []):
        for page in statement["pages"]:
            status = "reconciled" if statement["balanced"] else "discontinuity requires review"
            ref = dict(document_id=statement["document_id"], location=f"Page {page['page']}")
            offer("Statement review", f"Opening balance {page['opening']}, closing balance {page['closing']} "
                  f"{page['currency']} · {status}. Check the original.", [ref])
    for event in items["movement"].get("events", []):
        offer("Chronology", f"{event['subject']} · {event['channel']} · {event['timestamp']}", [event["ref"]])
    for proof in items["movement"].get("proofs", []):
        refs = [r for edge in proof["constraints"] for r in edge["refs"]]
        offer("Travel bounds", f"{', '.join(proof['event_ids'])} · At least {proof['extra_seconds']} additional whole seconds "
              f"needed under the stated assumptions. {proof['premise']}", refs)
    return list(rows.values())


def dossier(backend, mid, *, wait=False):
    from .artifact_inspection import get_artifact_report
    basis, docs, agenda = agenda_for(backend, mid)
    store = backend.bench.source_store(backend.bench.workspace.get_matter_by_id(mid, backend.actor_id))
    payload = dict(basis=basis, artifacts=[], references=[], movement={}, flows={}, gaps=[],
                   production_count=len(docs), agenda=agenda)
    runtime = MatterToolRuntime(mid, backend.actor_id, backend)
    for name, args in agenda:
        try:
            if name in {"compare_productions", "stress_test_theory"}:
                value = analyze(backend, mid, name, document_ids=None, private=True)
                payload["review" if name == "stress_test_theory" else "delta"] = value
            elif name == "inspect_artifact":
                doc = docs[args["document_id"]]
                value = get_artifact_report(backend, mid, doc, wait=wait)
                payload["artifacts"].append(dict(value, name=doc.display_name,
                                                 token=store.action_token(doc)))
            else:
                value = runtime.invoke(name, args)
                payload["movement" if name == "solve_movement" else "flows"] = value
            payload["gaps"].extend(value.get("gaps", []))
        except AssistantToolError as exc:
            if name in {"compare_productions", "stress_test_theory"}:
                raise
            payload["gaps"].append(str(exc))
    offset = 0
    while docs:
        result = backend.audit_missing_references(mid, limit=100, offset=offset, document_ids=frozenset(docs))
        payload["references"].extend(result["missing_references"])
        if not result["has_more"]:
            break
        offset += 100
    if basis != _inputs(backend, mid)[-1]:
        raise AssistantToolError("Discovery changed during review.")
    payload["candidates"] = _appendix(payload, docs)
    payload["gaps"] = list(dict.fromkeys(payload["gaps"]))
    return payload
