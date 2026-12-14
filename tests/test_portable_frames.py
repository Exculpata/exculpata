"""Streaming transport contracts, including a genuine pre-upgrade package."""
from __future__ import annotations

import hashlib
from io import BytesIO
import struct
from zipfile import ZipFile

import pytest

from case_intelligence import portable_matter as transport
from case_intelligence.portable_restore import export_matter, restore_matter
from tests.test_portable_restore import packet as packet

PASSPHRASE = "sycamore lake synthetic handoff"
LEGACY = bytes.fromhex(
    "455843554c504154412d4d415454455200017aa0e79bf411b3cef35aaaf4961e2e652440a1a54175ca3167ab1ba330"
    "382280cb4d26d37de90e5fce434af55a5f5415a012a680029c7a0b6a299610e393cd925cfc567f0cb252853e4e")
CHUNK = 65536


class Fragmented:
    """Forward-only file with legal short reads, even across header fields."""

    def __init__(self, body):
        self.file = BytesIO(body)

    def read(self, length):
        assert 0 < length <= 2**20
        return self.file.read(min(1379, length))


class ShortWrite:
    def write(self, data):
        return len(data) - 1


def test_legacy_cipher_and_anti_downgrade():
    assert transport.open_matter(LEGACY, PASSPHRASE) == b"pre-upgrade synthetic original"
    assert transport.snapshot_size(BytesIO(LEGACY)) == len(b"pre-upgrade synthetic original")
    for position in (17, -1):
        damaged = bytearray(LEGACY)
        damaged[position] ^= 1
        output = BytesIO()
        with pytest.raises(ValueError):
            transport.open_matter_into(BytesIO(damaged), PASSPHRASE, output)
        assert not output.getvalue()


def _merkle(chunks, ordinal=0):
    if len(chunks) == 1:
        return hashlib.sha256(b"\x00" + struct.pack(">II", ordinal, len(chunks[0])) + chunks[0]).digest()
    split = 1 << ((len(chunks) - 1).bit_length() - 1)
    return hashlib.sha256(b"\x01" + _merkle(chunks[:split], ordinal)
                          + _merkle(chunks[split:], ordinal + split)).digest()


@pytest.mark.parametrize("count", [1, 3, 7, 8, 11])
def test_fragmented_pipes_and_independent_merkle_root(count):
    raw = b"".join(bytes([n]) * CHUNK for n in range(count))[:-1]
    encrypted, result = BytesIO(), BytesIO()
    sent = transport.seal_matter_into(Fragmented(raw), PASSPHRASE, encrypted, chunk_size=CHUNK)
    chunks = [raw[n:n + CHUNK] for n in range(0, len(raw), CHUNK)]
    assert sent["merkle_root"] == _merkle(chunks).hex()
    assert transport.snapshot_size(encrypted) == len(raw)
    received = transport.open_matter_into(Fragmented(encrypted.getvalue()), PASSPHRASE, result)
    assert received == sent and result.getvalue() == raw


@pytest.mark.parametrize("length", [0, 4096, 65537, 2**21, True, -1, 2**60])
def test_adversarial_chunk_lengths_rejected_before_output(length):
    sink = BytesIO()
    with pytest.raises(ValueError):
        transport.seal_matter_into(BytesIO(b"item"), PASSPHRASE, sink, chunk_size=length)
    assert not sink.getvalue()


def test_short_sink_is_never_treated_as_complete():
    with pytest.raises(OSError):
        transport.seal_matter_into(BytesIO(b"record"), PASSPHRASE, ShortWrite())
    sealed = transport.seal_matter(b"record", PASSPHRASE)
    with pytest.raises(OSError):
        transport.open_matter_into(BytesIO(sealed), PASSPHRASE, ShortWrite())


def test_no_chunk_can_move_between_two_packages_with_a_shared_phrase():
    raw = b"A" * CHUNK + b"B" * CHUNK
    a, b = BytesIO(), BytesIO()
    row = transport.seal_matter_into(BytesIO(raw), PASSPHRASE, a, chunk_size=CHUNK)
    transport.seal_matter_into(BytesIO(raw), PASSPHRASE, b, chunk_size=CHUNK)
    offset = row["header_bytes"] + row["frame_bytes"]
    mixed = a.getvalue()[:offset] + b.getvalue()[offset:]
    sink = BytesIO()
    with pytest.raises(ValueError):
        transport.open_matter_into(Fragmented(mixed), PASSPHRASE, sink)
    assert not sink.getvalue()


def test_package_reads_originals_as_streams_and_rechecks_them_on_restore(packet, monkeypatch):
    bench, source, actor, _, phrase, doc = packet
    read = ZipFile.read

    def bounded(archive, member, *args, **kwargs):
        assert not str(getattr(member, "filename", member)).startswith("originals/")
        return read(archive, member, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "read", bounded)
    with export_matter(bench, source.matter_id, actor, phrase, True) as stream:
        assert stream.read(18) == b"EXCULPATA-MATTER\x00\x02"
        copy = restore_matter(bench, actor, stream, phrase)
    assert copy.matter_id != source.matter_id
    assert doc.digest in {item.digest for item in bench.source_store(copy).documents.values()}
    assert not bench._preservation_reservations


@pytest.mark.parametrize("interrupt", ["revoke", "disconnect"])
def test_response_rechecks_every_chunk_and_releases_the_staging_file(interrupt):
    import asyncio
    from contextlib import ExitStack
    from case_intelligence.dossier_routes import HandoffResponse

    stream = BytesIO(b"A" * (2 * 1024**2 + 1))
    sent = []
    closed = []

    def check():
        if sent and interrupt == "revoke":
            raise PermissionError("Synthetic revoked recipient")

    async def receive():
        pytest.fail("Unexpected request read")

    async def send(message):
        if message["type"] == "http.response.body":
            assert not stream.closed and not closed
            sent.append(len(message["body"]))
            if interrupt == "disconnect":
                raise OSError("Synthetic disconnect")

    with ExitStack() as guard:
        guard.enter_context(stream)
        guard.callback(closed.append, True)
        response = HandoffResponse(stream, check)
        response.resources = guard.pop_all()
    from starlette.requests import ClientDisconnect

    # Starlette wraps OSError, including PermissionError, at the ASGI send boundary.
    with pytest.raises(ClientDisconnect) as stopped:
        asyncio.run(response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send))
    assert type(stopped.value.__context__) is (PermissionError if interrupt == "revoke" else OSError)
    assert 0 < sent[0] <= 1024**2 and len(sent) == 1
    assert stream.closed and closed == [True]


def test_response_releases_slot_before_final_body_frame_completes():
    import asyncio
    from contextlib import ExitStack
    from case_intelligence.dossier_routes import HandoffResponse

    stream = BytesIO(b"synthetic handoff payload")
    states = []
    released = []

    async def receive():
        await asyncio.sleep(60)
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body":
            states.append((bool(message["body"]), bool(message.get("more_body", False)), bool(released)))

    with ExitStack() as guard:
        guard.enter_context(stream)
        guard.callback(released.append, True)
        response = HandoffResponse(stream, lambda: None)
        response.resources = guard.pop_all()

    asyncio.run(response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send))
    assert states[0] == (True, True, False)
    assert states[-1] == (False, False, True)
    assert stream.closed and released == [True]


@pytest.mark.parametrize("where", ["export", "restore"])
def test_same_size_snapshot_change_after_inspection_is_never_delivered_or_admitted(packet, monkeypatch, where):
    from case_intelligence import portable_restore

    bench, matter, actor, _, phrase, _ = packet
    package = export_matter(bench, matter.matter_id, actor, phrase) if where == "restore" else None
    verify = portable_restore._verify

    def crossed_check(path, limit):
        value = verify(path, limit)
        # Change a local file header without changing file size or the central directory.
        with path.open("r+b") as original:
            original.seek(10)
            value_at = original.read(1)
            original.seek(10)
            original.write(bytes([value_at[0] ^ 1]))
        return value

    monkeypatch.setattr(portable_restore, "_verify", crossed_check)
    count = bench.workspace.connection.execute("SELECT COUNT(*) FROM workbench_matter").fetchone()[0]
    with pytest.raises((ValueError, OSError), match="changed"):
        if where == "export":
            export_matter(bench, matter.matter_id, actor, phrase)
        else:
            restore_matter(bench, actor, package, phrase)
    assert bench.workspace.connection.execute("SELECT COUNT(*) FROM workbench_matter").fetchone()[0] == count
    assert not bench._preservation_reservations
