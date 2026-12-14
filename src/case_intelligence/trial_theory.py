"""Build counsel's matrix from explicit source roles, assertions and cited passages.

A charge supplies allegations. Only a human-linked account from a production
can support or compete with one. Neither search similarity nor a generated
answer chooses a stance.
"""
from collections import defaultdict
from itertools import batched
import re

from .case_assistant_calculations import AssistantAccessError
from .matter_authority import authorize_matter, matter_unit_of_work, require_scope
from .trial_chapters import draft_chapter, identity, revise_chapter, unresolved_clock, valid_anchor, witness_drift
from .trial_review_repository import TrialConflict, restore_edits, review_inputs, save_edit
from .workbench_assistant_investigations import BATES_REFERENCE, BatesLabels
from .workbench_proof import _span


ASSESSMENTS = ("unreviewed", "contested", "verified", "critical_vulnerability")
_LABEL = "Working draft for review. Source links show reported accounts. Check meaning and completeness."
_COUNT = re.compile(r"count\s+([a-z0-9.-]{1,32})", re.I)
_STOP = frozenset("and the with that was has had this for from they were their are not".split())


def _element(text):
    count, _, name = text.partition("|")
    found = _COUNT.fullmatch(count.strip())
    if found and name.strip() and "|" not in name:
        return f"Count {found[1]}", name.strip()
    return None


def _charges(source):
    for number, line in enumerate(source["excerpt"].splitlines(), 1):
        count, sep, rest = line.partition("|")
        name, split, allegation = rest.partition("|")
        key = _element(count + sep + name)
        if key and split and allegation.strip():
            yield number, *key, allegation.strip()


def _row(charge, number, count, element, allegation, linked):
    sides = {"supporting": [], "competing": []}
    gaps, witnesses, digests = [], set(), set()
    for entry in linked:
        if entry.get("role") != "discovery_production":
            continue
        if not valid_anchor(entry) or entry.get("stance") not in sides:
            gaps.append("unverified passage")
            continue
        if entry["original_sha256"] == charge["original_sha256"]:
            gaps.append("copy of the charging original")
            continue
        sides[entry["stance"]].append(entry)
        if entry["stance"] == "supporting":
            name = entry.get("witness", "").strip().casefold()
            if name:
                witnesses.add(name)
            digests.add(entry["original_sha256"])
        if unresolved_clock(entry["excerpt"]):
            gaps.append("unresolved clock")
        gaps.extend(f"Check production of {ref}" for ref in entry.get("missing", []))
        if re.search(r"\b(?:attachments?|attached|enclosures?)\b", entry["excerpt"], flags=re.I):
            gaps.append("check the referenced attachment against the production")
    if not sides["supporting"]:
        gaps.append("no produced support")
    elif not witnesses:
        gaps.append("unattributed support")
    elif len(witnesses) == 1:
        gaps.append("single witness")
    if len(sides["supporting"]) > len(digests):
        gaps.append("repeated original")
    if len(witnesses) > 1 and len(digests) == 1:
        gaps.append("single original")
    return dict(count=count, element=element, allegation=allegation, charge=charge, charge_line=number,
                element_id=identity("element", [charge, number, count, element, sides]),
                assessment="unreviewed", revision=0, gaps=list(dict.fromkeys(gaps)), **sides)


def compile_matrix(records):
    """Join only by explicit event identity, never by names or similar phrasing."""
    by_event = defaultdict(list)
    charges = []
    for record in records:
        if record.get("role") == "charging_document":
            if valid_anchor(record):
                charges.append(record)
        elif record.get("event"):
            by_event[record["event"]].append(record)
    result = []
    for charge in charges:
        for number, count, element, allegation in _charges(charge):
            event = charge.get("links", {}).get((count, element), charge.get("event"))
            anchor = {k: v for k, v in charge.items() if k not in ("links", "reviewer_elements")}
            result.append(_row(anchor, number, count, element, allegation, by_event.get(event, ())))
        for (count, element), event in charge.get("reviewer_elements", {}).items():
            anchor = {k: v for k, v in charge.items() if k not in ("links", "reviewer_elements")}
            result.append(_row(anchor, None, count, element, charge["excerpt"], by_event.get(event, ())))
    return result


def _tokens(text):
    return set(re.findall(r"\b\w{3,}\b", text.casefold())) - _STOP


def stress_test_theory(matrix, theory):
    """Order potential challenges by explicit term overlap, without adjudicating them."""
    topics = _tokens(theory)
    branches, leads = [], []
    for row in matrix:
        leads.extend(dict(count=row["count"], element=row["element"], issue=gap,
                          charge_token=row["charge"]["support_token"]) for gap in row["gaps"])
        for entry in row["supporting"]:
            if not valid_anchor(entry) or entry["role"] != "discovery_production":
                continue
            terms = topics.intersection(_tokens(entry["excerpt"] + " " + row["element"]))
            if theory and not terms:
                continue
            rebuttals = [r for r in row["competing"] if r["role"] == "discovery_production" and valid_anchor(r)]
            branches.append(dict(count=row["count"], element=row["element"], attack=entry,
                                 rebuttals=rebuttals, shared_terms=sorted(terms)))
    branches.sort(key=lambda b: (-len(b["shared_terms"]), b["attack"]["support_token"]))
    if not branches:
        leads.append(dict(issue="No linked, verified production challenges matched. Review missing sources and links."))
    return dict(label="Potential challenges for review, ordered by shared words. No position is established.",
                branches=branches, leads=leads)


def _linked_spans(backend, matter, store, origins, links, gaps):
    """Resolve current full-unit citations even when a saved account displays a shorter excerpt."""
    bench = backend.bench
    service = bench.assertion_service(matter)
    valid = service.entities.validate_references(links)
    by_doc = defaultdict(lambda: defaultdict(list))
    for index, row in enumerate(links):
        if index not in valid:
            gaps.append("An attributed passage changed or is no longer available.")
            continue
        by_doc[row["document_id"]][row["chunk_id"]].append(row)

    for doc_id, origin in origins.items():
        role = origin["source_role"]
        if role != "charging_document" and doc_id not in by_doc:
            continue
        try:
            doc = store.get(doc_id)
            if doc.state != "ready" or doc.version_id != origin["version_id"]:
                raise ValueError("Unavailable source version.")
            backend.verify_original(matter.matter_id, doc_id)
            spans = []
            for ordinal, unit in enumerate(doc.iter_parsed_units(), 1):
                related = by_doc[doc_id].get(f"chunk-{ordinal}", ())
                if role != "charging_document" and not related:
                    continue
                citation = backend._unit_citation(matter, store, doc, ordinal, unit)
                span = _span(bench, matter, store, doc, citation)
                if (not valid_anchor(span) or span["excerpt_digest"] != unit.excerpt_digest
                        or citation.source_version_id != origin["version_id"]):
                    gaps.append(f"A passage in {doc.display_name} is empty, stale or contains instruction-like text.")
                    continue
                span.update(role=role, role_revision=origin["role_revision"], bates=citation.bates_label)
                if citation.evidence_kind == "transcript":
                    start = unit.start_ms if unit.start_ms is not None else unit.line_start
                    end = unit.end_ms if unit.end_ms is not None else unit.line_end
                    if start is not None and end is not None and end > start:
                        span["clip_ms"] = [start, end]
                if role == "charging_document":
                    existing = {(c, e) for _, c, e, _ in _charges(span)}
                    bound, reviewer_elements = {}, {}
                    for row in related:
                        key = _element(row["title"])
                        if key is None:
                            gaps.append("Link a charge using a count and element title.")
                            continue
                        if existing and key not in existing:
                            gaps.append("The event title does not match an element in the structured passage.")
                            continue
                        target = bound if key in existing else reviewer_elements
                        if key in target and target[key] != row["assertion_id"]:
                            target[key] = None
                            gaps.append("Multiple events claim the same element. Review their links.")
                        else:
                            target[key] = row["assertion_id"]
                    if not existing and not reviewer_elements:
                        gaps.append(f"Structure the allegations in {doc.display_name} · {citation.location}.")
                    spans.append(dict(span, links=bound, reviewer_elements=reviewer_elements))
                else:
                    for row in related:
                        name, _, recorded = row["attributed_to"].partition("|")
                        spans.append(dict(span, witness=name.strip(), recorded_at=recorded.strip(),
                                          event=row["assertion_id"], event_date=row["sort_date"],
                                          link_revision=row["revision"], stance=row["stance"]))
                    backend._remember_citation(citation)
            yield from spans
        except AssistantAccessError:
            raise
        except (ValueError, KeyError, OSError):
            gaps.append(f"Original or passage unavailable for source {doc_id}. Its support was withheld.")


def _missing_references(backend, matter_id, store, origins, records):
    """Test linked references against the selected discovery labels, including load-file ranges."""
    targets = [r for r in records if r["role"] == "discovery_production" and BATES_REFERENCE.search(r["excerpt"])]
    if not targets:
        return
    labels = BatesLabels()
    docs = (key for key, origin in origins.items() if origin["source_role"] == "discovery_production")
    for batch in batched(docs, 200):
        mapping = backend._document_bates_map(matter_id, batch)
        for key in batch:
            doc = store.documents.get(key)
            if doc and doc.state == "ready" and doc.version_id == origins[key]["version_id"]:
                labels.add(doc.display_name, doc.relative_path, mapping.get(key))
    for row in targets:
        row["missing"] = sorted({m.group() for m in BATES_REFERENCE.finditer(row["excerpt"])
                                 if not labels.contains(m.group(), m[1].upper() + m[2])})


def _confirmed_roles(backend, matter, records, links, gaps):
    events = {r["event"] for r in records if "event" in r}
    valid = backend.bench.assertion_service(matter).entities.validate_references
    for link in links:
        event = link["assertion_id"]
        if event not in events:
            continue
        for role in link.get("roles", ()):
            refs = role["references"]
            if role["identity_state"] != "current" or valid(refs) != frozenset(range(len(refs))):
                gaps.append(f"Recheck event {event}. A role or its supporting mentions changed or are unavailable.")
                continue
            for doc_id in sorted({r["document_id"] for r in refs}):
                backend.verify_original(matter.matter_id, doc_id)
            yield dict({k: v for k, v in role.items() if k != "references"},
                       event_title=link["title"], event_revision=link["revision"],
                       source_document_ids=sorted({r["document_id"] for r in refs}),
                       support_tokens=[r["support_token"] for r in refs])


def _assemble(backend, matter, store, inputs, *, theory="", witness=""):
    gaps = []
    records = list(_linked_spans(backend, matter, store, *inputs, gaps))
    _missing_references(backend, matter.matter_id, store, inputs[0], records)
    matrix = compile_matrix(records)
    drift = witness_drift(records, witness=witness)
    chapters = [draft_chapter(change) for change in drift["changes"]]
    refs = [{k: r[k] for k in ("document_id", "source_name", "source_version_id", "location", "excerpt_digest")}
            for r in records if r["role"] == "discovery_production"]
    if not matrix:
        gaps.append("No structured, current charging passage is available in this selection.")
    result = dict(label=_LABEL, matrix=matrix, stress=stress_test_theory(matrix, theory),
                  chapters=chapters, source_refs=refs, **drift)
    result["confirmed_roles"] = list(_confirmed_roles(backend, matter, records, inputs[1], gaps))
    result["gaps"].extend(gaps)
    return result


def _current(backend, matter_id, *, document_ids, theory, witness, include_edits, save=None):
    actor, workspace = backend.actor_id, backend.bench.workspace
    scope = authorize_matter(workspace, matter_id, actor)
    matter = require_scope(scope, workspace, matter_id, actor)
    store = backend.bench.source_store(matter)
    unit = workspace.entity_repository()
    with store.mutation_guard():
        with unit.reading(matter_id, actor):
            inputs = review_inputs(unit.connection, matter_id, document_ids)
        result = _assemble(backend, matter, store, inputs, theory=theory, witness=witness)
        # No document I/O or external processing occurs inside the write transaction.
        if save:
            with matter_unit_of_work(scope, workspace, matter_id, actor) as connection:
                if inputs != review_inputs(connection, matter_id, document_ids):
                    raise TrialConflict("The linked sources changed. Refresh trial review.")
                save(connection, result)
        else:
            with unit.reading(matter_id, actor):
                if inputs != review_inputs(unit.connection, matter_id, document_ids):
                    raise TrialConflict("The linked sources changed. Refresh trial review.")
                if include_edits:
                    restore_edits(unit.connection, matter_id, result, show_stale=document_ids is None and not witness)
        require_scope(scope, workspace, matter_id, actor)
    return result


def build_trial_review(backend, matter_id, *, document_ids=None, theory="", witness="", include_edits=False):
    """Read-only assistant and workbench projection. Private edits are opt-in for counsel only."""
    return _current(backend, matter_id, document_ids=document_ids, theory=theory,
                    witness=witness, include_edits=include_edits)


def edit_review(backend, matter_id, *, object_id, expected_revision, kind, body, ordinal,
                request_id, session_id, check_authority):
    workspace, actor = backend.bench.workspace, backend.actor_id

    def save(connection, review):
        check_authority()
        if kind == "element":
            row = next((r for r in review["matrix"] if r["element_id"] == object_id), None)
            if not row:
                raise TrialConflict("The evidence changed. Review this element again.")
            if body not in ASSESSMENTS or ordinal != 0:
                raise ValueError("Choose an assessment.")
            anchors = [row["charge"], *row["supporting"], *row["competing"]]
        elif kind == "chapter":
            chapter = next((c for c in review["chapters"] if c["chapter_id"] == object_id), None)
            if not chapter:
                raise TrialConflict("The accounts changed. Review this chapter again.")
            revise_chapter(chapter, ordinal, body, expected_revision=chapter["revision"])
            anchors = [chapter["questions"][i]["anchor"] for i in (0, 1)]
        else:
            raise ValueError("Choose a current element or chapter.")
        audit = workspace._append_audit_event_locked(
            actor_principal_id=actor, session_id=session_id, matter_id=matter_id, request_id=request_id,
            action="trial_review.save", outcome="success", object_type=kind, object_id=object_id)
        save_edit(connection, matter_id, actor, object_id=object_id, expected_revision=expected_revision,
                  kind=kind, ordinal=ordinal, body=body.strip(), anchors=anchors, updated_at=audit.occurred_at)
        check_authority()

    _current(backend, matter_id, document_ids=None, theory="", witness="", include_edits=False, save=save)


def import_trial_drafts(backend, matter_id, rows, document_map):
    """Rebind only unambiguous, matching questions. Never transfer assessments or overwrite a revision."""
    import uuid

    latest = {}
    for row in rows:
        if row["kind"] not in {"chapter", "imported_chapter"}:
            continue
        if (type(row["revision"]) is not int or row["revision"] <= 0
                or type(row["ordinal"]) is not int or not 0 <= row["ordinal"] < 4):
            raise ValueError("Invalid question revision.")
        key = (row["object_id"], row["ordinal"])
        if key not in latest or row["revision"] > latest[key]["revision"]:
            latest[key] = row
    if not latest:
        return 0
    workspace, actor = backend.bench.workspace, backend.actor_id
    saved = 0

    def save(connection, review):
        nonlocal saved
        candidates = defaultdict(list)
        for chapter in review["chapters"]:
            pair = [chapter["questions"][i]["anchor"] for i in (0, 1)]
            current = tuple((r["document_id"], r["original_sha256"], r["excerpt_digest"], r["location"],
                             r["witness"], r["recorded_at"], r["stance"]) for r in pair)
            candidates[current].append((chapter, pair))
        matches = defaultdict(list)
        for row in latest.values():
            refs = row["source_refs_json"]
            if not isinstance(refs, list) or len(refs) != 2:
                raise ValueError("The imported question lacks two source references.")
            prior = tuple((document_map.get(r["document_id"]), r["digest"], r["excerpt_digest"], r["location"],
                           r["attributed_to"], r["raw_date"], r["stance"]) for r in refs)
            matches[prior].append(row)
        for prior, edits in matches.items():
            if len(candidates[prior]) != 1 or len({row["object_id"] for row in edits}) != 1:
                continue
            chapter, pair = candidates[prior][0]
            for row in sorted(edits, key=lambda entry: entry["revision"]):
                revision = chapter["revision"]
                chapter = revise_chapter(chapter, row["ordinal"], row["body"], expected_revision=revision)
                event = workspace._append_audit_event_locked(
                    actor_principal_id=actor, session_id=None, matter_id=matter_id, request_id=uuid.uuid4().hex,
                    action="trial_review.import_draft", outcome="success", object_type="chapter", object_id=chapter["chapter_id"])
                save_edit(connection, matter_id, actor, object_id=chapter["chapter_id"],
                          expected_revision=revision, kind="imported_chapter", ordinal=row["ordinal"],
                          body=row["body"].strip(), anchors=pair, updated_at=event.occurred_at)
                saved += 1

    _current(backend, matter_id, document_ids=None, theory="", witness="", include_edits=False, save=save)
    return saved
