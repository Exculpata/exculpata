"""Authenticated, versioned transport for verified local preservation snapshots."""
from __future__ import annotations

from hashlib import scrypt
from secrets import token_bytes
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_MAGIC = b'EXCULPATA-MATTER\x00\x01'
_HEADER = len(_MAGIC) + 16 + 12
MAX_PACKAGE_BYTES = 256 * 1024**2


def snapshot_size(package_size: int) -> int:
    if not _HEADER + 16 < package_size <= MAX_PACKAGE_BYTES:
        raise ValueError("Invalid matter package length.")
    return package_size - _HEADER - 16


def _key(passphrase, salt):
    if type(passphrase) is not str or not 12 <= len(passphrase.strip()) <= 1024:
        raise ValueError("Use a passphrase of 12 to 1,024 characters.")
    return scrypt(passphrase.encode("utf-8"), salt=salt, n=2**17, r=8, p=1,
                  maxmem=192 * 1024**2, dklen=32)


def seal_matter(archive: bytes, passphrase: str) -> bytes:
    if not archive or len(archive) > MAX_PACKAGE_BYTES - _HEADER - 16:
        raise ValueError("The snapshot exceeds the portable package budget or is empty.")
    salt, nonce = token_bytes(16), token_bytes(12)
    header = _MAGIC + salt + nonce
    return header + AESGCM(_key(passphrase, salt)).encrypt(nonce, archive, header)


def open_matter(package: bytes, passphrase: str) -> bytes:
    if not _HEADER + 16 < len(package) <= MAX_PACKAGE_BYTES or not package.startswith(_MAGIC):
        raise ValueError("Invalid or unsupported matter package.")
    header = package[:_HEADER]
    cipher = AESGCM(_key(passphrase, header[len(_MAGIC):-12]))
    try:
        return cipher.decrypt(header[-12:], memoryview(package)[_HEADER:], header)
    except InvalidTag:
        raise ValueError("Passphrase or package authentication failed.") from None


def open_matter_into(package: BinaryIO, passphrase: str, output: BinaryIO) -> None:
    """Authenticate the entire seekable upload before staging any plaintext.

    The first pass discards each decrypted chunk. The second rechecks the tag
    before the caller may open the private staging file for archive inspection.
    """
    size = package.seek(0, 2)
    length = snapshot_size(size)
    package.seek(0)
    header = package.read(_HEADER)
    if len(header) != _HEADER or not header.startswith(_MAGIC):
        raise ValueError("Invalid or unsupported matter package.")
    package.seek(size - 16)
    tag = package.read(16)
    key = _key(passphrase, header[len(_MAGIC):-12])
    cipher = Cipher(algorithms.AES256(key), modes.GCM(header[-12:], tag))
    try:
        for destination in (None, output):
            package.seek(0)
            if package.read(_HEADER) != header:
                raise ValueError("Matter package changed during authentication.")
            decryptor = cipher.decryptor()
            decryptor.authenticate_additional_data(header)
            remaining = length
            while remaining:
                chunk = package.read(min(remaining, 1024**2))
                if not chunk or len(chunk) > remaining:
                    raise ValueError("Incomplete matter package.")
                remaining -= len(chunk)
                plaintext = decryptor.update(chunk)
                if destination is not None and destination.write(plaintext) != len(plaintext):
                    raise OSError("Incomplete snapshot staging.")
            if package.read(17) != tag:
                raise ValueError("Matter package changed during authentication.")
            decryptor.finalize()
    except InvalidTag:
        raise ValueError("Passphrase or package authentication failed.") from None
