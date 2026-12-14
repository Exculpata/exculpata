"""Reopen populated matters without a browser and try to substitute another saved record."""
import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from tests import answer_scenarios as answers
from tests import assertion_scenarios as accounts
from tests.test_evidence_graph_workflow import _links


@pytest.fixture(scope="module")
def reopened(tmp_path_factory):
    runtime = tmp_path_factory.mktemp("generated-comparison") / "runtime"
    context = answers.seed(runtime)
    with TestClient(answers.app_at(runtime)) as client:
        bench = client.app.state.workbench
        other = bench.create_matter("Second comparison", "Distinct generated exercise", answers.ACTOR)
        yield context, client, other.slug


def context_path(data, conversation, message):
    return (f"/matters/{data['slug']}/conversations/{conversation}"
            f"/messages/{message}/cited-context/claim-0/0")


@pytest.mark.parametrize("index", [0, 1])
def test_identical_answer_in_another_conversation_cannot_authorize_a_comparison(reopened, index):
    data, client, other = reopened
    conversation, message = data["conversations"][index], data["messages"][index]
    path = context_path(data, conversation, message)
    response = client.get(path, params={"format": "json"})
    assert response.status_code == 200
    comparison = response.json()
    assert comparison["excerpt"] == answers.SOURCES[0][:6000]
    # A text citation binds one complete 20-line unit. Its visible preview is shorter.
    unit = "\n".join(answers.SOURCES[0].split("\n")[:20])
    assert len(unit) > 6000 and len(unit) < len(answers.SOURCES[0])
    assert comparison["excerpt_digest"] == hashlib.sha256(unit.encode()).hexdigest()
    bench = client.app.state.workbench
    matter = bench.matter(data["slug"], answers.ACTOR)
    path_to_source = bench.source_store(matter).source_path(data["document_id"])
    assert path_to_source.read_bytes() == answers.SOURCES[0].encode()
    assert response.headers["cache-control"] == "no-store"
    for changed in (path.replace(data["slug"], other), path.replace(conversation, data["conversations"][1-index]),
                    path.replace(message, data["transcript_message"])):
        denied = client.get(changed, params={"format": "json"})
        assert denied.status_code == 404
        assert data["exact_digest"] not in denied.text and answers.MARKUP not in denied.text


def test_stale_metadata_stays_historical_even_with_a_matching_digest_after_restart(reopened):
    data, client, _ = reopened
    path = data["metadata_path"]
    raw = client.get(path, params={"format": "json"}).json()
    assert raw["state"] == "unavailable" and raw["excerpt_digest"] == data["exact_digest"]
    assert raw["source_name"] == answers.METADATA_NAME and raw["location"] == answers.METADATA_LOCATION
    assert not raw["excerpt"] and not raw["source_href"]
    page = client.get(path)
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert answers.PRESENTED_METADATA_NAME in page.text and answers.PRESENTED_METADATA_LOCATION in page.text
    assert answers.MARKUP not in page.text and answers.STATEMENTS[0] not in raw["excerpt"]


@pytest.mark.parametrize("graph", [True, False])
def test_separate_identities_and_actor_scope_after_restart(tmp_path, graph):
    runtime = tmp_path / "runtime"
    saved = accounts.seed(runtime, graph=graph)
    with TestClient(accounts.app_at(runtime)) as client:
        bench = client.app.state.workbench
        matter = bench.matter(saved["slug"], accounts.ACTOR)
        foreign = bench.create_matter("Second identity review", "Unrelated account", accounts.ACTOR)
        root = f"/matters/{matter.slug}"
        person = saved["person"]
        other = saved["unrelated" if graph else "other"]
        assert other != person
        page = client.get(root + ("/connections?entity_id=" + person if graph else "/notebook"))
        assert page.status_code == 200
        assert (accounts.EVENT_TITLE if graph else accounts.TITLE) in page.text
        assert (other in page.text) is (not graph)
        links = [urlsplit(href) for href, _ in _links(page)]
        tokens = {token for link in links for token in parse_qs(link.query).get("support", [])}
        assert len(tokens) >= 2
        for token in tokens:
            assert client.get(f"{root}/support/{token}").status_code == 200
            denied = client.get(f"/matters/{foreign.slug}/support/{token}")
            assert denied.status_code == 404
            assert "Alex Example" not in denied.text and "Morgan Sample" not in denied.text
        assert not bench.workspace.answer_jobs(matter.matter_id, accounts.ACTOR)
        assert not bench.workspace.research_jobs(matter.matter_id, accounts.ACTOR)

def test_saved_note_selection_requires_its_own_fresh_revision_after_restart(tmp_path):
    from case_intelligence.matter_context import ContextConflict, MatterContextService

    runtime = tmp_path / "runtime"
    saved = accounts.selected_note(runtime)
    with TestClient(accounts.app_at(runtime)) as client:
        bench = client.app.state.workbench
        matter = bench.matter(saved["slug"], accounts.ACTOR)
        service = MatterContextService(bench.assertion_service(matter))
        actor = (matter.matter_id, accounts.ACTOR)
        selection, _ = service.inspect(*actor)
        assert selection["revision"] == 1
        [item] = selection["entries"]
        assert item["object_id"] == saved["selected_note"]
        with pytest.raises(ContextConflict):
            service.change(*actor, expected_revision=0, action="clear")
        assert service.inspect(*actor)[0]["entries"] == [item]
        service.change(*actor, expected_revision=1, action="clear")
        assert service.inspect(*actor)[0]["revision"] == 2
        assert bench.workspace.notebook_page(*actor).items[0].item_id == saved["selected_note"]
