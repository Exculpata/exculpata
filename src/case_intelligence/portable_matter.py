"""Streaming, authenticated snapshots. Never release a prefix of an unverified handoff."""
from __future__ import annotations

from hashlib import scrypt, sha256
import hmac
import io
from secrets import token_bytes
from struct import Struct
from tempfile import TemporaryFile
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

_V1 = b"EXCULPATA-MATTER\x00\x01"
_MAGIC = b"EXCULPATA-MATTER\x00\x02"
_LEGACY_HEADER = len(_V1) + 16 + 12
_LEGACY_LIMIT = 256 * 1024**2
_HEADER = Struct(">18s16s8sI")
_FRAME = Struct(">II")
_MANIFEST = Struct(">QQ32s32s")
_COUNTER = Struct(">I")
_TAG = 16
_OVERHEAD = _FRAME.size + _TAG
_TRAILER = _OVERHEAD + _MANIFEST.size
_READ = 1024**2
_CHUNKS = frozenset(2**power for power in range(16, 21))
# Absolute format ceiling, in addition to destination quota and upload collection policies.
MAX_PACKAGE_BYTES = 16 * 1024**4


def _password(passphrase):
    if type(passphrase) is not str or len(passphrase) > 1024 or not 12 <= len(passphrase.strip()) <= 1024:
        raise ValueError("Use a passphrase of 12 to 1,024 characters.")
    return passphrase.encode("utf-8")


def _key(passphrase, salt):
    # Fixed suite per version. No unauthenticated cost or algorithm negotiation.
    return Argon2id(salt=salt, length=32, iterations=12, lanes=4, memory_cost=65536, ad=_MAGIC).derive(
        _password(passphrase))


def _block(stream, length):
    """Accumulate legal short reads up to one block. An empty read denotes EOF."""
    result = bytearray()
    while len(result) < length:
        size = min(_READ, length - len(result))
        piece = stream.read(size)
        if type(piece) is not bytes or len(piece) > size:
            raise ValueError("Invalid stream read.")
        if not piece:
            break
        if not result and len(piece) == length:
            return piece
        result.extend(piece)
    return bytes(result)


def _exact(stream, length):
    body = _block(stream, length)
    if len(body) != length:
        raise ValueError("Incomplete matter package.")
    return body


def _write(output, data):
    if output.write(data) != len(data):
        raise OSError("Incomplete matter package write.")


def _require(valid):
    if not valid:
        raise ValueError("Invalid or unsupported matter package.")


def _check_chunk(size):
    _require(type(size) is int and size in _CHUNKS)


def upload_limit(quota):
    """Bound multipart payloads before parsing, even for the smallest frames."""
    return min(MAX_PACKAGE_BYTES, _HEADER.size + quota + ((quota + 65535) // 65536) * _OVERHEAD + _TRAILER)


def package_size(length, chunk_size=_READ):
    _check_chunk(chunk_size)
    _require(type(length) is int and length > 0)
    frames = (length + chunk_size - 1) // chunk_size
    size = _HEADER.size + length + frames * _OVERHEAD + _TRAILER
    _require(size <= MAX_PACKAGE_BYTES)
    return size


def snapshot_size(package: BinaryIO) -> int:
    """Preflight only. The header remains untrusted until the final tag verifies."""
    total = package.seek(0, 2)
    _require(0 < total <= MAX_PACKAGE_BYTES)
    package.seek(0)
    header = _exact(package, _HEADER.size)
    magic, _, _, chunk_size = _HEADER.unpack(header)
    if magic == _V1:
        _require(_LEGACY_HEADER + _TAG < total <= _LEGACY_LIMIT)
        return total - _LEGACY_HEADER - _TAG
    _require(magic == _MAGIC)
    _check_chunk(chunk_size)
    body = total - _HEADER.size - _TRAILER
    _require(body > _OVERHEAD)
    full, tail = divmod(body, chunk_size + _OVERHEAD)
    _require(not tail or tail > _OVERHEAD)
    length = body - (full + bool(tail)) * _OVERHEAD
    _require(package_size(length, chunk_size) == total)
    return length


class _Commitment:
    """Append-only binary tree. Occupied levels represent perfect left subtrees."""

    def __init__(self, chunk_size):
        self.chunk_size = chunk_size
        self.digest = sha256()
        self.levels = {}
        self.count = self.size = 0

    def append(self, data):
        node = sha256(b"\x00" + _FRAME.pack(self.count, len(data)))
        node.update(data)
        value = node.digest()
        self.digest.update(data)
        self.count += 1
        self.size += len(data)
        level = 0
        while level in self.levels:
            value = sha256(b"\x01" + self.levels.pop(level) + value).digest()
            level += 1
        self.levels[level] = value

    def root(self):
        _require(self.count > 0)
        items = iter(self.levels[k] for k in sorted(self.levels))
        node = next(items)
        for left in items:
            node = sha256(b"\x01" + left + node).digest()
        return node

    def manifest(self):
        return _MANIFEST.pack(self.count, self.size, self.digest.digest(), self.root())

    def receipt(self):
        return dict(sha256=self.digest.hexdigest(), merkle_root=self.root().hex(), chunks=self.count,
                    bytes=self.size, header_bytes=_HEADER.size, frame_bytes=self.chunk_size + _OVERHEAD)


class _Frames:
    """At most 1 GiB under a data key. The terminal record has a separate key."""

    def __init__(self, header, key):
        _, _, self.prefix, _ = _HEADER.unpack(header)
        self.header, self.key = header, key
        self.epoch = self.cipher = None

    def parameters(self, index, size):
        epoch = b"data" + _COUNTER.pack(index // 1024) if size else b"manifest"
        if epoch != self.epoch:
            self.cipher = AESGCM(hmac.digest(self.key, _MAGIC + epoch, "sha256"))
            self.epoch = epoch
        return self.cipher, self.prefix + _COUNTER.pack(index), self.header + _FRAME.pack(index, size)

    def write(self, output, index, data, *, last=False):
        length = 0 if last else len(data)
        cipher, nonce, aad = self.parameters(index, length)
        _write(output, _FRAME.pack(index, length))
        _write(output, cipher.encrypt(nonce, data, aad))

    def read(self, source, index, size):
        _require(_FRAME.unpack(_exact(source, _FRAME.size)) == (index, size))
        cipher, nonce, aad = self.parameters(index, size)
        return cipher.decrypt(nonce, _exact(source, (size or _MANIFEST.size) + _TAG), aad)


def seal_matter_into(archive: BinaryIO, passphrase: str, output: BinaryIO, *, chunk_size=_READ) -> dict:
    """Consume a forward-only archive. Only the caller receives plaintext digests."""
    _check_chunk(chunk_size)
    _require(archive is not output)
    chunk = _block(archive, chunk_size)
    _require(chunk)
    salt = token_bytes(16)
    header = _HEADER.pack(_MAGIC, salt, token_bytes(8), chunk_size)
    frames = _Frames(header, _key(passphrase, salt))
    state = _Commitment(chunk_size)
    _write(output, header)
    while chunk:
        package_size(state.size + len(chunk), chunk_size)
        frames.write(output, state.count, chunk)
        state.append(chunk)
        chunk = _block(archive, chunk_size)
    frames.write(output, state.count, state.manifest(), last=True)
    return state.receipt()


def _replay(stream, length, frames, output):
    stream.seek(0)
    _require(_exact(stream, _HEADER.size) == frames.header)
    chunk_size = _HEADER.unpack(frames.header)[-1]
    state = _Commitment(chunk_size)
    while state.size < length:
        raw = frames.read(stream, state.count, min(chunk_size, length - state.size))
        state.append(raw)
        if output is not None:
            _write(output, raw)
    manifest = frames.read(stream, state.count, 0)
    _require(hmac.compare_digest(manifest, state.manifest()) and not _block(stream, 1))
    return state.receipt()


def _legacy(stream, length, passphrase, output):
    stream.seek(0)
    header = _exact(stream, _LEGACY_HEADER)
    stream.seek(-_TAG, 2)
    tag = _exact(stream, _TAG)
    key = scrypt(_password(passphrase), salt=header[len(_V1):-12], n=2**17, r=8, p=1,
                 maxmem=192 * 1024**2, dklen=32)
    cipher = Cipher(algorithms.AES256(key), modes.GCM(header[-12:], tag))
    for destination in (None, output):
        stream.seek(0)
        _require(_exact(stream, _LEGACY_HEADER) == header)
        decryptor = cipher.decryptor()
        decryptor.authenticate_additional_data(header)
        remaining = length
        digest = sha256()
        while remaining:
            chunk = _exact(stream, min(remaining, _READ))
            remaining -= len(chunk)
            plaintext = decryptor.update(chunk)
            digest.update(plaintext)
            if destination is not None:
                _write(destination, plaintext)
        _require(_block(stream, _TAG + 1) == tag)
        decryptor.finalize()
    return dict(bytes=length, sha256=digest.hexdigest())


def open_matter_into(package: BinaryIO, passphrase: str, output: BinaryIO, *,
                     directory=None, maximum_bytes=MAX_PACKAGE_BYTES, expected_bytes=None) -> dict:
    """Authenticate one private ciphertext snapshot, then replay that same snapshot.

    No caller-visible output or plaintext scratch file precedes complete authentication.
    The input may be fragmented or mutable. A second read of it cannot change what ships.
    """
    _require(package is not output)
    _password(passphrase)
    if getattr(package, "seekable", lambda: False)():
        package.seek(0)
    with TemporaryFile(dir=directory) as frozen:
        total = 0
        while data := _block(package, _READ):
            total += len(data)
            _require(total <= min(MAX_PACKAGE_BYTES, maximum_bytes))
            _write(frozen, data)
        length = snapshot_size(frozen)
        _require(expected_bytes is None or expected_bytes == length)
        frozen.seek(0)
        header = _exact(frozen, _HEADER.size)
        magic, salt, _, _ = _HEADER.unpack(header)
        try:
            if magic == _V1:
                return _legacy(frozen, length, passphrase, output)
            frames = _Frames(header, _key(passphrase, salt))
            _replay(frozen, length, frames, None)
            return _replay(frozen, length, frames, output)
        except InvalidTag:
            raise ValueError("Passphrase or package authentication failed.") from None


def seal_matter(archive: bytes, passphrase: str) -> bytes:
    result = io.BytesIO()
    seal_matter_into(io.BytesIO(archive), passphrase, result)
    return result.getvalue()


def open_matter(package: bytes, passphrase: str) -> bytes:
    result = io.BytesIO()
    open_matter_into(io.BytesIO(package), passphrase, result)
    return result.getvalue()
