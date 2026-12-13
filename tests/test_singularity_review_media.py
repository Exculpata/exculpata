"""Synthetic original inspection regressions against 1b660160d161c7fa741995a84fe788ff49391f0a."""
from __future__ import annotations

import io
from pathlib import Path
import stat
import struct
import subprocess
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

import pytest

from case_intelligence.discovery_forensics import inspect_artifact
from case_intelligence.recording_forensics import overlay_delta, recording_review
from tests.singularity_media import report_pdf, wave_record
from tests.test_review_tools import CleanScanner


@pytest.fixture(scope="module", params=["mp4", "mov"])
def camera(request, tmp_path_factory):
    container = request.param
    path = tmp_path_factory.mktemp("movie") / ("camera." + container)
    subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-threads", "1",
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=5:duration=24",
        "-f", "wav", "-i", "pipe:0",
        "-vf", r"setpts=PTS+gte(T\,22)*2/TB", "-fps_mode", "passthrough",
        "-c:v", "mpeg4", "-bf", "2", "-q:v", "3", "-threads", "1",
        "-c:a", "alac", "-f", container, str(path),
    ], input=wave_record(mute=True), timeout=15, check=True)
    raw = path.read_bytes()
    offset, kinds = 0, []
    while offset < len(raw):
        size, kind = struct.unpack_from(">I4s", raw, offset)
        assert 8 <= size <= len(raw) - offset
        kinds.append(kind)
        offset += size
    assert kinds[-1] == b"moov" and kinds.index(b"mdat") < len(kinds) - 1
    return path.suffix, raw


def test_tail_moov_preserves_mute_and_video_gap(camera):
    suffix, raw = camera
    findings, gaps = [], []
    recording_review(suffix, raw, findings, gaps)
    assert not gaps
    mute, = [row for row in findings if row["kind"] == "digital_silence"]
    assert (mute["start_ms"], mute["end_ms"], mute["video_active"]) == (3000, 21000, True)
    splice, = [row for row in findings if row["kind"] == "pts_gap"]
    assert (splice["stream"], splice["start_ms"], splice["end_ms"]) == ("video", 22000, 24000)


def test_movie_input_is_read_only_local_and_removed_after_decode(camera, monkeypatch):
    suffix, raw = camera
    original = subprocess.run
    paths = []

    def observe(command, **kwargs):
        if "-protocol_whitelist" in command:
            assert command[command.index("-protocol_whitelist") + 1] == "file"
            assert command[command.index("-enable_drefs") + 1] == "0"
            assert command[command.index("-use_absolute_path") + 1] == "0"
            source = Path(command[command.index("-i") + 1])
            assert source.is_absolute() and source.read_bytes() == raw
            assert stat.S_IMODE(source.stat().st_mode) == 0o400
            assert stat.S_IMODE(source.parent.stat().st_mode) == 0o700
            paths.append(source)
        return original(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", observe)
    recording_review(suffix, raw, [], [])
    assert len(paths) == 2 and all(not path.parent.exists() for path in paths)


def test_reject_truncated_movie_and_nonlocal_references(camera):
    suffix, raw = camera
    external = raw.replace(b"url \x00\x00\x00\x01", b"url \x00\x00\x00\x00", 1)
    assert raw != external
    for data in (raw[:-1], raw[:len(raw) // 2], external, b"#EXTM3U\nhttps://example.test/chunk.ts\n"):
        report = inspect_artifact("camera" + suffix, data, scanner=CleanScanner())
        assert report["gaps"] and not report["findings"] and report["status"] != "complete"


@pytest.mark.parametrize("binary", ["ffprobe", "ffmpeg"])
def test_decoder_warning_does_not_hide_measured_silence(monkeypatch, binary):
    original = subprocess.run
    warned = []

    def warn(command, **kwargs):
        result = original(command, **kwargs)
        if any(Path(arg).name == binary for arg in command):
            kwargs["stderr"].write(b"[warning] benign muxer notice\n")
            warned.append(binary)
        return result

    monkeypatch.setattr(subprocess, "run", warn)
    findings, gaps = [], []
    recording_review(".wav", wave_record(mute=True), findings, gaps)
    assert warned == [binary] and not gaps
    assert [row["kind"] for row in findings] == ["digital_silence"]


def test_error_diagnostic_even_on_zero_exit_is_incomplete(monkeypatch):
    original = subprocess.run

    def error(command, **kwargs):
        result = original(command, **kwargs)
        kwargs["stderr"].write(b"[error] incomplete stream\n")
        return result

    monkeypatch.setattr(subprocess, "run", error)
    with pytest.raises(ValueError):
        recording_review(".wav", wave_record(mute=True), [], [])


def test_invalid_raster_is_never_passed_to_overlay_ocr(monkeypatch):
    from case_intelligence import recording_forensics

    def incomplete(binary, *args, **kwargs):
        assert binary == "ffmpeg"
        return b"P5\n640 480\n255\n\x00"

    monkeypatch.setattr(recording_forensics, "decode", incomplete)
    findings, gaps = [], []
    recording_forensics._overlay_review([], b"", "2026-01-01T00:00:00Z", 0, findings, gaps)
    assert not findings and gaps == ["first_frame_overlay_clock_unresolved"]


def test_invalid_clock_minute_cannot_be_normalized_to_a_comparable_offset():
    assert overlay_delta("2026-11-01T05:59:59Z", "2026-11-01T06:59:59+00:60") is None


@pytest.mark.parametrize("method", [ZIP_STORED, ZIP_DEFLATED])
def test_partial_member_cannot_be_promoted_as_a_whole_original(method):
    prefix = b"First statement."
    output = io.BytesIO()
    with ZipFile(output, "w", compression=method) as writer:
        writer.writestr("account.txt", prefix + b" Later correction.")
        writer.writestr("separate.txt", b"Separate account.")
    data = bytearray(output.getvalue())
    for offset in (14, data.index(b"PK\x01\x02") + 16):
        struct.pack_into("<I", data, offset, zlib.crc32(prefix))
        struct.pack_into("<I", data, offset + 8, len(prefix))
    report = inspect_artifact("packet.zip", bytes(data), scanner=CleanScanner())
    first, second = report["children"]
    assert first["status"] == "withheld" and "sha256" not in first
    assert second["status"] == "admitted" and report["gaps"]


def test_out_of_page_pdf_box_is_not_published_as_a_locator(monkeypatch):
    from case_intelligence import document_forensics

    def render(binary, *args, **kwargs):
        return {
            "pdftotext": b'<html><body><doc><page width="10" height="10">'
                         b'<word xMin="0" yMin="0" xMax="1e30" yMax="10">Gate</word>'
                         b'</page></doc></body></html>',
            "pdftoppm": b"P5\n10 10\n255\n" + bytes(100),
            "tesseract": b"",
        }[binary]

    monkeypatch.setattr(document_forensics, "decode", render)
    report = inspect_artifact("record.pdf", report_pdf(), scanner=CleanScanner())
    assert "page_1_comparison_unavailable" in report["gaps"]
    assert not report["findings"]


def test_corrupt_packet_flag_cannot_supply_a_signal_timeline(monkeypatch):
    from case_intelligence import recording_forensics

    def corrupt(binary, *args, **kwargs):
        if binary == "ffprobe":
            return (b'{"streams":[{"index":0,"codec_type":"audio","channels":1}],'
                    b'"packets":[{"stream_index":0,"flags":"K_C","pts_time":"0",'
                    b'"dts_time":"0","duration_time":"1"}],"format":{}}')
        return bytes(16_000)

    monkeypatch.setattr(recording_forensics, "decode", corrupt)
    with pytest.raises(ValueError):
        recording_review(".wav", wave_record(), [], [])


def test_streamable_movie_with_an_external_data_reference_is_rejected(tmp_path):
    path = tmp_path / "audio.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "wav", "-i", "pipe:0",
                    "-c:a", "alac", "-movflags", "+faststart", str(path)],
                   input=wave_record(mute=True), check=True, timeout=15)
    raw = path.read_bytes()
    assert raw.index(b"moov") < raw.index(b"mdat")
    assert inspect_artifact(path.name, raw, scanner=CleanScanner())["status"] == "complete"
    external = raw.replace(b"url \x00\x00\x00\x01", b"url \x00\x00\x00\x00", 1)
    assert external != raw
    start = raw.index(b"mdat") + 4
    corrupt = raw[:start] + bytes(len(raw) - start)
    for data in (external, corrupt, raw[:-1]):
        report = inspect_artifact(path.name, data, scanner=CleanScanner())
        assert report["gaps"] and not report["findings"]


def test_discarded_aac_priming_never_shifts_the_reported_dropout(tmp_path):
    path = tmp_path / "signal.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "wav", "-i", "pipe:0",
                    "-c:a", "aac", "-movflags", "+faststart", str(path)],
                   input=wave_record(mute=True), check=True, timeout=15)
    raw = path.read_bytes()
    report = inspect_artifact(path.name, raw, scanner=CleanScanner())
    assert not report["gaps"]
    gap, = [row for row in report["findings"] if row["kind"] in ("digital_silence", "low_floor")]
    assert abs(gap["start_ms"] - 3000) <= 50 and abs(gap["end_ms"] - 21000) <= 50


def test_mime_expansion_budget_applies_before_decoding_base64(monkeypatch):
    from case_intelligence import container_evidence

    raw = (b"Content-Type: multipart/mixed; boundary=synthetic\n\n"
           b"--synthetic\nContent-Type: text/plain\nContent-Disposition: attachment; filename=large.txt\n"
           b"Content-Transfer-Encoding: base64\n\nYWJj\n--synthetic--\n")

    def unexpected_decode(*args, **kwargs):
        pytest.fail("An over-budget attachment must be withheld before expansion")

    monkeypatch.setattr(container_evidence.base64, "b64decode", unexpected_decode)
    report = inspect_artifact("packet.eml", raw, scanner=CleanScanner(), max_expanded_bytes=2)
    assert report["children"][0]["reason"] == "expanded_bytes"


def test_incomplete_mime_escape_cannot_disappear_from_an_admitted_original():
    raw = (b"Content-Type: multipart/mixed; boundary=synthetic\n\n"
           b"--synthetic\nContent-Type: text/plain\nContent-Disposition: attachment; filename=account.txt\n"
           b"Content-Transfer-Encoding: quoted-printable\n\nFirst statement=\n--synthetic--\n")
    report = inspect_artifact("packet.eml", raw, scanner=CleanScanner())
    assert report["gaps"] and report["children"][0]["status"] == "withheld"
