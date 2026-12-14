"""Real admissions, version changes, scope refresh and assistant pagination."""

from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from case_intelligence.exact_search_results import ExactSearchChanged, ExactSearchUnavailable
from case_intelligence.source_roles import SourceRoleService
from case_intelligence.workbench import create_workbench_app
from case_intelligence.workbench_assistant import WorkbenchToolBackend
from tests.test_review_tools import CleanScanner

ACTOR = "development-taylor-morgan"


@pytest.fixture
def matter_store(tmp_path):
    app = create_workbench_app(tmp_path / "work", auth_mode="test", malware_scanner=CleanScanner(),
                               background_ingestion=False)
    with TestClient(app) as client:
        created = client.post("/matters", data={"name": "Synthetic search", "descriptor": ""},
                              follow_redirects=False)
        bench = app.state.workbench
        matter = bench.matter(created.headers["location"].split("/")[2], ACTOR)
        store = bench.source_store(matter)
        yield client, bench, matter, store


def _admit(store, name, text):
    return store.store_stream(name, "text/plain", BytesIO(text.encode()))[0]


def test_warm_index_never_reopens_unrelated_units(matter_store, monkeypatch):
    _, bench, matter, store = matter_store
    other = _admit(store, "other.txt", "Unrelated ledger")
    hit = _admit(store, "wanted.txt", "red iron cart")
    assert bench.exact_search(matter, "red").total == 1

    def fail(*args, **kwargs):
        pytest.fail("warm lookup rescanned an unrelated document")

    monkeypatch.setattr(other, "_units_iterator", fail)
    page = bench.exact_search(matter, "red")
    assert page.items[0].document_id == hit.document_id
    assert page.query.grammar_version == "exact-v3"
    more = _admit(store, "more.txt", "red cart")
    assert bench.exact_search(matter, "red").total == 2
    store.remove(more.document_id)
    assert bench.exact_search(matter, "red").total == 1


@pytest.mark.parametrize("query,exact,count", [
    ("r*d", False, 2), ("R?d", True, 1), ("red", True, 1), ("RED", True, 0),
    ("r*d ONEAR/0 cart", False, 1), ("kind:text AND Red", False, 2),
    ('"red c*"', False, 1), ("*art AND NOT blue", False, 1),
])
def test_http_expression_and_case_control(matter_store, query, exact, count):
    client, _, matter, store = matter_store
    _admit(store, "first.txt", "Red cart")
    _admit(store, "second.txt", "cart red blue")
    response = client.get(f"/matters/{matter.slug}/exact-search", params={"q": query, "case_sensitive": exact})
    assert response.status_code == 200
    assert f"{count} source{'s' if count != 1 else ''} found" in response.text
    assert 'name="case_sensitive"' in response.text
    if query == 'R?d':
        assert "<mark>Red</mark>" in response.text


def test_real_email_fields_and_same_assistant(matter_store):
    client, bench, matter, store = matter_store
    raw = (b"From: Finch <finch@example.test>\r\nTo: reed@example.test\r\n"
           b"Date: Tue, 1 Apr 2031 08:00:00 +0000\r\nSubject: Report\r\n\r\n"
           b"Blue cart. From: ignored@example.test\r\n")
    doc, _ = store.store_stream("letter.eml", "message/rfc822", BytesIO(raw))
    query = "from:finch@example.test AND date:2031-04-01 AND to:reed@example.test AND c?rt"
    response = client.get(f"/matters/{matter.slug}/exact-search", params={"q": query})
    assert response.status_code == 200 and "1 source found" in response.text
    assert bench.exact_search(matter, "from:ignored@example.test").total == 0
    hits = WorkbenchToolBackend(bench, ACTOR).search_discovery(matter.matter_id, query, mode="exact")
    assert len(hits.hits) == 1 and hits.hits[0].document_id == doc.document_id
    assert hits.hits[0].source_version_id == doc.version_id


def test_roles_and_collection_moves_invalidate_old_pages(matter_store):
    _, bench, matter, store = matter_store
    doc = _admit(store, "register.txt", "Dispatch")
    mid = matter.matter_id
    bench.workspace.reconcile_source_organizations(mid, [(doc.document_id, "upload", doc.display_name)])
    role = "role:defense_background"
    before = bench.exact_search(matter, role)
    assert before.total == 0
    SourceRoleService(bench.workspace).update(mid, ACTOR, store.action_token(doc), expected_revision=0,
                                             source_role="defense_background", request_id="synthetic-role-update")
    with pytest.raises(ExactSearchChanged):
        bench.exact_search(matter, role, expected_fingerprint=before.fingerprint)
    assert bench.exact_search(matter, role).total == 1
    collection = bench.workspace.create_source_collection(mid, "Other lot", "upload", ACTOR)
    query = 'collection:"Other lot" AND dispatch'
    assert bench.exact_search(matter, query).total == 0
    bench.workspace.move_sources_to_collection(mid, [doc.document_id], collection.collection_id, ACTOR)
    assert bench.exact_search(matter, query).total == 1


def test_damaged_original_invalidates_a_previously_indexed_hit(matter_store):
    _, bench, matter, store = matter_store
    doc = _admit(store, "record.txt", "signal")
    assert bench.exact_search(matter, "signal").total == 1
    path = Path(store.source_path(doc.document_id))
    path.write_bytes(b"edited")
    with pytest.raises(ExactSearchUnavailable):
        bench.exact_search(matter, "signal")


def test_new_scope_does_not_resolve_out_of_scope_content(matter_store, monkeypatch):
    _, bench, matter, store = matter_store
    inside = _admit(store, "in.txt", "red")
    outside = _admit(store, "out.txt", "red")
    bench.workspace.reconcile_source_organizations(matter.matter_id,
        [(doc.document_id, "upload", doc.display_name) for doc in (inside, outside)])
    subset = bench.workspace.create_source_set(matter.matter_id, "Subset", [inside.document_id], ACTOR)

    def forbidden(*args, **kwargs):
        pytest.fail("tried to open an excluded document")

    monkeypatch.setattr(outside, "_units_iterator", forbidden)
    page = bench.exact_search(matter, "red", source_set_id=subset.source_set_id)
    assert page.total == page.eligible == 1
    assert {gap.document_id: gap.reason for gap in page.gaps} == {outside.document_id: "excluded"}


def test_authorized_ephemeral_page_can_be_resumed_without_persisting_indexes(matter_store):
    _, bench, matter, store = matter_store
    _admit(store, "reader.txt", "blue sky")
    first = bench.exact_search(matter, "blue", ephemeral=True)
    second = bench.exact_search(matter, "blue", ephemeral=True, expected_fingerprint=first.fingerprint)
    assert second.total == first.total == 1
    assert not (store.root / "verified-exact.sqlite3").exists()
    _admit(store, "additional.txt", "no match")
    with pytest.raises(ExactSearchChanged):
        bench.exact_search(matter, "blue", ephemeral=True, expected_fingerprint=first.fingerprint)


def test_uncommitted_rows_cannot_disable_original_verification(matter_store):
    from tests.test_exact_search_results import document

    _, bench, matter, store = matter_store
    doc = _admit(store, "record.txt", "signal")
    Path(store.source_path(doc.document_id)).write_bytes(b"edited")
    other = document(201, "red")
    store.documents[other.document_id] = other
    with pytest.raises(ExactSearchUnavailable):
        bench.exact_search(matter, "signal")


def test_volatile_units_use_the_same_field_and_case_grammar(matter_store):
    from tests.test_exact_search_results import document

    _, bench, matter, store = matter_store
    doc = document(201, "Signal")
    store.documents[doc.document_id] = doc
    query = "kind:text AND S?gnal"
    assert bench.exact_search(matter, query).total == 1
    assert bench.exact_search(matter, query.lower(), case_sensitive=True).total == 0


def test_assistant_pages_retain_only_returned_citations(matter_store):
    _, bench, matter, store = matter_store
    for i in range(7):
        _admit(store, f"entry-{i}.txt", f"Ledger item {i}")
    tools = WorkbenchToolBackend(bench, ACTOR)
    hits = tools.search_discovery(matter.matter_id, "ledger", mode="exact", offset=2, limit=2)
    assert (hits.total_matches, hits.has_more, len(hits.hits)) == (7, True, 2)
    assert set(tools.citations_by_key) == {(item.document_id, item.location) for item in hits.hits}


def test_assistant_uses_every_satisfied_branch_and_only_once_per_unit(matter_store):
    _, bench, matter, store = matter_store
    blocks = ["red cart", "jug", "jug", "red jug", "jug", "red", "not present"]
    _admit(store, "report.txt", "".join((line + "\n") + "blank\n" * 19 for line in blocks))
    tools = WorkbenchToolBackend(bench, ACTOR)
    first = tools.search_discovery(matter.matter_id, "red OR j?g", mode="exact", limit=4)
    assert first.total_matches == 6 and len(first.hits) == 4 and first.has_more
    last = tools.search_discovery(matter.matter_id, "red OR j?g", mode="exact", limit=4, offset=4)
    assert last.total_matches == 6 and len(last.hits) == 2 and not last.has_more
    assert len({hit.location for hit in (*first.hits, *last.hits)}) == 6


def test_assistant_exact_case_and_navigation_anchors(matter_store):
    from case_intelligence.case_assistant_tools import MatterToolRuntime

    _, bench, matter, store = matter_store
    _admit(store, "lower.txt", "red cart")
    _admit(store, "upper.txt", "Red Cart")
    runtime = MatterToolRuntime(matter.matter_id, ACTOR, WorkbenchToolBackend(bench, ACTOR))
    result = runtime.invoke("search_discovery", {"mode": "exact", "query": "Red", "case_sensitive": True})
    assert result["total_matches"] == 1 and result["hits"][0]["source_name"] == "upper.txt"
    assert result["case_sensitive"] is True
    assert len(runtime.inspected_refs) == 1
    result = runtime.invoke("search_discovery", {"mode": "exact", "query": "kind:text"})
    assert all(item["document_anchor_only"] for item in result["hits"])
    assert len(runtime.inspected_refs) == 1, "navigation anchors cannot become positive text witnesses"


@pytest.mark.parametrize("mode,flag", [("exact", "false"), ("exact", 1), ("hybrid", True)])
def test_assistant_case_switch_cannot_be_ignored_or_coerced(matter_store, mode, flag):
    from case_intelligence.case_assistant_tools import AssistantToolError, MatterToolRuntime

    _, bench, matter, _ = matter_store
    runtime = MatterToolRuntime(matter.matter_id, ACTOR, WorkbenchToolBackend(bench, ACTOR))
    with pytest.raises(AssistantToolError, match="case_sensitive"):
        runtime.invoke("search_discovery", {"mode": mode, "query": "report", "case_sensitive": flag})


def test_assistant_offset_detects_intervening_admission(matter_store):
    from case_intelligence.case_assistant_tools import AssistantToolError

    _, bench, matter, store = matter_store
    for i in range(3):
        _admit(store, f"block-{i}.txt", f"red cart {i}")
    backend = WorkbenchToolBackend(bench, ACTOR)
    assert backend.search_discovery(matter.matter_id, "red", mode="exact", limit=1).has_more
    _admit(store, "new.txt", "red cart supplement")
    with pytest.raises(AssistantToolError, match="changed"):
        backend.search_discovery(matter.matter_id, "red", mode="exact", limit=1, offset=1)
    assert backend.search_discovery(matter.matter_id, "red", mode="exact", limit=1).total_matches == 4


def test_assistant_scope_cannot_leak_excluded_names_or_counts(matter_store):
    from case_intelligence.case_assistant_tools import MatterToolRuntime

    _, bench, matter, store = matter_store
    doc = _admit(store, "review.txt", "red cart")
    omitted = _admit(store, "hidden-canary.txt", "red cart outside")
    runtime = MatterToolRuntime(matter.matter_id, ACTOR, WorkbenchToolBackend(bench, ACTOR),
                                allowed_document_ids=frozenset({doc.document_id}))
    result = runtime.invoke("search_discovery", {"query": "red", "mode": "exact"})
    assert result["excluded_unavailable_count"] == 0 and result["coverage_gaps"] == []
    assert result["total_matches"] == 1 and omitted.document_id not in str(result)
    assert "hidden-canary" not in str(result)


def test_active_projection_publishes_each_delta_before_the_next_search(matter_store):
    from contextlib import closing

    from case_intelligence.exact_index import ExactIndex

    _, bench, matter, store = matter_store
    first = _admit(store, "before.txt", "report")
    assert bench.exact_search(matter, "report").total == 1
    with closing(ExactIndex(store.root / "verified-exact.sqlite3")) as other:
        key = matter.matter_id
        before = other.generation(key)
        original = other.bindings(key)[first.document_id]
        after = _admit(store, "after.txt", "second report")
        assert other.generation(key) == before + 1
        entries = other.bindings(key)
        assert entries[after.document_id][:2] == (after.version_id, after.digest)
        assert entries[first.document_id] == original
        store.remove(after.document_id)
        assert other.generation(key) == before + 2
        assert other.bindings(key) == {first.document_id: original}


def test_failed_projection_delta_does_not_undo_an_original_or_hide_it(matter_store, monkeypatch):
    from case_intelligence.exact_storage import ProjectionDB

    _, bench, matter, store = matter_store
    _admit(store, "before.txt", "a ledger")
    assert bench.exact_search(matter, "red").total == 0

    def failed(*args, **kwargs):
        raise OSError("synthetic full disk")

    with monkeypatch.context() as patch:
        patch.setattr(ProjectionDB, "put", failed)
        doc = _admit(store, "after.txt", "red ink")
        assert store.source_changes.failed_revision == store.revision
        assert Path(store.source_path(doc.document_id, verify_digest=True)).read_bytes() == b"red ink"
        with pytest.raises(ExactSearchUnavailable):
            bench.exact_search(matter, "red")
    assert bench.exact_search(matter, "red").total == 1
