"""Inspect the live archive registry, persisted evidence and assistant result contracts."""
from contextlib import closing
from copy import deepcopy

import pytest

from case_intelligence import matter_archive_schema as archive
from case_intelligence.case_assistant import AssistantFinding, AssistantInvestigationResult
from case_intelligence.case_assistant_calculations import CalculationInput, CalculationReceipt, SourceRef
from case_intelligence.case_assistant_tools import SearchResponse, SearchHit, SourceReadResult, SourcePage
from case_intelligence.matter_archive_projection import payload_coverage_manifest
from case_intelligence.pilot_uploads import _PILOT_DOCUMENT_FIELDS
from case_intelligence.proof_bundle import ProofBundle, coverage_manifest, coverage_gaps
from case_intelligence.workspace_store import WorkspaceStore
from tests.architecture_contract import provenance_diagnostics


def test_archive_registry_covers_every_live_table_column_and_source_field(tmp_path):
    with closing(WorkspaceStore(tmp_path / "control.sqlite")) as workspace:
        archive.validate_schema(workspace.connection)
        assert not provenance_diagnostics(archive.coverage_manifest())
    source = archive.source_coverage_manifest()
    assert set(source) == set(_PILOT_DOCUMENT_FIELDS)
    assert {key for key, value in source.items() if value.startswith("excluded:")} == archive.SOURCE_EXCLUSIONS
    assert all(source[k] == "preserved" for k in ("document_id", "version_id", "digest"))
    payload = payload_coverage_manifest()
    assert "blocked" in payload["unknown_fields"]
    assert payload["omitted_nested_fields"] and payload["pseudonymized_reference_fields"]


@pytest.mark.parametrize("table,column", [
    ("workbench_media_transcript", "provenance_json"),
    ("workbench_media_summary", "basis_digest"),
    ("workbench_text_review_unit", "unit_digest"),
    ("workbench_trial_review", "source_refs_json"),
    ("workbench_notebook_reference", "location"),
    ("workbench_report_citation", "source_version_id"),
    ("workbench_assertion_account", "excerpt_digest"),
    ("workbench_entity_mention", "extractor_version"),
])
def test_missing_or_reclassified_basis_fails(table, column):
    record = deepcopy(archive.coverage_manifest())
    record[table]["columns"][column] = "excluded: operational metadata"
    assert provenance_diagnostics(record)
    del record[table]["columns"][column]
    assert provenance_diagnostics(record)


def test_registered_typed_results_retain_original_and_omission_fields():
    expected = {
        SourceRef: "document_id source_version_id location excerpt_digest",
        SearchHit: "document_id source_version_id location excerpt_digest",
        SearchResponse: "hits excluded_unavailable_count total_matches has_more",
        SourcePage: "page_number source_version_id location excerpt_digest",
        SourceReadResult: "document_id pages total_pages truncated",
        AssistantFinding: "citations calculation_ids visual_image_digests",
        AssistantInvestigationResult: "findings omitted_findings gaps omitted_by_reason citations receipts proof_bundle",
        CalculationReceipt: "receipt_id operation inputs precision result",
        CalculationInput: "source_refs receipt_id",
        ProofBundle: "matter_id inventory spans receipts ledger claims coverage gaps root_sha256",
    }
    for record, fields in expected.items():
        assert set(fields.split()) <= set(record.__annotations__), record


def test_proof_never_loses_an_unreadable_unsearched_or_partly_reviewed_source():
    inventory = [dict(document_id=d, source_name=d, units=2, media_type="text/plain",
                      status="failed" if d == "failed" else "ready")
                 for d in ("failed", "unsearched", "partial", "complete")]
    spans = [dict(document_id=d, chunk_id=f"chunk-{n}")
             for d, n in (("partial", 1), ("partial", 1), ("complete", 1), ("complete", 2))]
    coverage = coverage_manifest(inventory, spans)
    assert coverage == dict(unreadable=["failed"], unsearched=["unsearched"],
                            partial=["partial"], bound=["partial", "complete"])
    gaps = coverage_gaps(inventory, coverage, [{"gaps": ["Unproduced statement"]}])
    assert len(gaps) == 4 and "Unproduced statement" in gaps


def test_all_registered_assistant_tools_leave_receipts_including_access_denials():
    from case_intelligence.case_assistant_tools import (
        ALLOWED_TOOLS, TOOL_DEFINITIONS, AssistantAccessError, MatterToolRuntime,
    )

    class Revoked:
        def authorize(self, matter_id, actor_id):
            return False

    registered = [row["name"] for row in TOOL_DEFINITIONS]
    assert len(registered) == len(set(registered)) and set(registered) == ALLOWED_TOOLS
    for name in registered:
        runtime = MatterToolRuntime("review", "member", Revoked())
        with pytest.raises(AssistantAccessError):
            runtime.invoke(name, {}, call_id="task")
        denial, = runtime.trace
        assert (denial.tool_name, denial.call_id, denial.status) == (name, "task", "denied")
        assert denial.error and not denial.cited_refs and denial.receipt is None


def _rendered(kind, body):
    from io import BytesIO
    from zipfile import ZipFile

    if kind == "docx":
        with ZipFile(BytesIO(body)) as package:
            return package.read("word/document.xml").decode()
    return body.decode()


def test_appendix_every_renderer_retains_locators_and_filters_unapproved_rows():
    from case_intelligence.production_delta import fact_pack

    item = dict(section="Synthetic", fact="Confirmed", locator="Original7 Page9", sha256="f" * 64, approved=True)
    pack = fact_pack([item, dict(item, fact="Omitted", sha256="a" * 64, approved=False)])
    assert set(pack) == {"md", "csv", "docx"}
    for kind, body in pack.items():
        text = _rendered(kind, body)
        assert item["locator"] in text and item["sha256"] in text and "Confirmed" in text
        assert "Omitted" not in text and "a" * 64 not in text
    for key in ("locator", "sha256"):
        with pytest.raises(ValueError):
            fact_pack([{**item, key: ""}])


def test_every_chapter_renderer_preserves_both_originals_and_rejects_digest_drift():
    from hashlib import sha256

    from case_intelligence.trial_chapters import draft_chapter, outline

    def account(tag, excerpt):
        return dict(document_id=tag, source_version_id="version" + tag, source_name="Account" + tag,
                    location="page" + tag, support_token=tag * 40, original_sha256=tag * 64,
                    excerpt=excerpt, excerpt_digest=sha256(excerpt.encode()).hexdigest(), witness="Parker",
                    role="discovery_production", event="arrival")

    first = account("a", "A red car arrived.")
    second = account("b", "A blue car arrived.")
    chapter = draft_chapter(dict(first=first, second=second, ordered=False, differences=["color"]))
    for kind in ("md", "docx"):
        text = _rendered(kind, outline(chapter, kind))
        assert "order unresolved" in text
        for anchor in (first, second):
            for key in ("source_version_id", "location", "original_sha256", "excerpt_digest"):
                assert anchor[key] in text
        changed = deepcopy(chapter)
        changed["questions"][0]["anchor"]["excerpt"] = "A green car arrived."
        with pytest.raises(ValueError):
            outline(changed, kind)
