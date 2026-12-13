"""Synthetic regression: one slim, consistent matter bar on every matter page."""
from __future__ import annotations

from datetime import datetime, timedelta
from html.parser import HTMLParser

import pytest

from tests.test_answer_cited_context import context_path, long_answer  # noqa: F401
from tests.test_saved_answer_report_support import ACTOR, cedar  # noqa: F401

DESTINATIONS = ["Workspace", "Discovery", "Case File", "Settings"]
CASE_FILE = ["Overview", "Notes", "People & things", "Timeline", "Draft timeline", "Production summary", "Review map", "Reports"]


class Navigation(HTMLParser):
    """Collect link labels and current-page markers inside named nav elements."""

    def __init__(self, label: str):
        super().__init__()
        self.label = label
        self.depth = 0
        self.links: list[dict] = []
        self.current: dict | None = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "nav" and values.get("aria-label") == self.label:
            self.depth = 1
        elif self.depth and tag == "nav":
            self.depth += 1
        elif self.depth and tag == "a":
            self.current = {"href": values.get("href"), "current": values.get("aria-current"), "text": ""}

    def handle_endtag(self, tag):
        if self.depth and tag == "a" and self.current is not None:
            self.current["text"] = " ".join(self.current["text"].split())
            self.links.append(self.current)
            self.current = None
        elif self.depth and tag == "nav":
            self.depth -= 1

    def handle_data(self, data):
        if self.current is not None:
            self.current["text"] += data


def navigation(html: str, label: str) -> list[dict]:
    parser = Navigation(label)
    parser.feed(html)
    return parser.links


def test_every_matter_page_offers_the_same_destinations(cedar):  # noqa: F811
    client, bench, matter, documents = cedar
    prefix = f"/matters/{matter.slug}"
    store = bench.source_store(matter)
    reader = f"{prefix}/sources/{store.action_token(documents['pdf'])}?unit=1"
    expected_current = {
        f"{prefix}/home": "Workspace",
        f"{prefix}/setup?view=list&page_size=100": "Discovery",
        f"{prefix}/full-review": "Discovery",
        reader: "Discovery",
        prefix: "Workspace",
        f"{prefix}/exact-search": "Workspace",
        f"{prefix}/work-product": "Case File",
        f"{prefix}/notebook": "Case File",
        f"{prefix}/entities": "Case File",
        f"{prefix}/chronology": "Case File",
        f"{prefix}/timeline/draft": "Case File",
        f"{prefix}/reports": "Case File",
        f"{prefix}/export-readiness": "Case File",
        f"{prefix}/reports/new": "Case File",
        f"{prefix}/context": "Case File",
        f"{prefix}/close": "Settings",
        f"{prefix}/conversations/{bench.workspace.get_conversation(matter.matter_id).conversation_id}/delete": "Workspace",
        f"{prefix}/settings": "Settings",
    }
    for path, current in expected_current.items():
        page = client.get(path)
        assert page.status_code == 200, path
        links = navigation(page.text, "Matter workspace sections")
        assert [link["text"] for link in links] == DESTINATIONS, path
        assert [link["text"] for link in links if link["current"] == "page"] == [current], path
        assert page.text.count('aria-label="Matter workspace sections"') == 1, path


def test_case_file_sections_share_one_sub_navigation(cedar):  # noqa: F811
    client, _bench, matter, _documents = cedar
    prefix = f"/matters/{matter.slug}"
    for path, current in {
        "/work-product": "Overview", "/notebook": "Notes", "/entities": "People & things",
        "/chronology": "Timeline", "/timeline/draft": "Draft timeline", "/analysis": "Review map", "/reports": "Reports",
    }.items():
        page = client.get(prefix + path)
        assert page.status_code == 200, path
        links = navigation(page.text, "Case file sections")
        assert [link["text"] for link in links] == CASE_FILE, path
        assert [link["text"] for link in links if link["current"] == "page"] == [current], path
    assert "Case file sections" not in client.get(f"{prefix}/home").text


def test_workspace_has_one_composer_and_no_repeated_search(cedar):  # noqa: F811
    client, _bench, matter, _documents = cedar
    root = f"/matters/{matter.slug}"
    home = client.get(root + "/home").text
    assert home.count('name="question"') == 1
    assert 'data-one-box-form' in home and 'data-assistant-dock' not in home
    assert 'action="' + root + '/one-box"' in home
    assert 'class="matter-bar-search"' not in home
    result = client.post(root + '/one-box', data={'question': '"gauge"'})
    assert result.status_code == 200 and result.url.path == root + '/exact-search'
    assert 'class="matter-bar-search"' not in result.text


def test_source_reader_keeps_matter_navigation_visible(cedar):  # noqa: F811
    client, bench, matter, documents = cedar
    store = bench.source_store(matter)
    page = client.get(f"/matters/{matter.slug}/sources/{store.action_token(documents['pdf'])}?unit=1").text
    assert "<summary>Workspace</summary>" not in page
    bar = page.index('aria-label="Matter workspace sections"')
    assert bar < page.index('class="source-review-heading"')
    assert ">Save note</button>" in page and "Save human note" not in page


def test_ready_readiness_offers_extraction_limits_without_losing_guidance(cedar):  # noqa: F811
    client, _bench, matter, _documents = cedar
    page = client.get(f"/matters/{matter.slug}/home").text
    assert '<details class="matter-readiness' in page
    assert '<summary class="matter-readiness-summary"' in page
    # The guidance stays in the document for assistive technology and no-script use.
    assert 'id="matter-readiness-guidance" data-readiness-guidance>' in page


def test_check_in_warning_is_full_on_home_and_a_chip_elsewhere(cedar, monkeypatch):  # noqa: F811
    client, bench, matter, _documents = cedar
    policy = bench.workspace.case_lifecycle.policy(matter.matter_id)
    due = datetime.fromisoformat(policy.next_check_in_at.replace('Z', '+00:00'))
    monkeypatch.setattr(bench.workspace, '_clock', lambda: due - timedelta(days=10))
    prefix = f"/matters/{matter.slug}"
    home = client.get(f"{prefix}/home").text
    assert 'class="retention-notice tone-attention"' in home
    assert 'class="matter-bar-retention' not in home
    for path in ("/setup?view=list&page_size=100", "/notebook", ""):
        page = client.get(prefix + path).text
        assert 'class="retention-notice' not in page, path
        assert f'href="{prefix}/home#matter-retention"' in page, path
        assert "Check-in due within 14 days" in page, path


def test_overdue_ownership_review_stays_visible_without_scheduling_deletion(cedar, monkeypatch):  # noqa: F811
    client, bench, matter, _documents = cedar
    policy = bench.workspace.case_lifecycle.policy(matter.matter_id)
    due = datetime.fromisoformat(policy.next_check_in_at.replace('Z', '+00:00'))
    monkeypatch.setattr(bench.workspace, '_clock', lambda: due + timedelta(days=30))
    prefix = f"/matters/{matter.slug}"
    # Every page retains ownership-review attention and ordinary access. An
    # overdue check-in never becomes an imminent-deletion warning or purge.
    for path in ("/home", "/notebook", "/exact-search", "/settings", "/setup?view=list", "/export-readiness", ""):
        page = client.get(prefix + path)
        assert page.status_code == 200, path
        assert 'Ownership review needed · check-in 30 days overdue' in page.text, path
        assert 'class="retention-notice tone-danger"' not in page.text, path
        if path == '/home':
            assert page.text.count('class="retention-notice tone-attention"') == 1, path
            assert 'class="matter-bar-retention' not in page.text, path
        else:
            assert 'class="retention-notice' not in page.text, path
            assert page.text.count('class="matter-bar-retention') == 1, path
            assert f'href="{prefix}/home#matter-retention"' in page.text, path
    assert bench.run_maintenance_once()['matters_purged'] == 0
    assert bench.workspace.matter_lifecycle(matter.matter_id).state == 'active'
    assert bench.workspace.case_lifecycle.policy(matter.matter_id).next_check_in_at == policy.next_check_in_at


@pytest.mark.parametrize("long_answer", ["document"], indirect=True)
def test_full_cited_context_page_keeps_matter_navigation(long_answer):  # noqa: F811
    client = long_answer[0]
    page = client.get(context_path(long_answer))
    assert page.status_code == 200
    links = navigation(page.text, "Matter workspace sections")
    assert [link["text"] for link in links] == DESTINATIONS
    assert [link["text"] for link in links if link["current"] == "page"] == ["Workspace"]
