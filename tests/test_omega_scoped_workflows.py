"""Exercise persisted controller and worker state independently of the UI presentation."""
from pathlib import Path
import re
import threading
import time
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
import pytest

from case_intelligence.generation import UnavailableGenerator
from case_intelligence.managed_storage import StoragePolicy
from case_intelligence.workbench import create_workbench_app
from tests import review_scenarios as review
from tests import routing_scenarios as route
from tests import workspace_scenarios as space
from tests.source_echo import SynthesisEcho
from tests.test_briefing import ready
from tests.test_one_box_routes import submit

ACTOR = space.ACTOR


def client_at(root: Path, model=None, *, background=False):
    app = create_workbench_app(root / "runtime", auth_mode="test", learned_retrieval=False,
        generator=model or UnavailableGenerator(), background_ingestion=background,
        ingestion_workers=1, storage_policy=StoragePolicy(reserve_bytes=0))
    return TestClient(app)


def test_inspection_cannot_admit_background_work_while_index_is_held(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_BRIEFING", "1")
    monkeypatch.setenv("CASE_INTELLIGENCE_AUTOMATIC_DISCOVERY", "1")
    release, entered = threading.Event(), threading.Event()
    with client_at(tmp_path, background=True) as client:
        bench = client.app.state.workbench
        try:
            matter = space.seed_waiting(bench, release, entered)
            assert entered.wait(20)
            assert bench.workspace.matter_readiness(matter.matter_id).processing_count > 0
            for destination in ("home", "setup", "research"):
                page = client.get(f"/matters/{matter.slug}/{destination}")
                assert page.status_code == 200
                assert space.work_counts(bench, matter) == (0, 0, 0)
        finally:
            release.set()
        ready(bench, matter)
        assert bench.workspace.matter_readiness(matter.matter_id).searchable_count == 3
        assert space.work_counts(bench, matter) == (0, 0, 0)


def test_equal_activity_destinations_do_not_merge_or_requeue_failed_answers(tmp_path):
    with client_at(tmp_path) as client:
        bench = client.app.state.workbench
        matter = space.mixed_jobs(bench)
        counts = space.work_counts(bench, matter)
        assert counts[1:] == (3, 3)
        for _ in range(2):
            response = client.get("/activity", params={"matter": matter.slug})
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            rows = re.findall(r'<a [^>]*href="([^"]+)" data-activity-action="([^"]+)">(.*?)</a>', response.text, re.S)
            answers = [(href, key) for href, key, body in rows if "Focused answer" in body]
            assert len(answers) == len({key for _, key in answers}) == 3
            assert len({href for href, _ in answers}) == 1
            assert space.work_counts(bench, matter) == counts
            assert len(bench.workspace.research_jobs(matter.matter_id, ACTOR)) == 3


def test_reopened_support_cannot_jump_between_similarly_named_notebooks(tmp_path):
    with client_at(tmp_path) as client:
        bench = client.app.state.workbench
        root, conversation, support = space.long_history(bench)
        other = space.long_notes(bench)
    with client_at(tmp_path) as client:
        bench = client.app.state.workbench
        matter = bench.matter(root.split("/")[-1], ACTOR)
        assert len(bench.workspace.all_notebook_items(matter.matter_id, ACTOR)) == 32
        assert len(bench.workspace.all_notebook_items(other.matter_id, ACTOR)) == 20
        assert len(bench.workspace.messages(matter.matter_id, conversation)) == 32
        page = client.get(root, params={"conversation": conversation, "support": support})
        assert page.status_code == 200 and space.SOURCE_NAME in page.text and space.SOURCE_TEXT in page.text
        refused = client.get(f"/matters/{other.slug}", params={"support": support})
        assert refused.status_code in (200, 404) and space.SOURCE_NAME not in refused.text
        assert space.work_counts(bench, other) == (0, 0, 0)


def test_legacy_collection_filters_never_expand_to_an_unrelated_matter(tmp_path):
    with client_at(tmp_path) as client:
        bench = client.app.state.workbench
        matter, store, collection = space.selected_collection(bench)
        other, _, other_collection = space.selected_collection(bench)
        assert len(store.documents) == 31
        for count, query in ((31, "bicycle"), (30, '"red bicycle" NEAR/4 depot')):
            params = {"q": query, "collection": collection.collection_id}
            good = client.get(f"/matters/{matter.slug}/exact-search", params=params)
            assert good.status_code == 200 and f"{count} sources found" in good.text
            assert other_collection.collection_id not in good.text
            bad = client.get(f"/matters/{other.slug}/exact-search", params=params)
            assert bad.status_code in (200, 400, 404)
            assert "Synthetic record " not in bad.text
            assert space.work_counts(bench, matter) == space.work_counts(bench, other) == (0, 0, 0)


def test_draft_uses_only_its_saved_passage_and_cannot_add_a_question_on_read(tmp_path):
    with client_at(tmp_path, route.SyntheticDrafts()) as client:
        bench = client.app.state.workbench
        root, reader = route.blue_crate(bench)
        route.seed_answer(bench, root)
        matter = bench.matter(root.split("/")[-1], ACTOR)
        key = matter.matter_id
        conversation = bench.workspace.get_conversation(key).conversation_id
        [message] = bench.workspace.messages(key, conversation)
        url = f"{root}/conversations/{conversation}/messages/{message.message_id}/questions"
        draft = client.post(url, data={"purpose": "witness"}, headers={"Accept": "application/json"})
        assert draft.status_code == 200 and draft.headers["cache-control"] == "no-store"
        values = draft.json()
        assert values["outcome"]["status"] == "filtered_short_output"
        assert len(values["questions"]) == 2
        assert all(q["passages"] == [1] and route.SOURCE_NAME in q["sources"][0] for q in values["questions"])
        assert "Morgan Example" not in draft.text and "already open" not in draft.text
        assert route.SOURCE_TEXT in client.get(reader).text
        assert not bench.workspace.all_notebook_items(key, ACTOR)
        assert space.work_counts(bench, matter) == (0, 0, 0)


def test_routing_and_refresh_cannot_run_a_second_job_or_share_an_empty_scope(tmp_path):
    generator = route.SyntheticAnswerGenerator()
    with client_at(tmp_path, generator) as client:
        bench = client.app.state.workbench
        matter, empty, _ = route.arrival(bench)
        for text in (route.EXACT, route.EVERY_SOURCE):
            r = submit(client, text, slug=matter.slug)
            assert r.status_code == 303 and client.get(r.headers["location"]).status_code == 200
            assert space.work_counts(bench, matter) == (0, 0, 0)
        assert generator.calls == 0
        for i, question in enumerate((route.QUESTION, route.UNSUPPORTED_QUESTION), 1):
            r = submit(client, question, slug=matter.slug)
            assert r.status_code == 303
            target = r.headers["location"]
            assert "question" not in parse_qs(urlsplit(target).query)
            until = time.monotonic() + 25
            while generator.calls < i and time.monotonic() < until:
                time.sleep(0.01)
            for _ in range(2):
                page = client.get(target)
                assert page.status_code == 200 and question in page.text
            assert generator.calls == i and space.work_counts(bench, matter) == (i, i, 0)
        assert route.LEDGER_NAME not in client.get(f"/matters/{empty.slug}").text
        assert space.work_counts(bench, empty) == (0, 0, 0)


@pytest.mark.parametrize("seed,model,unit_count", [
    (review.bicycle_review, review.SyntheticGenerator, 15),
    (review.dispatch_review, SynthesisEcho, 29),
])
def test_every_range_and_failure_survives_reopening_a_completed_review(tmp_path, seed, model, unit_count):
    with client_at(tmp_path, model()) as client:
        bench = client.app.state.workbench
        matter, document, criterion = seed(bench)
        prefix = f"/matters/{matter.slug}/full-review"
        response = client.post(prefix + "/runs", data={"criterion_version_id": criterion.current_version_id,
            "run_kind": "full_text"}, follow_redirects=False)
        assert response.status_code == 303
        [run] = bench.workspace.review_runs(matter.matter_id, ACTOR)
        until = time.monotonic() + 30
        while run.state in {"queued", "running"} and time.monotonic() < until:
            time.sleep(0.02)
            run = bench.workspace.review_run(matter.matter_id, ACTOR, run.run_id)
        assert run.state == "succeeded"
        path = f"{prefix}/{run.run_id}/text/export?format=json"
        first = client.get(path)
        assert first.status_code == 200
        assert document.document_id in first.text
        rows = first.json()["records"]
        assert sum(r["record_type"] == "unit" for r in rows) == unit_count
        assert any(r.get("state") == "failed" for r in rows)
        assert any(r.get("decision") == "include" for r in rows)
        if seed == review.dispatch_review:
            assert review.COMPETING in first.text and review.LATE in first.text and review.SUPPORT in first.text
        other = bench.create_matter("Separate review", "", ACTOR)
    with client_at(tmp_path, model()) as client:
        repeated = client.get(path)
        assert repeated.status_code == 200 and repeated.json()["records"] == rows
        assert client.get(path.replace(matter.slug, other.slug)).status_code == 404

def test_organization_registration_preserves_the_last_page_after_restart(tmp_path):
    with client_at(tmp_path) as client:
        bench = client.app.state.workbench
        matter, collection = space.paged_library(bench)
    with client_at(tmp_path) as client:
        bench = client.app.state.workbench
        ids = set(bench.source_store(matter).documents)
        assert len(ids) == 26
        seen = set()
        for page, count in ((1, 25), (2, 1)):
            part = bench.source_library(matter, view="list", collection_id=collection.collection_id, page_size=25, page=page)
            assert part.total == 26 and len(part.items) == count
            current = {item.document_id for item in part.items}
            assert not seen.intersection(current)
            seen.update(current)
        assert seen == ids
