"""Compatibility switches cannot alter the shared, scoped follow-up or launch an old UI."""
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from case_intelligence.workbench import create_workbench_app
from tests.test_deeper_investigation import Offers, RAW_FALSE, QUESTION, save_answer
from tests.test_generation import FakeGenerator
from tests.test_matter_notebook import WEB_ACTOR, _create_matter


@pytest.mark.parametrize("value", [None, "", "0", "1", "off", "true", "ENABLED"])
def test_decline_always_has_exactly_one_shared_action_and_no_flag_asset(tmp_path, monkeypatch, value):
    flag = "CASE_INTELLIGENCE_DEEPER_INVESTIGATION"
    if value is None:
        monkeypatch.delenv(flag, raising=False)
    else:
        monkeypatch.setenv(flag, value)
    app = create_workbench_app(tmp_path / "runtime", generator=FakeGenerator(RAW_FALSE),
                               auth_mode="test", background_ingestion=False)
    bench = app.state.workbench
    bench.answers.close()
    bench.research.close()
    with TestClient(app) as client:
        slug = _create_matter(client)
        matter = bench.matter(slug, WEB_ACTOR)
        conversation, job, message = save_answer(bench, matter)
        assert job.conversation_id == message.conversation_id == conversation.conversation_id
        requests = []
        for path in ("", "/assistant"):
            page = client.get(f"/matters/{slug}{path}", params={"conversation": conversation.conversation_id})
            assert page.status_code == 200
            assert "deeper-investigation.css" not in page.text
            [form] = Offers(page.text).forms
            assert form["action"] == f"/matters/{slug}/ask"
            assert form["data"]["question"] == QUESTION
            assert form["data"]["conversation"] == conversation.conversation_id
            assert form["data"]["review_task"] == "research"
            assert form["data"]["source_set"] == ""
            assert form["disabled"]  # An empty matter cannot admit work.
            requests.append(form["data"]["request_key"])
        assert requests[0] == requests[1]
        assert not bench.workspace.research_jobs(matter.matter_id, WEB_ACTOR)


def test_old_template_and_style_cannot_be_served_as_an_alternative_entry():
    base = Path(__file__).parents[1] / "src/case_intelligence"
    assert not (base / "templates/workbench_deeper_investigation.html").exists()
    assert not (base / "static/deeper-investigation.css").exists()
    assert "deeper_investigation_enabled" not in (base / "templates/workbench_base.html").read_text()
