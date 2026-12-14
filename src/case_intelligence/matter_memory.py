"""A read-only view of saved context. Source checks belong to each destination.

Read one authorized SQLite snapshot. The receipt binds all eligible records,
including sections not displayed on this page. Nothing is cached or written.
"""
from __future__ import annotations

from hashlib import sha256
import json

from .matter_authority import authorize_matter, require_scope
from .sqlite_store import read_rows
from .store_records import WorkspaceProblem


SECTIONS = {
    "purpose": "Matter purpose",
    "notes": "Active notebook entries",
    "confirmed": "Confirmed entities and aliases",
    "candidates": "Unconfirmed identities",
    "events": "Events and attributed accounts",
    "assertions": "Assertions",
    "questions": "Saved questions",
    "findings": "Recorded machine findings",
    "deltas": "Saved production comparisons",
    "decisions": "Reviewer decisions",
    "gaps": "Recorded gaps and review needs",
}


class MemoryConflict(WorkspaceProblem):
    """Saved work changed between reads."""


def _sections(values):
    if not isinstance(values, (list, tuple, set, frozenset)) or any(
        type(key) is not str or key not in SECTIONS for key in values
    ):
        raise ValueError("Choose known sections of saved work.")
    return set(values)


def reviewed_mentions(mentions):
    """Never inherit confirmation from an entity for an extracted occurrence."""
    return [r for r in mentions if r["review_status"] == "confirmed" or
            (r["origin"] != "extraction" and r["review_status"] == "needs_review")]


def entity_context(repository, matter_id, *, confirmed_only=False):
    """Caller owns the authorized workspace snapshot."""
    clause = "status='confirmed'" if confirmed_only else "status<>'dismissed'"
    for raw in read_rows(
        repository.connection,
        f"SELECT * FROM workbench_entity WHERE matter_id=? AND {clause} "
        "ORDER BY display_name COLLATE NOCASE,entity_id",
        (matter_id,),
    ):
        row = repository.record(raw)
        del row["notebook_snapshot"]
        row["mentions"] = repository.mentions(matter_id, row["entity_id"])
        row["evidence"] = False
        row["classification"] = "human confirmation" if row["status"] == "confirmed" else "unconfirmed"
        yield row


def event_roles(connection, matter_id, assertion_id):
    """Only the exact revision selected by a human can name a current role."""
    rows = read_rows(
        connection,
        "SELECT a.*,e.aliases_json, CASE WHEN e.entity_id IS NULL THEN 'missing' "
        "WHEN e.revision<>a.entity_revision OR e.display_name<>a.display_name "
        "OR e.entity_type<>a.entity_type THEN 'changed' "
        "WHEN e.status='confirmed' THEN 'current' ELSE 'unconfirmed' END state "
        "FROM workbench_assertion_role a LEFT JOIN workbench_entity e "
        "ON e.matter_id=a.matter_id AND e.entity_id=a.entity_id "
        "WHERE a.matter_id=? AND a.assertion_id=? ORDER BY a.created_at,a.role_id",
        (matter_id, assertion_id),
    )
    return [dict(role_id=r["role_id"], role=r["role"], entity_id=r["entity_id"],
                 entity_revision=r["entity_revision"], assertion_id=assertion_id,
                 created_by=r["created_by"], created_at=r["created_at"], evidence=False,
                 identity_state=r["state"], display_name=r["display_name"] if r["state"] == "current" else "",
                 aliases=json.loads(r["aliases_json"]) if r["state"] == "current" else [])
            for r in rows]


def assertion_context(repository, matter_id, *, confirmed_events_only=False):
    """Read each link as saved, including conflicting accounts and stale roles."""
    clause = "status='confirmed' AND record_type='event'" if confirmed_events_only else "status<>'dismissed'"
    for raw in read_rows(
        repository.connection,
        f"SELECT * FROM workbench_assertion WHERE matter_id=? AND {clause} "
        "ORDER BY sort_date,title COLLATE NOCASE,assertion_id",
        (matter_id,),
    ):
        key = raw["assertion_id"]
        yield dict(raw, evidence=False, classification="human annotation",
                   roles=event_roles(repository.connection, matter_id, key),
                   accounts=repository.accounts(matter_id, key))


def _knowledge(workspace, mid):
    purpose = workspace._matter_purpose_service()
    purpose.require_active(mid)
    yield "purpose", dict(purpose.get(mid), evidence=False, classification="reviewer orientation")
    for raw in read_rows(
        workspace.connection,
        "SELECT * FROM workbench_notebook_item WHERE matter_id=? AND status<>'dismissed' "
        "ORDER BY is_pinned DESC,updated_at DESC,item_id",
        (mid,),
    ):
        row = dict(raw)
        row.pop("dedupe_key")
        refs = read_rows(
            workspace.connection,
            "SELECT * FROM workbench_notebook_reference WHERE matter_id=? AND item_id=? ORDER BY ordinal",
            (mid, raw["item_id"]),
        )
        row["references"] = [dict(ref) for ref in refs]
        yield "notes", dict(row, evidence=False, classification="saved notebook context")
    for row in entity_context(workspace.entity_repository(), mid):
        yield "confirmed" if row["status"] == "confirmed" else "candidates", row
        if row["status"] == "disputed":
            yield "gaps", dict(origin="disputed identity", entity_id=row["entity_id"], revision=row["revision"])
    for row in assertion_context(workspace.assertion_repository(), mid):
        yield "events" if row["record_type"] == "event" else "assertions", row
        problems = [f"Role {r['role_id']} · {r['identity_state']}" for r in row["roles"]
                    if r["identity_state"] != "current"]
        if not row["accounts"]:
            problems.append("No saved supporting account.")
        if row["status"] == "disputed":
            problems.append("Disputed by a reviewer.")
        for problem in problems:
            yield "gaps", dict(origin=row["record_type"], assertion_id=row["assertion_id"],
                               revision=row["revision"], text=problem)


def _answer(payload, source, *, verify_answer=None):
    # Revalidate saved claims and receipts against live originals when a live
    # verifier is supplied; withhold invalidated answers into explicit gaps.
    assistant = payload.get("case_assistant") or {}
    claims = payload.get("claims", [])
    receipts = assistant.get("receipts", [])
    if verify_answer is not None and (claims or receipts or assistant.get("proof_bundle")):
        if not verify_answer(payload):
            yield "gaps", dict(
                source, kind="stale_proof",
                detail="Evidence changed or is unavailable. Saved findings and receipts were withheld pending fresh review.",
            )
            for key in ("missing_information", "limitation", "verification_notice"):
                if payload.get(key):
                    yield "gaps", dict(source, kind=key, detail=payload[key])
            for key in ("gaps", "competing_accounts"):
                for gap in assistant.get(key, []):
                    yield "gaps", dict(source, kind=key, detail=gap)
            return
    for index, claim in enumerate(claims):
        if claim.get("citations"):
            yield "findings", dict(source, ordinal=index, claim=claim, classification="machine finding")
        else:
            yield "gaps", dict(source, ordinal=index, text="Saved claim lacks source references.")
    for key in ("missing_information", "limitation", "verification_notice"):
        if payload.get(key):
            yield "gaps", dict(source, kind=key, detail=payload[key])
    for receipt in receipts:
        yield "findings", dict(source, classification="saved calculation", receipt=receipt)
    for key in ("gaps", "competing_accounts"):
        for gap in assistant.get(key, []):
            yield "gaps", dict(source, kind=key, detail=gap)


def _raw_answers(db, mid, actor):
    messages = read_rows(
        db,
        "SELECT m.message_id,m.conversation_id,m.created_at,m.role,m.content,m.payload_json "
        "FROM workbench_message m JOIN workbench_conversation c ON c.conversation_id=m.conversation_id "
        "JOIN workbench_conversation_organization o ON o.conversation_id=c.conversation_id "
        "WHERE c.matter_id=? AND o.state='active' ORDER BY m.conversation_id,m.ordinal",
        (mid,),
    )
    jobs = read_rows(
        db,
        "SELECT job_id,question,result_json,updated_at FROM workbench_research_job "
        "WHERE matter_id=? AND actor_id=? AND state='succeeded' ORDER BY job_id",
        (mid, actor),
    )
    return [dict(r) for r in messages], [dict(r) for r in jobs]


def _expand_answers(messages, jobs, actor, *, verify_answer=None):
    for raw in messages:
        source = dict(origin="conversation", message_id=raw["message_id"],
                      conversation_id=raw["conversation_id"], created_at=raw["created_at"])
        if raw["role"] == "user":
            yield "questions", dict(source, text=raw["content"])
        else:
            yield from _answer(json.loads(raw["payload_json"]), source, verify_answer=verify_answer)
    for raw in jobs:
        source = dict(origin="research", job_id=raw["job_id"], updated_at=raw["updated_at"], actor_id=actor)
        yield "questions", dict(source, text=raw["question"])
        result = json.loads(raw["result_json"])
        yield from _answer(result.get("answer") or {}, source, verify_answer=verify_answer)
        for index, step in enumerate(result.get("passes", [])):
            yield from _answer(step.get("answer") or {}, dict(source, pass_number=index + 1),
                               verify_answer=verify_answer)
        for gap in result.get("gaps", []):
            yield "gaps", dict(source, detail=gap)


def _reviews(db, mid, actor):
    for raw in read_rows(
        db,
        "SELECT t.* FROM workbench_trial_review t WHERE t.matter_id=? AND t.revision=("
        "SELECT MAX(r.revision) FROM workbench_trial_review r WHERE r.matter_id=t.matter_id "
        "AND r.object_id=t.object_id) ORDER BY object_id",
        (mid,),
    ):
        row = dict(raw)
        row["source_refs"] = json.loads(row.pop("source_refs_json"))
        yield "decisions", dict(row, origin="trial review", classification="reviewer edit")
    for raw in read_rows(
        db,
        "SELECT d.run_id,d.document_id,d.source_version_id,d.human_decision,d.human_note,"
        "d.reviewed_by,d.reviewed_at,d.machine_decision,d.citations_json "
        "FROM workbench_review_decision d JOIN workbench_review_run r "
        "ON r.matter_id=d.matter_id AND r.run_id=d.run_id "
        "WHERE d.matter_id=? AND r.actor_id=? AND d.human_decision<>'' ORDER BY d.run_id,d.ordinal",
        (mid, actor),
    ):
        row = dict(raw)
        row["citations"] = json.loads(row.pop("citations_json"))
        yield "decisions", dict(row, origin="source review", classification="reviewer decision")
    for raw in read_rows(
        db,
        "SELECT * FROM workbench_review_sweep WHERE matter_id=? AND actor_id=?",
        (mid, actor),
    ):
        source = dict(raw, origin="review sweep", classification="recorded machine proposal")
        for step in json.loads(source.pop("checkpoint")).get("proposals", []):
            proposal = step["proposal"]
            context = dict(source, step=step["step"], tool=proposal["tool"], source_refs=proposal["source_refs"])
            if proposal["tool"] == "compare_productions":
                yield "deltas", dict(context, review=proposal.get("review", {}))
            for gap in proposal.get("gaps", []):
                yield "gaps", dict(context, detail=gap)


def project_memory(workspace, matter_id, actor_id, *, include=None, exclude=(), expected_revision=None,
                   offset=0, limit=None, verify_answer=None):
    """Apply a common page window per selected section. Purpose is a singleton."""
    scope = authorize_matter(workspace, matter_id, actor_id)
    omit = _sections(exclude)
    wanted = set(SECTIONS) - omit if include is None else _sections(include)
    if wanted & omit or type(offset) is not int or offset < 0 or (
        limit is not None and (type(limit) is not int or not 1 <= limit <= 100)
    ):
        raise ValueError("Choose disjoint sections and a valid page.")
    counts = {key: 0 for key in SECTIONS if key in wanted}
    view = {key: [] for key in counts}
    stop = offset + limit if limit is not None else None
    receipt = sha256(json.dumps(["matter-memory-v1", matter_id, actor_id]).encode())
    try:
        # Read one consistent SQLite snapshot under lock, then release the global
        # workspace lock before proof replay, JSON canonicalization, and hashing.
        with workspace.entity_repository().reading(matter_id, actor_id):
            knowledge = list(_knowledge(workspace, matter_id))
            raw_messages, raw_jobs = _raw_answers(workspace.connection, matter_id, actor_id)
            reviews = list(_reviews(workspace.connection, matter_id, actor_id))
        records = [
            *knowledge,
            *_expand_answers(raw_messages, raw_jobs, actor_id, verify_answer=verify_answer),
            *reviews,
        ]
        for key, record in records:
            record["evidence"] = False
            data = json.dumps([key, record], sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
            receipt.update(len(data).to_bytes(8, "big"))
            receipt.update(data)
            if key not in counts:
                continue
            index = counts[key]
            counts[key] += 1
            if key == "purpose":
                view[key] = record
            elif offset <= index and (stop is None or index < stop):
                view[key].append(record)
    except KeyError:
        require_scope(scope, workspace, matter_id, actor_id)
        raise WorkspaceProblem("A saved record is incomplete or unavailable.") from None
    require_scope(scope, workspace, matter_id, actor_id)
    revision = receipt.hexdigest()
    if expected_revision is not None and expected_revision != revision:
        raise MemoryConflict("Saved work changed. Refresh and review the current selection.")
    more = stop is not None and any(total > stop for total in counts.values())
    return dict(view, included=list(counts), excluded=[key for key in SECTIONS if key not in wanted],
                revision=revision, totals=counts, offset=offset, next_offset=stop if more else None)
