"""Power statistics must survive unaligned incremental reads and long recordings."""
from __future__ import annotations

from itertools import repeat
import math
import random
import statistics
import struct
import tracemalloc

import pytest

from case_intelligence import recording_forensics as audio


def sample(level, count=1):
    return struct.pack("<h", level) * count


def test_zero_and_lower_nonzero_floor_are_separate_observations():
    samples = [sample(2000, 110), sample(1, 100), sample(0, 100), sample(0, 2), sample(4, 130)]
    result = audio.inspect_pcm(b"".join(samples), sample_rate=100)
    assert [(s["kind"], s["start_ms"], s["end_ms"]) for s in result] == [
        ("low_floor", 1100, 2100), ("digital_silence", 2100, 3120), ("low_floor", 3120, 4420)]
    assert result[1]["drop_db"] is None and result[1]["rms"] == 0


@pytest.mark.parametrize("rows", [1, 2, 3, 1003, 33332])
def test_median_power_is_exact_across_spool_blocks(rows):
    rng = random.Random(7221)
    levels = [rng.randint(-32768, 32767) for _ in range(rows)]
    powers = [level**2 for level in levels if abs(level) >= 32]
    expected = math.sqrt(statistics.median(powers))
    raw = sample(0, 300) + b"".join(sample(i, 3) for i in levels)
    results = audio.inspect_pcm_chunks((raw[j:j+123] for j in range(0, len(raw), 123)), sample_rate=300)
    assert results[0]["reference_rms"] == round(expected, 5)


@pytest.mark.parametrize("data,rate,channels", [
    ([], 100, 1), ([b""], 100, 1), ([b"\x00", b"\x01\x02"], 100, 1),
    ([sample(333, 3)], 100, 2), ([1], 100, 1), ([b""]*4, 0, 1),
    ([sample(0, 300)], 101, 1), ([sample(10)], 100, True), ([sample(2)], 100, 9),
])
def test_reject_partial_frames_and_invalid_recordings(data, rate, channels):
    with pytest.raises(ValueError):
        audio.inspect_pcm_chunks(data, sample_rate=rate, channels=channels)


def test_last_partial_window_is_bounded_by_sample_count():
    for count in (7999, 8000, 8040):
        result = audio.inspect_pcm_chunks([sample(0, count)], sample_rate=8000)
        if count < 8000:
            assert not result
        else:
            assert result[0]["end_ms"] == count * 1000 // 8000


def test_stereo_phase_and_small_reads_do_not_obscure_one_channel():
    pair = struct.pack("<hh", 2500, -2500) * 3000
    one = struct.pack("<hh", 0, 2200) * 2000
    raw = pair + one + bytes(8000) + pair
    result = audio.inspect_pcm_chunks((raw[j:j+3] for j in range(0, len(raw), 3)), sample_rate=1000, channels=2)
    assert len(result) == 1
    assert result[0]["start_ms"] == 5000 and result[0]["end_ms"] == 7000


def test_duration_does_not_determine_resident_python_storage():
    chunk = sample(200, 80_000)

    def read():
        yield from repeat(chunk, 38)
        yield sample(0, 8000)
        yield chunk

    tracemalloc.start()
    try:
        result = audio.inspect_pcm_chunks(read(), sample_rate=8000)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024**2
    assert result[0]["start_ms"] == 380000 and result[0]["end_ms"] == 381000


def test_floor_threshold_uses_the_median_of_active_power_even_for_sparse_activity():
    result = audio.inspect_pcm_chunks([sample(9, 200), sample(1000, 2), sample(10, 101)], sample_rate=100)
    assert [(r["rms"], r["drop_db"]) for r in result] == [(9.0, 40.915), (10.0, 40.0)]
