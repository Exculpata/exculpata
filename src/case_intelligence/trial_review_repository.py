"""Projection and revision-checked edits on the application's authorized SQLite connection."""
import json

from .matter_memory import event_roles, reviewed_mentions


class TrialConflict(ValueError):
    """Either the displayed sources or another reviewer's changes need a fresh read."""


def review_inputs(connection, matter_id, document_ids):
    origins = {
        row["document_id"]: dict(row)
        for row in connection.execute(
            "SELECT o.document_id, o.source_role, o.role_revision, c.version_id "
            "FROM workbench_source_organization o LEFT JOIN workbench_source_catalog c "
            "ON o.matter_id=c.matter_id AND o.document_id=c.document_id "
            "WHERE o.matter_id=? AND o.source_role IN ('charging_document','discovery_production') "
            "ORDER BY o.document_id", (matter_id,))
        if document_ids is None or row["document_id"] in document_ids
    }
    links = [
        dict(row) for row in connection.execute(
            "SELECT a.account_id, a.assertion_id, a.document_id, a.source_version_id, "
            "a.source_name, a.location, a.unit_number, a.chunk_id, a.excerpt_digest, "
            "a.excerpt, a.support_token, a.stance, a.attributed_to, "
            "r.title, r.sort_date, r.revision, r.status FROM workbench_assertion_account a "
            "JOIN workbench_assertion r ON r.matter_id=a.matter_id AND r.assertion_id=a.assertion_id "
            "WHERE a.matter_id=? AND r.record_type='event' AND r.status<>'dismissed' "
            "ORDER BY a.assertion_id, a.account_id",
            (matter_id,))
        if row["document_id"] in origins
    ]
    # Store role inputs once per event, not once per account. The complete
    # snapshot participates in the dossier fingerprint and pre-save recheck.
    seen = set()
    for link in links:
        key = link["assertion_id"]
        if key in seen or link["status"] != "confirmed":
            continue
        seen.add(key)
        roles = event_roles(connection, matter_id, key)
        for role in roles:
            mentions = [dict(row) for row in connection.execute(
                "SELECT * FROM workbench_entity_mention WHERE matter_id=? AND entity_id=? "
                "ORDER BY mention_id", (matter_id, role["entity_id"]))]
            refs = reviewed_mentions(mentions)
            if document_ids is not None and (not refs or len(refs) != len(mentions) or
                                            any(r["document_id"] not in origins for r in refs)):
                role["identity_state"] = "outside selection"
            role["references"] = refs
        link["roles"] = roles
    return origins, links


def restore_edits(connection, matter_id, review, *, show_stale):
    chapters = {c["chapter_id"]: c for c in review["chapters"]}
    elements = {r["element_id"]: r for r in review["matrix"]}
    stale = set()
    for record in connection.execute(
        "SELECT object_id,kind,revision,ordinal,body FROM workbench_trial_review WHERE matter_id=? "
        "ORDER BY object_id,revision", (matter_id,)
    ):
        target = (elements if record["kind"] == "element" else chapters).get(record["object_id"])
        if target is None:
            stale.add(record["object_id"])
            continue
        target["revision"] = record["revision"]
        if record["kind"] == "element":
            target["assessment"] = record["body"]
        else:
            target["questions"][record["ordinal"]].update(
                question=record["body"], imported=record["kind"] == "imported_chapter",
            )
    if stale and show_stale:
        review["gaps"].append(f"{len(stale)} saved reviews have no current match. Check changed sources and links.")


def save_edit(connection, matter_id, actor_id, *, object_id, kind, expected_revision,
              ordinal, body, anchors, updated_at):
    revision = connection.execute(
        "SELECT COALESCE(MAX(revision),0) FROM workbench_trial_review WHERE matter_id=? AND object_id=?",
        (matter_id, object_id),
    ).fetchone()[0]
    if type(expected_revision) is not int or expected_revision != revision:
        raise TrialConflict("Another reviewer saved a change. Check the current revision before saving again.")
    refs = [dict(document_id=row["document_id"], source_version_id=row["source_version_id"],
                 source_name=row["source_name"], location=row["location"], digest=row["original_sha256"],
                 excerpt_digest=row["excerpt_digest"], support_token=row["support_token"],
                 attributed_to=row.get("witness", ""), raw_date=row.get("recorded_at", ""),
                 stance=row.get("stance", ""))
            for row in anchors]
    connection.execute(
        "INSERT INTO workbench_trial_review "
        "(matter_id,object_id,kind,revision,ordinal,body,source_refs_json,updated_by,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (matter_id, object_id, kind, revision + 1, ordinal, body,
         json.dumps(refs, sort_keys=True), actor_id, updated_at),
    )
    connection.execute("UPDATE workbench_matter SET updated_at=? WHERE matter_id=?", (updated_at, matter_id))
