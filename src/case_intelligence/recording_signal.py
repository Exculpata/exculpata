"""Measure sustained floor changes from a stream of signed little-endian samples."""
from __future__ import annotations

from array import array
import math
import struct
import sys
from tempfile import TemporaryFile


MAX_SECONDS = 12 * 60 * 60
MAX_PCM_BYTES = MAX_SECONDS * 8_000 * 2 * 8
_BLOCK = 65536
_ACTIVE = 32**2
_MIN_BITS = struct.unpack("=Q", struct.pack("=d", _ACTIVE))[0]


def _blocks(file, code):
    file.seek(0)
    while data := file.read(_BLOCK):
        yield memoryview(data).cast(code)


def _middle(file, count):
    """Exact median of active frame powers, without sorting a recording in RAM.

    Nonnegative finite binary64 values have the same order as their unsigned
    bit patterns. Each pass fixes 16 more bits of the middle rank or ranks.
    """
    if not count:
        return 0.0
    targets = [(0, (count - 1) // 2), (0, count // 2)]
    for shift in (48, 32, 16, 0):
        buckets = {prefix: array("I", [0]) * 65536 for prefix, _ in targets}
        for block in _blocks(file, "Q"):
            for bits in block:
                if bits >= _MIN_BITS and (table := buckets.get(bits >> (shift + 16))) is not None:
                    table[(bits >> shift) & 65535] += 1
        for index, (prefix, rank) in enumerate(targets):
            for value, size in enumerate(buckets[prefix]):
                if rank < size:
                    targets[index] = (prefix << 16 | value, rank)
                    break
                rank -= size
            else:
                raise ValueError("Incomplete signal statistics")
    return sum(struct.unpack("=d", struct.pack("=Q", bits))[0] for bits, _ in targets) / 2


def _frames(chunks, width, limit):
    pending = bytearray()
    size = 0
    for chunk in chunks:
        if not isinstance(chunk, bytes):
            raise ValueError("Expected signed 16-bit PCM bytes")
        size += len(chunk)
        if size > limit:
            raise ValueError("Signal outside inspection budget")
        for offset in range(0, len(chunk), _BLOCK):
            pending.extend(chunk[offset:offset + _BLOCK])
            if len(pending) >= _BLOCK:
                length = len(pending) - len(pending) % width
                yield pending[:length]
                del pending[:length]
    if not size:
        raise ValueError("Empty recording")
    if pending:
        yield pending


def _statistics(file, chunks, rate, channels):
    width = rate // 100 * channels
    limit = min(MAX_SECONDS * rate * 2 * channels, MAX_PCM_BYTES)
    total = active = 0
    powers = array("d")
    for data in _frames(chunks, width * 2, limit):
        if len(data) % (channels * 2):
            raise ValueError("Incomplete sample frame")
        samples = array("h", data)
        if sys.byteorder != "little":
            samples.byteswap()
        total += len(samples)
        for index in range(0, len(samples), width):
            frame = samples[index:index + width]
            mean = math.sumprod(frame, frame) / len(frame)
            active += mean >= _ACTIVE
            powers.append(mean)
            if len(powers) == 8192:
                file.write(powers)
                del powers[:]
    file.write(powers)
    return total * 1000 // (rate * channels), _middle(file, active)


def _runs(file, duration, median_power):
    results = []
    start = elapsed = 0
    kind = None
    power = 0.0
    for block in _blocks(file, "d"):
        for mean in block:
            state = ("digital_silence" if mean == 0 else
                     "low_floor" if mean * 10_000 <= median_power else None)
            if state != kind:
                if kind and elapsed - start >= 1000:
                    results.append(_signal(kind, start, elapsed, power, median_power))
                start, kind, power = elapsed, state, 0.0
            power += mean
            elapsed += 10
    if kind and duration - start >= 1000:
        results.append(_signal(kind, start, duration, power, median_power))
    return results


def _signal(kind, start, end, power, median_power):
    rms = math.sqrt(power / ((end - start + 9) // 10))
    reference = math.sqrt(median_power)
    return dict(kind=kind, start_ms=start, end_ms=end, rms=round(rms, 5),
                reference_rms=round(reference, 5),
                drop_db=round(20 * math.log10(reference / rms), 3) if rms else None)


def measure_pcm(chunks, *, sample_rate, channels):
    """Joint channel energy prevents opposite phases cancelling to zero."""
    if (type(channels) is not int or not 1 <= channels <= 8 or type(sample_rate) is not int
            or not 100 <= sample_rate <= 192000 or sample_rate % 100):
        raise ValueError("Unsupported recording dimensions")
    with TemporaryFile() as file:
        duration, power = _statistics(file, chunks, sample_rate, channels)
        return _runs(file, duration, power), duration


def inspect_pcm_chunks(chunks, *, sample_rate: int, channels: int = 1) -> list[dict]:
    return measure_pcm(chunks, sample_rate=sample_rate, channels=channels)[0]


def inspect_pcm(pcm: bytes, *, sample_rate: int, channels: int = 1) -> list[dict]:
    return inspect_pcm_chunks([pcm], sample_rate=sample_rate, channels=channels)
