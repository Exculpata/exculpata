"""Clock intervals, track isolation and clip alignment without identity inference."""
from __future__ import annotations

import struct

import pytest

from case_intelligence.discovery_forensics import inspect_artifact
from tests.omega_crucible_media import digest, tracks
from tests.test_review_tools import CleanScanner


@pytest.mark.parametrize("duration", [12, 615])
def test_pcm_in_second_track_survives_legacy_time_boundary(duration):
    raw = tracks(duration)
    report = inspect_artifact("camera.mkv", raw, scanner=CleanScanner())
    assert not report["gaps"]
    assert {s["index"] for s in report["tracks"] if s["type"] == "audio"} == {0, 1}
    mute, = [r for r in report["findings"] if r["kind"] == "digital_silence"]
    assert mute["track"] == 1 and mute["sha256"] == digest(raw)
    assert abs(mute["start_ms"] - (duration - 7) * 1000) <= 10
    assert abs(mute["end_ms"] - (duration - 4) * 1000) <= 10


@pytest.mark.parametrize("chunk", [1, 143, 4096, 8191])
def test_low_floor_and_silence_survive_unaligned_decoder_reads(chunk):
    from case_intelligence.recording_forensics import inspect_pcm_chunks

    loud = struct.pack("<hh", 1200, -1200) * 300
    quiet = struct.pack("<hh", 1, -1) * 200
    raw = loud + quiet + loud + bytes(len(quiet)) + loud
    signals = inspect_pcm_chunks((raw[i:i+chunk] for i in range(0, len(raw), chunk)), sample_rate=200)
    assert [(s["kind"], s["start_ms"], s["end_ms"]) for s in signals] == [
        ("low_floor", 3000, 5000), ("digital_silence", 8000, 10000)]


def anchor(t, delta, uncertainty=1):
    return dict(stream="camera", local_ms=t, master_ms=t + delta, uncertainty_ms=uncertainty,
                support=f"Sync row at {t}", confirmed=True)


@pytest.mark.parametrize("drift", [-175, 0, 10, 200])
def test_affine_clock_envelope_contains_every_feasible_endpoint(drift):
    from case_intelligence.recording_forensics import clock_bounds

    data = [anchor(0, 40), anchor(1000000, 40 + drift)]
    result = clock_bounds(data, max_ppm=300)
    assert not result["gaps"]
    model = result["streams"]["camera"]
    assert model["ppm"] == [drift-2, drift+2] and model["offset_ms"] == [39, 41]
    assert model["anchors"] == data


@pytest.mark.parametrize("corruption", [anchor(0, -30), anchor(500000, 290), anchor(2000000, -900)])
def test_incompatible_anchors_never_get_averaged(corruption):
    from case_intelligence.recording_forensics import clock_bounds

    result = clock_bounds([anchor(0, 40), anchor(1000000, 140), corruption], max_ppm=300)
    assert "camera" not in result["streams"] and result["gaps"]
    assert corruption["support"] in str(result["gaps"])


def test_transcript_report_and_mute_align_with_independent_uncertainty():
    from case_intelligence.recording_forensics import align_timeline

    anchors = [anchor(0, 40), anchor(1000000, 140)]
    events = [
        dict(kind="transcript", stream="camera", start_ms=500000, end_ms=501000,
             support="Transcript turn 1", asr=True, diarization=True),
        dict(kind="silence", stream="camera", start_ms=499000, end_ms=501000, support="Track 2"),
        dict(kind="report", stream="master", start_ms=500010, end_ms=500100, support="Report p. 4"),
    ]
    result = align_timeline(anchors, events, max_ppm=300)
    assert [e["kind"] for e in result["events"]] == ["silence", "report", "transcript"]
    last = result["events"][-1]
    assert last["master_start"] == [500089, 500091]
    assert last["support"] == "Transcript turn 1" and last["asr"] and last["diarization"]
    assert last["start_ms"] == 500000 and last["end_ms"] == 501000


def test_transition_in_codec_configuration_retains_track_and_position():
    from case_intelligence.recording_forensics import stream_transitions

    rows = [dict(track=1, pts_ms=0, codec="aac", rate=48000),
            dict(track=2, pts_ms=0, codec="opus", rate=48000),
            dict(track=1, pts_ms=1200, codec="aac", rate=44100),
            dict(track=2, pts_ms=2300, codec="aac", rate=48000)]
    result = stream_transitions(iter(rows))
    assert [(f["track"], f["start_ms"], f["kind"]) for f in result] == [
        (1, 1200, "sample_rate_change"), (2, 2300, "codec_change")]
