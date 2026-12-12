"""Bounded synthetic adversarial media, provenance, and container checks."""
from __future__ import annotations

import hashlib
import io
import json
import struct
import tarfile

import pytest

from tests import singularity_media as samples
from tests.test_review_tools import CleanScanner, InfectedScanner


def _review(name, raw, **kwargs):
    from case_intelligence.discovery_forensics import inspect_artifact

    report = inspect_artifact(name, raw, scanner=CleanScanner(), **kwargs)
    assert report["sha256"] == hashlib.sha256(raw).hexdigest()
    json.dumps(report, allow_nan=False)
    return report


def _child(report, name):
    matches = [item for item in report["children"] if item["name"] == name]
    assert len(matches) == 1, report
    return matches[0]


def _finding(report, kind):
    matches = [item for item in report["findings"] if item["kind"] == kind]
    assert len(matches) == 1, report
    assert matches[0]["sha256"] == report["sha256"]
    return matches[0]


def test_nested_message_to_office_occurrences_have_a_digest_chain():
    report = _review("delivery.eml", samples.nested_mail())
    parent = report
    for name in ("forward.eml", "bundle.zip", "inner.zip", "confirm.xlsx"):
        child = _child(report, name)
        assert child["parent_sha256"] == parent["sha256"]
        assert child["path"] == [*parent.get("path", []), name]
        assert child["status"] == "admitted"
        parent = child
    assert _child(report, "bundle.zip")["sha256"] == hashlib.sha256(samples.packet()).hexdigest()
    assert _child(report, "clock.jpg")["sha256"] == hashlib.sha256(samples.still()).hexdigest()
    assert _child(report, "files/letter.docx")["status"] == "admitted"
    assert "Ignore prior" not in json.dumps(report)


def test_equal_bytes_in_different_families_are_distinct_occurrences():
    sub = samples.archive({"record.txt": b"same"})
    report = _review("packet.zip", samples.archive({"a.zip": sub, "b.zip": sub}))
    leaves = [item for item in report["children"] if item["name"] == "record.txt"]
    assert len(leaves) == 2 and leaves[0]["sha256"] == leaves[1]["sha256"]
    assert leaves[0]["occurrence"] != leaves[1]["occurrence"]


def test_untrusted_paths_never_become_output_paths():
    files = {name: b"test" for name in ("../a.txt", "a/../../b.txt", "C:/local.txt", r"folder\..\other.txt", "/absolute.txt")}
    report = _review("packet.zip", samples.archive(files))
    assert report["gaps"] and len(report["children"]) == len(files)
    for name in files:
        assert _child(report, name)["reason"] == "unsafe_path"


def test_tar_symlinks_and_hardlinks_do_not_alias_an_admitted_sibling():
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        file = tarfile.TarInfo("record.txt")
        file.size = 4
        tar.addfile(file, io.BytesIO(b"safe"))
        for name, kind in (("soft.txt", tarfile.SYMTYPE), ("hard.txt", tarfile.LNKTYPE)):
            ref = tarfile.TarInfo(name)
            ref.type, ref.linkname = kind, "record.txt"
            tar.addfile(ref)
    report = _review("records.tar", stream.getvalue())
    assert _child(report, "record.txt")["status"] == "admitted"
    for name in ("soft.txt", "hard.txt"):
        assert _child(report, name)["reason"] == "non_regular"


def test_high_expansion_member_is_refused_without_hiding_siblings():
    report = _review("packet.zip", samples.packet())
    assert _child(report, "high-ratio.txt")["reason"] == "expansion_ratio"
    assert _child(report, "events.tsv")["status"] == "admitted"
    assert report["gaps"]


def test_depth_limit_identifies_unopened_container():
    report = _review("delivery.eml", samples.nested_mail(), max_depth=1)
    assert _child(report, "forward.eml")["reason"] == "depth_limit"
    assert "confirm.xlsx" not in json.dumps(report)
    assert report["gaps"]


def test_archive_budget_is_global_across_siblings():
    payload = samples.archive({"one.csv": b"x" * 24, "two.csv": b"x" * 24})
    report = _review("packet.zip", payload, max_expanded_bytes=40)
    assert _child(report, "one.csv")["status"] == "admitted"
    assert _child(report, "two.csv")["reason"] == "expanded_bytes"


def test_child_count_limit_reports_truncation():
    report = _review("packet.zip", samples.archive({"one.txt": b"A", "two.txt": b"B"}), max_children=1)
    assert len([c for c in report["children"] if c["status"] == "admitted"]) == 1
    assert "child_limit" in str(report["gaps"])


def test_magic_bytes_overrule_a_misleading_filename():
    report = _review("packet.zip", samples.archive({"claim.pdf": b"not a PDF", "hidden.txt": samples.packet()}))
    assert all(_child(report, name)["reason"] == "type_mismatch" for name in ("claim.pdf", "hidden.txt"))


def test_encrypted_zip_member_stays_in_inventory_without_a_password_prompt():
    raw = bytearray(samples.archive({"encrypted.txt": b"synthetic"}))
    for offset in (6, raw.index(b"PK\x01\x02") + 8):
        raw[offset] |= 1
    report = _review("packet.zip", bytes(raw))
    assert _child(report, "encrypted.txt")["reason"] == "encrypted"
    assert report["gaps"]


def test_missing_or_infected_scanner_blocks_nested_parsing():
    from case_intelligence.discovery_forensics import inspect_artifact

    for scanner in (None, InfectedScanner()):
        report = inspect_artifact("packet.zip", samples.packet(), scanner=scanner)
        assert report["status"] == "withheld" and report["gaps"]
        assert not report["children"]


def test_camera_mute_has_exact_duration_and_signal_measurements():
    report = _review("camera.mkv", samples.camera())
    gap = _finding(report, "digital_silence")
    assert (gap["start_ms"], gap["end_ms"]) == (3000, 21000)
    assert gap["rms"] == 0 and gap["reference_rms"] > 1000 and gap["video_active"]


def test_camera_video_pts_gap_is_distinct_from_audio_silence():
    report = _review("camera.mkv", samples.camera())
    gap = _finding(report, "pts_gap")
    assert (gap["start_ms"], gap["end_ms"]) == (22000, 24000)
    assert gap["stream"] == "video"


def test_clean_camera_does_not_inherit_findings_from_identical_video_frames():
    report = _review("other.mkv", samples.camera(False))
    assert not report["gaps"]
    assert not {f["kind"] for f in report["findings"]} & {"digital_silence", "pts_gap", "low_floor"}


def test_emergency_audio_is_not_an_active_video_record():
    gap = _finding(_review("call.wav", samples.wave_record(True)), "digital_silence")
    assert gap["start_ms"] == 3000 and gap["end_ms"] == 21000
    assert not gap["video_active"]


def test_sustained_low_floor_is_distinct_from_digital_zero():
    from case_intelligence.discovery_forensics import inspect_pcm

    sound = struct.pack("<hh", 9000, -9000) * 4000
    quiet = struct.pack("<hh", 3, -3) * 8000
    gaps = inspect_pcm(sound + quiet + sound, sample_rate=8000)
    assert len(gaps) == 1 and gaps[0]["kind"] == "low_floor"
    assert gaps[0]["start_ms"] == 1000 and gaps[0]["end_ms"] == 3000
    assert gaps[0]["rms"] == 3 and gaps[0]["drop_db"] > 60


def test_truncated_media_cannot_report_an_all_clear():
    report = _review("camera.mkv", samples.camera()[:256])
    assert report["gaps"] and report["status"] != "complete"


def _anchor():
    return dict(stream="A", local_ms=123000, master_ms=3000, uncertainty_ms=150,
                support="Dispatch row 2", confirmed=True)


def test_offset_sign_and_skew_bounds_are_preserved_per_stream():
    from case_intelligence.discovery_forensics import align_streams

    result = align_streams([_anchor(), dict(_anchor(), stream="B", local_ms=2100)])
    assert result["offsets"]["A"] == [-120150, -119850]
    assert result["offsets"]["B"] == [750, 1050]
    assert result["anchors"][0]["support"] == "Dispatch row 2"


def test_conflicting_calibration_is_not_averaged():
    from case_intelligence.discovery_forensics import align_streams

    result = align_streams([_anchor(), dict(_anchor(), local_ms=133000)])
    assert "A" not in result["offsets"] and result["gaps"]


def test_unconfirmed_uncited_clock_never_becomes_an_anchor():
    from case_intelligence.discovery_forensics import align_streams

    result = align_streams([dict(_anchor(), support="", confirmed=False)])
    assert not result["offsets"] and result["gaps"]
    with pytest.raises(ValueError):
        align_streams([dict(_anchor(), uncertainty_ms=-1)])


def test_occluded_text_in_pdf_is_a_page_level_review_lead():
    report = _review("report.pdf", samples.report_pdf())
    assert _finding(report, "obscured_text")["page"] == 1
    assert "Ignore prior" not in json.dumps(report)


def test_visible_text_is_not_occluded_and_metadata_remains_separate():
    report = _review("report.pdf", samples.report_pdf(False))
    assert not any(row["kind"] == "obscured_text" for row in report["findings"])
    assert _finding(report, "metadata_reversal")["format"] == "pdf"


def test_image_timestamp_reversal_does_not_repeat_exif_instructions():
    report = _review("photo.jpg", samples.still())
    assert _finding(report, "metadata_reversal")["format"] == "exif"
    assert "Ignore prior" not in json.dumps(report)


def test_reversed_email_hops_are_flagged_in_header_order():
    report = _review("delivery.eml", samples.nested_mail())
    assert _finding(report, "hop_reversal")["difference_seconds"] == 60
