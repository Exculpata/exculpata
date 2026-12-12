"""Synthetic cross-installation handoff and authorization regressions."""

from contextlib import closing
from datetime import datetime
import io
from uuid import uuid4
import zipfile

import pytest

from case_intelligence.portable_matter import open_matter, seal_matter
from case_intelligence.portable_restore import export_matter, restore_matter
from case_intelligence.source_roles import SourceRoleService
from case_intelligence.workbench import CaseIntelligenceWorkbench
from tests.test_review_tools import CleanScanner
from tests.test_trial_review import linked as linked


def _installation(path):
    return CaseIntelligenceWorkbench(
        path, malware_scanner=CleanScanner(), malware_scan_mode="all"
    )


def _user(bench, user):
    return bench.workspace.upsert_principal("test", user, user, user).principal_id


@pytest.fixture
def packet(tmp_path):
    with closing(_installation(tmp_path / "origin")) as bench:
        actor = _user(bench, "synthetic-owner")
        peer = _user(bench, "synthetic-peer")
        matter = bench.create_matter("Crestline", "Synthetic passage", actor)
        bench.workspace.add_member(matter.matter_id, peer, actor)
        store = bench.source_store(matter)
        doc, _ = store.store_stream(
            "dock.txt",
            "text/plain",
            io.BytesIO(b"River saw a van."),
            relative_path="First batch/CH0001/dock.txt",
        )
        bench._ensure_source_organizations(matter, store)
        SourceRoleService(bench.workspace).update(
            matter.matter_id,
            actor,
            store.action_token(doc),
            expected_revision=0,
            source_role="discovery_production",
            request_id="test-role",
        )
        token = bench._discovery_reference(matter, doc, doc.parsed_units()[0], 1)[
            "support_token"
        ]
        entity = bench.entity_service(matter).create(
            matter.matter_id, actor, support=token, display_name="River"
        )
        bench.assertion_service(matter).create(
            matter.matter_id,
            actor,
            support=token,
            attributed_to="River",
            title="Dock observation",
            statement="A van was reported.",
            roles=[
                dict(
                    entity_id=entity["entity_id"],
                    expected_revision=entity["revision"],
                    role="witness",
                )
            ],
        )
        bench.workspace.create_notebook_item(
            matter.matter_id,
            actor,
            item_type="note",
            title="Check sightline",
            body="Private work product",
            status="confirmed",
        )
        report = bench.workspace.create_report(matter.matter_id, actor, "Dock draft")
        citation = bench.notebook_reference_from_support(matter, token)
        bench.workspace.add_report_section(
            matter.matter_id,
            report.report_id,
            actor,
            expected_status="draft",
            heading="Sightline",
            body="Record the accepted viewing direction.",
            citations=[citation],
        )
        secret = uuid4().hex
        yield bench, matter, actor, peer, secret, doc


def test_verified_offline_copy_reissues_identifiers_and_rechecks_work(
    tmp_path, packet, monkeypatch
):
    old, source, owner, peer, secret, doc = packet
    (prior,) = old.workspace.source_collections(source.matter_id)
    old.workspace.rename_source_collection(
        source.matter_id, prior.collection_id, "Production A", owner
    )
    with monkeypatch.context() as clock:
        clock.setattr(
            old.workspace, "_clock", lambda: datetime.fromisoformat(prior.created_at)
        )
        old.workspace.create_source_collection(
            source.matter_id, "Production B", "upload", owner
        )
    original_order = sorted(
        old.workspace.source_collections(source.matter_id),
        key=lambda c: c.collection_id,
    )
    payload = export_matter(old, source.matter_id, owner, secret)
    assert b"Private work product" not in payload
    clear = open_matter(payload, secret)
    assert owner.encode() not in clear and peer.encode() not in clear
    assert old.workspace.case_lifecycle.current_exit(source.matter_id) is None
    with closing(_installation(tmp_path / "target")) as bench:
        receiver = _user(bench, "synthetic-recipient")
        restored = restore_matter(bench, receiver, payload, secret)
        key = restored.matter_id
        assert restored.owner_id == receiver and key != source.matter_id
        with pytest.raises(KeyError):
            bench.workspace.membership(key, owner)
        store = bench.source_store(restored)
        (fresh,) = store.documents.values()
        assert fresh.digest == doc.digest and fresh.document_id != doc.document_id
        assert fresh.version_id != doc.version_id
        assert fresh.relative_path == doc.relative_path == "First batch/CH0001/dock.txt"
        copies = sorted(
            bench.workspace.source_collections(key), key=lambda c: c.collection_id
        )
        assert [(c.name, c.created_at) for c in copies] == [
            (c.name, c.created_at) for c in original_order
        ]
        batch = next(c for c in copies if c.name == "Production A")
        (occurrence,) = bench.workspace.source_organizations(key)
        assert batch.name == "Production A" and batch.source_count == 1
        assert prior.collection_id != batch.collection_id == occurrence.collection_id
        assert batch.created_by == receiver and batch.created_at == prior.created_at
        assert occurrence.relative_path == fresh.relative_path
        assert occurrence.document_id == fresh.document_id
        assert (
            bench.workspace.source_catalog_record(key, fresh.document_id).source_role
            == "discovery_production"
        )
        items = bench.workspace.all_notebook_items(key, receiver)
        assert any(
            x.body == "Private work product" and x.status == "needs_review"
            for x in items
        )
        assert any("Merkle" in x.body for x in items)
        (draft,) = bench.workspace.reports(key, receiver)
        (section,) = bench.workspace.report_sections(key, draft.report_id)
        (citation,) = bench.workspace.report_citations(
            key, draft.report_id, section.section_id
        )
        assert citation.document_id == fresh.document_id
        assert (
            bench.notebook_reference_from_support(restored, citation.support_token)[
                "excerpt"
            ]
            == "River saw a van."
        )
        rows, total = bench.assertion_service(restored).list(key, receiver)
        assert total == 1
        copied = bench.assertion_service(restored).detail(
            key, receiver, rows[0]["assertion_id"]
        )
        assert (
            copied["accounts"][0]["available"]
            and copied["accounts"][0]["document_id"] == fresh.document_id
        )
        assert (
            copied["record"]["status"] == "needs_review"
            and copied["roles"][0]["display_name"] == "River"
        )


def test_member_and_closing_owner_denied(packet):
    bench, matter, owner, peer, secret, _ = packet
    with pytest.raises(PermissionError):
        export_matter(bench, matter.matter_id, peer, secret)
    sid = bench.workspace.create_session(
        owner, "c" * 64, "test", "2099-01-01T00:00:00Z", "2099-01-02T00:00:00Z"
    ).session_id
    bench.workspace.case_lifecycle.begin_exit(matter.slug, owner, session_id=sid)
    with pytest.raises(PermissionError):
        export_matter(bench, matter.matter_id, owner, secret)


def test_bad_crypto_and_resealed_original_fail_before_creation(packet):
    bench, matter, owner, _, secret, _ = packet
    package = export_matter(bench, matter.matter_id, owner, secret)
    before = bench.workspace.list_matters(owner)
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(open_matter(package, secret))) as old,
        zipfile.ZipFile(out, "w") as altered,
    ):
        for member in old.namelist():
            data = old.read(member)
            altered.writestr(
                member,
                data.replace(b"River", b"Rivet")
                if member.startswith("originals/")
                else data,
            )
    for raw, key in (
        (package, uuid4().hex),
        (package[:-1], secret),
        (seal_matter(out.getvalue(), secret), secret),
    ):
        with pytest.raises(ValueError):
            restore_matter(bench, owner, raw, key)
    assert bench.workspace.list_matters(owner) == before


def test_question_rebound_rechecks_wording_without_reissuing_approval(linked):
    from tests.test_trial_review import get_review

    client, backend, source, _ = linked
    trial = get_review(client, source)
    old = trial["chapters"][0]
    assessment = trial["matrix"][0]
    path = f"/matters/{source.slug}/trial-review"
    assert (
        client.post(
            path + "/elements/" + assessment["element_id"],
            data={
                "expected_revision": assessment["revision"],
                "assessment": "verified",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            path + "/chapters/" + old["chapter_id"],
            data={
                "expected_revision": old["revision"],
                "question": "You recall the dock?",
                "index": 0,
            },
        ).status_code
        == 200
    )
    secret = uuid4().hex
    payload = export_matter(backend.bench, source.matter_id, backend.actor_id, secret)
    new = restore_matter(backend.bench, backend.actor_id, payload, secret)
    restored = get_review(client, new)
    assert restored["matrix"][0]["assessment"] == "unreviewed"
    question = restored["chapters"][0]["questions"][0]
    assert question["question"] == "You recall the dock?"
    assert (
        question["anchor"]["document_id"]
        != old["questions"][0]["anchor"]["document_id"]
    )
