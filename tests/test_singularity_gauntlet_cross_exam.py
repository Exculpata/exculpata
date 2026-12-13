"""Attributed accounts at the synthetic Harbor gate. Human review stays separate."""
import io
from xml.etree import ElementTree
import zipfile

import pytest

from tests.test_singularity_gauntlet_case_engine import span


def compare(left="A red van arrived.", right="A blue van arrived.", **options):
    from case_intelligence.trial_chapters import witness_drift
    first = span("call", left, location="00:04–00:08", clip_ms=[4000, 8000])
    second = span("report", right, recorded_at="2026-09-02T05:00:00Z",
                  bbox=[10, 40, 140, 90], **options)
    return witness_drift([second, first])


def chapter():
    from case_intelligence.trial_chapters import draft_chapter
    change, = compare()["changes"]
    return draft_chapter(change)


def test_chronology_uses_instants_instead_of_lexical_local_dates():
    from case_intelligence.trial_chapters import witness_drift
    a = span("a", "A red van.", recorded_at="2026-11-01T01:30:00-04:00")
    b = span("b", "A blue van.", recorded_at="2026-11-01T01:10:00-05:00")
    assert [r["document_id"] for r in witness_drift([b, a])["accounts"]] == ["a", "b"]


@pytest.mark.parametrize("left,right,kind", [
    ("A red van.", "A blue van.", "color"),
    ("I could see the gate.", "I could not see the gate.", "visibility"),
    ("There were 2 crates.", "There were 5 crates.", "quantity"),
    ("Arrival 2026-10-01T03:30:00Z.", "Arrival 2026-10-01T04:30:00Z.", "time"),
])
def test_cited_changes_keep_exact_words(left, right, kind):
    change, = compare(left, right)["changes"]
    assert kind in change["differences"]
    assert change["first"]["excerpt"] == left and change["second"]["excerpt"] == right


def test_no_cross_event_drift():
    assert not compare(event="dock")["changes"]


def test_no_cross_witness_drift():
    assert not compare(witness="Second")["changes"]


def test_equivalent_clocks_do_not_generate_impeachment():
    result = compare("At 2026-10-01T01:30:00-04:00.", "At 2026-10-01T05:30:00Z.")
    assert not result["changes"]


def test_ambiguous_clock_does_not_drive_a_confrontation():
    result = compare("At 2026-11-01 01:05.", "At 2026-11-01T05:06:00Z.")
    assert not result["changes"] and result["gaps"]


def test_omission_after_report_exposure_is_labeled_for_review():
    result = compare("A van arrived.", "After reviewing the report I saw a red van.")
    change, = result["changes"]
    assert "color" in change["new_details"] and "report" in change["exposure"]
    assert "review" in change["label"].lower()


def test_subsequent_repetition_is_not_the_first_appearance():
    from case_intelligence.trial_chapters import witness_drift
    rows = [
        span("first", "A van arrived."),
        span("next", "A red van arrived.", recorded_at="2026-09-02T09:00:00Z"),
        span("last", "A red van arrived.", recorded_at="2026-09-03T09:00:00Z"),
    ]
    result = witness_drift(rows)
    assert len(result["accounts"]) == 3
    assert [c["second"]["document_id"] for c in result["changes"] if "color" in c["new_details"]] == ["next"]


def test_four_steps_are_cited_and_last_admission_ends():
    rows = chapter()["questions"]
    assert [q["step"] for q in rows] == ["lock_in", "pivot", "confront", "expose"]
    assert [q["if_admits"] for q in rows] == ["pivot", "confront", "expose", "end"]
    assert all([q["anchor"]["support_token"] and q["question"].endswith("?") for q in rows])


def test_denial_preserves_precise_audio_and_page_confrontation_payloads():
    rows = chapter()["questions"]
    payloads = [q["if_denies_or_forgets"] for q in rows]
    assert any([p.get("clip_ms") == [4000, 8000] and p["witness"] == "Observer" for p in payloads])
    assert any([p.get("bbox") == [10, 40, 140, 90] and p["excerpt"] == "A blue van arrived." for p in payloads])


def test_editing_a_question_preserves_immutable_quote():
    from case_intelligence.trial_chapters import revise_chapter
    original = chapter()
    revised = revise_chapter(original, 0, "You gave this account?", expected_revision=original["revision"])
    assert revised["revision"] == original["revision"] + 1
    assert revised["questions"][0]["anchor"] == original["questions"][0]["anchor"]
    assert revised["questions"][0]["question"] == "You gave this account?"


def test_stale_edit_is_rejected():
    from case_intelligence.trial_chapters import revise_chapter
    current = chapter()
    with pytest.raises(ValueError):
        revise_chapter(current, 0, "Earlier account?", expected_revision=current["revision"] - 1)


def test_credit_links_keep_perception_and_benefit_as_review_topics():
    from case_intelligence.trial_chapters import draft_chapter
    change, = compare("A red van in poor lighting.", "A blue van. I was promised relocation assistance.")["changes"]
    links = draft_chapter(change)["credit"]
    assert {r["kind"] for r in links} >= {"benefit", "perception"}
    assert all([r["anchor"]["original_sha256"] for r in links])


def test_markdown_preserves_branches_and_anchors():
    from case_intelligence.trial_chapters import outline
    text = outline(chapter(), "md").decode()
    assert "A red van arrived." in text and "A blue van arrived." in text
    assert "00:04–00:08" in text and "p. 4" in text and "denies" in text.lower()


def test_docx_has_a_real_document_with_the_cited_working_draft():
    from case_intelligence.trial_chapters import outline
    with zipfile.ZipFile(io.BytesIO(outline(chapter(), "docx"))) as doc:
        assert "[Content_Types].xml" in doc.namelist()
        text = "".join(ElementTree.fromstring(doc.read("word/document.xml")).itertext())
        assert "A red van arrived." in text and "p. 4" in text and "draft" in text.lower()
