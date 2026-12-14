"""Exercise the real cross-installation encrypted handoff with one generated PCM exhibit."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import resource
from secrets import token_hex
import struct
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

from case_intelligence.malware_scan import MalwareScanResult
from case_intelligence.portable_restore import export_matter, restore_matter
from case_intelligence.upload_contracts import MAX_UPLOAD_CHUNK_BYTES
from case_intelligence.workbench import CaseIntelligenceWorkbench

_MIB = 1024**2


def _pcm(size):
    channels, rate, bits = 8, 192000, 32
    frame = channels * bits // 8
    yield struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", size + 36, b"WAVE", b"fmt ", 16, 1,
                      channels, rate, rate * frame, frame, bits, b"data", size)
    block = bytes(range(256)) * (MAX_UPLOAD_CHUNK_BYTES // 256)
    for start in range(0, size, len(block)):
        yield block[:size - start]


class _GeneratedOnly:
    def __init__(self, expected):
        self.expected = expected
        self.checked = 0

    def scan(self, path):
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != self.expected:
                raise ValueError("Unexpected synthetic exhibit.")
        self.checked += 1
        return MalwareScanResult("clean", "synthetic digest control")


@contextmanager
def _workspace(parent, scanner, label):
    with (TemporaryDirectory(prefix="handoff-drill-", dir=parent) as temp,
          closing(CaseIntelligenceWorkbench(Path(temp), malware_scan_mode="all", malware_scanner=scanner)) as bench):
        actor = bench.workspace.upsert_principal("test", label, label, label)
        yield bench, actor.principal_id
        assert not bench._preservation_reservations


def _peak():
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 3)


def _admit(store, size):
    key, offset = "upload-item-" + uuid4().hex, 0
    for block in _pcm(size):
        offset = store.append_resumable_chunk(key, offset=offset, expected_size=size + 44, chunk=block)
    try:
        return store.finalize_resumable_upload(key, display_name="signal.wav", relative_path="signal.wav",
                                              content_type="audio/wav", expected_size=size + 44)
    finally:
        store.discard_resumable_upload(key)


def run(size, source_root, receiving_root):
    start = time.monotonic()
    digest = hashlib.sha256()
    for block in _pcm(size):
        digest.update(block)
    expected = digest.hexdigest()
    sender, receiver = _GeneratedOnly(expected), _GeneratedOnly(expected)
    phrase = token_hex(32)
    with _workspace(source_root, sender, "sender") as (bench, owner):
        source = bench.create_matter("Synthetic handoff", "Check the signal.", owner)
        store = bench.source_store(source)
        original = _admit(store, size)
        assert original.digest == expected and sender.checked > 0
        bench._ensure_source_organizations(source, store)
        before = _peak()
        staged = time.monotonic()
        sealed = export_matter(bench, source.matter_id, owner, phrase, True)
        byte_count = sealed.seek(0, 2)
        assert byte_count > size
        prepared = time.monotonic()
        print(json.dumps(dict(stage="sealed", package_bytes=byte_count, rss_mib=_peak(),
                              admitted_mib=before, elapsed=round(prepared - start, 2))), flush=True)
    with sealed, _workspace(receiving_root, receiver, "recipient") as (bench, actor):
        restore_start = time.monotonic()
        new = restore_matter(bench, actor, sealed, phrase, name="Synthetic receiving copy")
        assert new.matter_id != source.matter_id and new.owner_id == actor
        store = bench.source_store(new)
        restored, = store.documents.values()
        assert restored.digest == original.digest and restored.size == size + 44
        assert restored.document_id != original.document_id and restored.version_id != original.version_id
        with store.source_path(restored.document_id, verify_digest=True).open("rb") as file:
            assert hashlib.file_digest(file, "sha256").hexdigest() == expected
        assert receiver.checked > 0
        end = time.monotonic()
    peak = _peak()
    child = round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024, 3)
    print(json.dumps(dict(stage="verified", original_bytes=size + 44, sha256=expected,
                          package_bytes=byte_count, export_s=round(prepared - staged, 2),
                          restore_s=round(end - restore_start, 2), elapsed_s=round(time.monotonic() - start, 2),
                          rss_mib=peak, largest_child_mib=child, synthetic=True), sort_keys=True), flush=True)
    if max(peak, child) >= 128:
        raise RuntimeError("Streaming memory target missed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mib", type=int, default=2048)
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--receiving-root", type=Path)
    options = parser.parse_args()
    if not 1 <= options.mib <= 4095:
        parser.error("The synthetic PCM payload must fit a single RIFF file.")
    run(options.mib * _MIB, options.source_root, options.receiving_root)
