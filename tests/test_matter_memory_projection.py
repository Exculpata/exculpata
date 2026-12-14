"""Context controls across the existing dossier, Assistant, trial review and Reports."""
from __future__ import annotations

from contextlib import closing
import json

import pytest

from case_intelligence.case_assistant_tools import MatterToolRuntime
from case_intelligence.report_compilation import compile_report
from case_intelligence.report_materials import snapshot_report_materials
from case_intelligence.store_records import WorkspaceProblem
from case_intelligence.trial_theory import build_trial_review
from tests.test_entity_workspace import setup
from tests.test_matter_notebook import ACTOR
from tests.test_trial_review import linked as linked


def _confirmed(linked):
    _, backend, matter, (_, call, *_) = linked
    service = backend.bench.assertion_service(matter)
    key, actor = matter.matter_id, backend.actor_id
    entity = service.entities.create(key, actor, display_name="Rae Vale", aliases="R. Vale\nRV",
                                     status="confirmed", support=call.support_token)
    event = service.create(key, actor, title="Arrival", statement="Check the recorded arrival.",
                           raw_date="Early afternoon", record_type="event", status="confirmed",
                           attributed_to="Signed account", support=call.support_token,
                           roles=[dict(entity_id=entity["entity_id"], expected_revision=1, role="speaker")])
    service.entities.create(key, actor, display_name="Possible duplicate", status="suggested")
    return entity, event, call


def test_current_confirmations_supply_real_citations_and_roles_without_identity_inference(linked):
    from case_intelligence.matter_memory import project_memory

    _, backend, matter, _ = linked
    entity, event, call = _confirmed(linked)
    key, actor, bench = matter.matter_id, backend.actor_id, backend.bench
    view = project_memory(bench.workspace, key, actor)
    assert view["confirmed"][0]["entity_id"] == entity["entity_id"]
    assert view["confirmed"][0]["evidence"] is False
    row = next(x for x in view["events"] if x["assertion_id"] == event["assertion_id"])
    assert row["roles"][0]["entity_id"] == entity["entity_id"]
    assert row["accounts"][0]["attributed_to"] == "Signed account"
    assert row["accounts"][0]["support_token"] == call.support_token
    review = build_trial_review(backend, key)
    role, = review["confirmed_roles"]
    assert role["aliases"] == ["R. Vale", "RV"] and role["role"] == "speaker"
    assert role["assertion_id"] == event["assertion_id"] and role["evidence"] is False
    assert all(ch["witness"] != "Rae Vale" for ch in review["chapters"])
    assert "Possible duplicate" not in json.dumps(review)
    assert not build_trial_review(backend, key, document_ids=frozenset())["confirmed_roles"]
    runtime = MatterToolRuntime(key, actor, backend, allowed_document_ids=frozenset([call.document_id]))
    received = runtime.invoke("get_case_knowledge", {"section": "entities"})
    named, = received["entities"]
    assert named["aliases"] == role["aliases"] and named["evidence"] is False
    assert named["source_document_ids"] == [call.document_id] and not runtime.inspected_refs
    excluded = MatterToolRuntime(key, actor, backend, allowed_document_ids=frozenset())
    assert not excluded.invoke("get_case_knowledge", {"section": "all"})["entities"]


def test_report_human_annotations_and_verified_support_remain_separate(linked):
    _, backend, matter, _ = linked
    entity, event, call = _confirmed(linked)
    bench, actor = backend.bench, backend.actor_id
    with bench.source_store(matter).mutation_guard(), bench.workspace._lock:
        items = snapshot_report_materials(bench, matter, actor, ("memory:confirmed", "memory:events"))
    assert {x.material_id for x in items} == {entity["entity_id"], event["assertion_id"]}
    assert all(x.origin == "human_review" and x.review_status == "confirmed" for x in items)
    assert all(x.citations[0]["support_token"] == call.support_token for x in items)
    assert any("R. Vale" in x.text and "RV" in x.text for x in items)
    assert any("speaker" in x.text and "Signed account" in x.text for x in items)
    assert all(x.citations[0]["excerpt"] == "A red van arrived." for x in items)
    draft = compile_report("timeline", "", items, None)
    assert "Possible duplicate" not in str(draft)
    assert "Rae Vale" in str(draft) and "Signed account" in str(draft)


def test_changed_identity_invalidates_role_even_after_new_confirmation(linked):
    from case_intelligence.matter_memory import MemoryConflict, project_memory

    _, backend, matter, _ = linked
    entity, event, _ = _confirmed(linked)
    mid, actor, bench = matter.matter_id, backend.actor_id, backend.bench
    view = project_memory(bench.workspace, mid, actor)
    bench.entity_service(matter).update(mid, actor, entity["entity_id"], display_name="Other Vale",
                                        aliases="R. Vale", status="confirmed", expected_revision=1)
    with pytest.raises(MemoryConflict):
        project_memory(bench.workspace, mid, actor, expected_revision=view["revision"])
    review = build_trial_review(backend, mid)
    assert not review["confirmed_roles"]
    assert any(event["assertion_id"] in gap for gap in review["gaps"])
    with bench.source_store(matter).mutation_guard(), bench.workspace._lock, pytest.raises(WorkspaceProblem):
        snapshot_report_materials(bench, matter, actor, ("memory:events",))


def test_dossier_selects_a_revision_and_escapes_untrusted_context(linked):
    client, backend, matter, _ = linked
    key, actor, workspace = matter.matter_id, backend.actor_id, backend.bench.workspace
    workspace.update_matter_purpose(key, actor, objective="Arrival", background="Private orientation",
                                    expected_revision=0, request_id="memory-orientation")
    workspace.create_notebook_item(key, actor, item_type="note", title="Open question", status="needs_review",
                                   body="<script>synthetic()</script>")
    path = f"/matters/{matter.slug}/dossier"
    headers = {"Accept": "application/json"}
    memory = client.get(path, params={"memory": "notes"}, headers=headers).json()["memory"]
    assert "purpose" not in memory and memory["notes"][0]["evidence"] is False
    html = client.get(path, params={"memory": "notes"}).text
    assert "&lt;script&gt;synthetic()" in html and "<script>synthetic()" not in html
    assert "Private orientation" not in html
    workspace.create_notebook_item(key, actor, item_type="note", title="Arrival", status="needs_review", body="Again")
    params = dict(memory="notes", memory_revision=memory["revision"])
    assert client.get(path, params=params, headers=headers).status_code == 409
    assert client.get(path, params={"memory": "credentials"}, headers=headers).status_code == 400


def test_empty_selection_and_exact_pagination_do_not_silently_enable_other_memory(tmp_path):
    from case_intelligence.matter_memory import project_memory

    workspace, matter, entities = setup(tmp_path)
    key = matter.matter_id
    with closing(workspace):
        for i in range(7):
            entities.create(key, ACTOR, display_name=f"Elm {i}", status="confirmed")
        full = project_memory(workspace, key, ACTOR)
        assert not set(full["included"]) & project_memory(workspace, key, ACTOR, include=set()).keys()
        pages = [project_memory(workspace, key, ACTOR, include={"confirmed"}, limit=3,
                                offset=offset, expected_revision=full["revision"]) for offset in (0, 3, 6)]
        assert [x for part in pages for x in part["confirmed"]] == full["confirmed"]
        assert [part["next_offset"] for part in pages] == [3, 6, None]
        assert all(part["totals"] == {"confirmed": 7} for part in pages)
        for bad in ("notes", ["fake"], [None], [True]):
            with pytest.raises(ValueError):
                project_memory(workspace, key, ACTOR, include=bad)
        with pytest.raises(ValueError):
            project_memory(workspace, key, ACTOR, include={"candidates"}, exclude={"candidates"})


def test_shared_alias_cannot_pick_the_first_identity_or_expand_other_names(linked):
    _, backend, matter, (_, call, *_) = linked
    mid, actor = matter.matter_id, backend.actor_id
    for name in ("Elm June", "Elm July"):
        backend.bench.entity_service(matter).create(mid, actor, display_name=name, aliases="Juniper",
                                                     status="confirmed", support=call.support_token)
    runtime = MatterToolRuntime(mid, actor, backend)
    for tool in ("get_evidence_graph", "cross_reference_entity"):
        value = runtime.invoke(tool, {"name_query": "Juniper"})
        assert not value["entity_id"] and value["gaps"]
        assert "Elm June" not in str(value) and "Elm July" not in str(value)


def test_scoped_graph_does_not_republish_hidden_identity_fields_or_unrelated_turns(linked):
    _, backend, matter, _ = linked
    row, _, _ = _confirmed(linked)
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend, allowed_document_ids=frozenset())
    graph = runtime.invoke("get_evidence_graph", {"entity_id": row["entity_id"]})
    assert not graph["neighborhood"]["records"]
    assert "Rae Vale" not in str(graph) and "R. Vale" not in str(graph)
    refs = runtime.invoke("cross_reference_entity", {"entity_id": row["entity_id"]})
    assert not refs["terms_searched"] and not refs["source_refs"]
