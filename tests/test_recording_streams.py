"""Synthetic packet, subprocess and source-intake checks for recording inspection."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import subprocess

from fastapi.testclient import TestClient
import pytest

from case_intelligence import forensic_process_helper as decoder
from case_intelligence import recording_forensics as analysis
from case_intelligence.discovery_forensics import inspect_artifact, inspect_document
from case_intelligence.source_playback import _probe_media
from case_intelligence.upload_contracts import canonical_media_type
from tests.omega_crucible_media import tracks
from tests.singularity_media import wave_record
from tests.test_media_preflight import app_for, ObservedProcessor
from tests.test_matter_media_workflow import ACTOR, _matter
from tests.test_review_tools import CleanScanner


def generate(*args, data=None):
    return subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-threads", "1",
                           *args, "-bitexact", "pipe:1"], check=True,
                          input=data, capture_output=True, timeout=30).stdout


def review(name, data):
    return inspect_artifact(name, data, scanner=CleanScanner())


def test_multiple_tracks_keep_independent_gaps_and_coverage():
    data = generate(
        "-f", "lavfi", "-i", "color=size=96x64:rate=10:duration=10",
        "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=8000:duration=8",
        "-f", "lavfi", "-i", "anullsrc=channel_layout=mono:sample_rate=8000:duration=10",
        "-filter_complex", "[1:a]asetpts=PTS+1/TB[late]",
        "-map", "0:v", "-map", "[late]", "-map", "2:a", "-threads", "1",
        "-c:v", "ffv1", "-c:a", "pcm_s16le", "-f", "matroska")
    result = review("camera.mkv", data)
    assert result["status"] == "complete"
    assert [t["index"] for t in result["tracks"]] == [0, 1, 2]
    assert [t["inspected_ms"] for t in result["tracks"]] == [10000, 8000, 10000]
    silence, = [f for f in result["findings"] if f["kind"] == "digital_silence"]
    assert silence["track"] == 2 and silence["video_active"] and silence["video_tracks"] == [0]
    leading, = [f for f in result["findings"] if f["kind"] == "leading_audio_gap"]
    assert leading["track"] == 1 and leading["video_track"] == 0
    drift, = [f for f in result["findings"] if f["kind"] == "desync"]
    assert drift["track"] == 1 and drift["video_track"] == 0
    assert drift["start_offset_ms"] == 1000 and drift["end_offset_ms"] == -1000


def test_timing_gap_on_one_track_does_not_disable_pcm_on_another():
    data = generate(
        "-f", "lavfi", "-i", "sine=sample_rate=8000:duration=5",
        "-f", "lavfi", "-i", "anullsrc=channel_layout=mono:sample_rate=8000:duration=6",
        "-filter_complex", r"[0:a]asetpts=PTS+gte(T\,3)/TB[cut]",
        "-map", "[cut]", "-map", "1:a", "-c:a", "pcm_s16le", "-f", "matroska")
    result = review("camera.mkv", data)
    gap, = [f for f in result["findings"] if f["kind"] == "pts_gap"]
    assert gap["track"] == 0 and gap["end_ms"] - gap["start_ms"] == 1000
    assert any("track_0" in reason and "unresolved" in reason for reason in result["gaps"])
    silence, = [f for f in result["findings"] if f["kind"] == "digital_silence"]
    assert silence["track"] == 1 and (silence["start_ms"], silence["end_ms"]) == (0, 6000)
    assert not result["tracks"][0]["inspected_ms"] and result["tracks"][1]["inspected_ms"] == 6000


def test_real_audio_sampling_frequency_splice():
    def segment(rate):
        return generate("-f", "lavfi", "-i", f"sine=frequency=660:sample_rate={rate}:duration=2",
                        "-c:a", "libmp3lame", "-write_xing", "0", "-id3v2_version", "0", "-f", "mp3")
    original, more = segment(44100), segment(48000)
    result = review("recorder.mp3", original + more)
    splice, = [row for row in result["findings"] if row["kind"] == "sample_rate_change"]
    assert splice["track"] == 0 and splice["before"] == 44100 and splice["after"] == 48000
    assert 1990 < splice["start_ms"] < 2070 and splice["byte_offset"] == len(original)
    assert result["gaps"] and not result["tracks"][0]["inspected_ms"]


@pytest.mark.parametrize("change", [{"pts_ms": 0.5}, {"track": True}, {"rate": -1}, {"codec": ""},
                                     {"rate": None}, {"codec": "a\nb"}, {"pts_ms": 10**25}])
def test_transition_observations_require_bounded_supported_values(change):
    with pytest.raises(ValueError):
        analysis.stream_transitions([dict({"track": 0, "pts_ms": 3, "rate": 8000, "codec": "aac"}, **change)])


def test_streaming_decoder_rejects_an_overrun_or_unread_tail():
    data = wave_record()
    args = ["-v", "level+error", "-nostdin", "-xerror", "-protocol_whitelist", "pipe", "-f", "wav",
            "-i", "pipe:0", "-map", "0:0", "-f", "s16le", "pipe:1"]
    for limit, consumer in [(1024, lambda chunks: sum(map(len, chunks))),
                            (10**6, lambda chunks: next(chunks))]:
        with pytest.raises(ValueError):
            decoder.decode("ffmpeg", args, data, consume=consumer, limit=limit)
    size = decoder.decode("ffmpeg", args, data, consume=lambda chunks: sum(map(len, chunks)), limit=10**6)
    assert size == len(data) - 44


def test_decoder_does_not_use_a_whole_output_file_for_packet_or_pcm(monkeypatch):
    raw = tracks()
    invoked = []
    original = subprocess.run

    def observe(cmd, **kwargs):
        if "-protocol_whitelist" in cmd:
            assert cmd[cmd.index("-protocol_whitelist") + 1] == "pipe"
            assert cmd[cmd.index("-f") + 1] == "matroska"
            fd = kwargs["stdout"]
            if not isinstance(fd, int):
                fd = fd.fileno()
            assert stat.S_ISFIFO(os.fstat(fd).st_mode)
            invoked.append(cmd[cmd.index("-map") + 1] if "-map" in cmd else "probe")
        return original(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", observe)
    result = review("room.mkv", raw)
    assert result["status"] == "complete" and invoked == ["probe", "0:0", "0:1"]


def test_bounded_media_probe_forces_a_local_demuxer_and_avoids_file_lists(monkeypatch, tmp_path):
    path = tmp_path / "record.wav"
    import wave
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        stream.writeframes(bytes(16000))
    original = subprocess.run
    observed = []

    def observe(command, **kwargs):
        observed.append(command)
        return original(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", observe)
    assert _probe_media(path, "audio/wav").duration_ms == 1000
    command, = observed
    assert command[command.index("-protocol_whitelist") + 1] == "file"
    assert command[command.index("-f") + 1] == "wav"


def test_matroska_upload_inspection_binds_the_staged_original(tmp_path, monkeypatch):
    path = tmp_path / "desk.mkv"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "matroska", "-i", "pipe:0",
                    "-map", "0", "-c", "copy", "-bitexact", str(path)], check=True, input=tracks())
    data = path.read_bytes()
    assert canonical_media_type(".mkv") == "video/x-matroska"
    with TestClient(app_for(tmp_path / "matter", ObservedProcessor())) as client:
        slug = _matter(client)
        response = client.post(f"/matters/{slug}/uploads",
                               files=[("files", (path.name, data, "video/x-matroska"))],
                               follow_redirects=False)
        assert response.status_code == 303
        bench = client.app.state.workbench
        matter = bench.matter(slug, ACTOR)
        bench.artifact_inspection.cancel_matter(matter.matter_id)
        store = bench.source_store(matter)
        doc, = store.documents.values()
        assert doc.size == len(data)
        captured = []
        original = analysis.media_input

        def stage(demux, raw):
            assert isinstance(raw, Path)
            assert raw != store.source_path(doc.document_id)
            assert stat.S_IMODE(raw.stat().st_mode) == 0o400
            assert stat.S_IMODE(raw.parent.stat().st_mode) == 0o700
            assert raw.read_bytes() == data
            captured.append(raw)
            return original(demux, raw)

        monkeypatch.setattr(analysis, "media_input", stage)
        result = inspect_document(store, doc)
        assert captured and all(not item.exists() for item in captured)
        assert result["status"] == "complete" and len(result["tracks"]) == 2
        mute, = [f for f in result["findings"] if f["kind"] == "digital_silence"]
        assert mute["track"] == 1 and mute["sha256"] == hashlib.sha256(data).hexdigest()
        assert result["source_version_id"] == doc.version_id
