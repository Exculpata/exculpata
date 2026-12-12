"""Exercise the same scoped read contracts used by the live assistant and dossier."""
import io
import zipfile

import pytest

from case_intelligence.case_assistant_tools import AssistantAccessError, MatterToolRuntime
from case_intelligence.source_roles import SourceRoleService
from tests.singularity_case import productions
from tests.test_trial_review import linked as linked


def test_assistant_uses_attested_links_and_excludes_background(linked):
    _, backend, matter, citations = linked
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend)
    result = runtime.invoke("stress_test_theory", {"theory": "van"})
    assert result["stress"]["branches"][0]["attack"]["excerpt"] == "A red van arrived."
    assert {s.document_id for s in runtime.inspected_refs} == {s.document_id for s in citations[1:3]}
    assert "Private hypothesis" not in str(result)
    limited = MatterToolRuntime(matter.matter_id, backend.actor_id, backend,
                                allowed_document_ids=frozenset([citations[0].document_id]))
    assert not limited.invoke("stress_test_theory", {})["stress"]["branches"]
    for tool in ("stress_test_theory", "solve_movement", "compare_productions", "reconcile_flows"):
        with pytest.raises(AssistantAccessError):
            limited.invoke(tool, {"document_ids": [citations[1].document_id]})
    with pytest.raises(AssistantAccessError):
        limited.invoke("inspect_artifact", {"document_id": citations[1].document_id})


def test_dossier_original_selection_and_stale_export(linked):
    client, backend, matter, _ = linked
    base = f"/matters/{matter.slug}/dossier"
    response = client.get(base, headers={"Accept": "application/json"})
    assert response.status_code == 200 and "Private hypothesis" not in response.text
    item = response.json()["candidates"][0]
    result = client.post(base + "/appendix", data={"selected": item["id"]})
    assert result.status_code == 200
    with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
        assert item["sha256"].encode() in archive.read("appendix.csv")
        assert b"Private hypothesis" not in archive.read("appendix.md")
    assert client.post(base + "/appendix", data={"selected": "0"*64}).status_code == 409
    assert "Review dossier" in client.get(base).text


def test_dossier_uses_real_movement_wires_and_reviewable_proposals(linked):
    client, backend, matter, _ = linked
    bench = backend.bench
    store = bench.source_store(matter)
    _, first, second, _ = productions(multimedia=False)
    from tests.test_review_tools import CleanScanner
    store.malware_scanner = CleanScanner()
    docs = []
    for name in ("wires.csv", "movement.csv", "positions.csv"):
        doc, _ = store.store_stream(name, "text/csv", io.BytesIO((first | second)[name]))
        bench._ensure_source_organizations(matter, store)
        SourceRoleService(bench.workspace).update(matter.matter_id, backend.actor_id,
            store.action_token(doc), expected_revision=0, source_role="discovery_production", request_id="tables")
        docs.append(doc.document_id)
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend)
    movement = runtime.invoke("solve_movement", {"document_ids": [docs[1]]})
    assert len(movement["proofs"]) == 1 and movement["unresolved"]
    flows = runtime.invoke("reconcile_flows", {"document_ids": [docs[0], docs[2]]})
    assert flows["cycles"] and flows["receipts"]
    path = f"/matters/{matter.slug}/dossier"
    data = client.get(path, headers={"Accept": "application/json"}).json()
    assert data["movement"]["proofs"] and data["flows"]["cycles"]
    assert any(item["section"] == "Travel bounds" for item in data["candidates"])


def test_sweep_can_resume_a_checkpoint_and_fences_stale_actions(linked, monkeypatch):
    from time import monotonic, sleep

    client, backend, matter, _ = linked
    path = f"/matters/{matter.slug}/dossier"
    before = client.get(path, headers={"Accept": "application/json"}).json()
    sweep = backend.bench.review_sweep

    def action(name, generation, budget=1):
        return client.post(path + "/sweep", data=dict(action=name, generation=generation, budget=budget),
                           follow_redirects=False).status_code

    def settled():
        deadline = monotonic() + 30
        while monotonic() < deadline:
            result = sweep.status(matter.matter_id, backend.actor_id, before["basis"])
            if result["state"] != "running":
                return result
            sleep(0.05)
        pytest.fail("Review did not reach a checkpoint.")

    assert action("start", 0) == 303
    first = settled()
    assert first["state"] == "paused" and len(first["proposals"]) == 1
    outline, = first["proposals"][0]["proposal"]["review"]["outlines"]
    assert len(outline["questions"]) == 4
    assert outline["chapter_id"] in client.get(path).text
    assert action("cancel", 0) == 409
    from case_intelligence.artifact_inspection import _gap
    with monkeypatch.context() as pending:
        pending.setattr(backend.bench.artifact_inspection, "_result",
                        lambda key, **kwargs: _gap(key, "inspection_pending", "pending"))
        assert action("resume", 1, 10) == 303
        waiting = settled()
        assert waiting["state"] == "paused"
        assert [r["proposal"]["tool"] for r in waiting["proposals"]] == ["stress_test_theory", "compare_productions"]
    assert action("resume", 2, 10) == 303
    finished = settled()
    assert finished["state"] == "complete"
    assert finished["proposals"][:1] == first["proposals"]
    assert len(finished["proposals"]) == len(before["agenda"])
    assert "Private hypothesis" not in str(finished)
    assert action("start", 3) == 303
    assert settled()["state"] == "paused"
    assert action("cancel", 4) == 303
    assert settled()["state"] == "cancelled"
    assert action("resume", 5) == 409
    assert not sweep.status(matter.matter_id, backend.actor_id, "changed")["proposals"]
    assert client.get(path, headers={"Accept": "application/json"}).json()["review"] == before["review"]


def test_package_limit_precedes_multipart_parsing(linked):
    from case_intelligence.portable_matter import MAX_PACKAGE_BYTES

    client, _, _, _ = linked
    response = client.post("/matters/restore-package", content=b"",
                           headers={"Content-Length": str(MAX_PACKAGE_BYTES + 2 * 1024**2)})
    assert response.status_code == 413
