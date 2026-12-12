"""Authenticated, versioned transport for verified local preservation snapshots."""
from __future__ import annotations

from hashlib import scrypt
from secrets import token_bytes

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_MAGIC = b'EXCULPATA-MATTER\x00\x01'
_HEADER = len(_MAGIC) + 16 + 12
MAX_PACKAGE_BYTES = 256 * 1024**2


def _cipher(passphrase, salt):
    if type(passphrase) is not str or not 12 <= len(passphrase.strip()) <= 1024:
        raise ValueError("Use a passphrase of 12 to 1,024 characters.")
    key = scrypt(passphrase.encode("utf-8"), salt=salt, n=2**17, r=8, p=1,
                 maxmem=192 * 1024**2, dklen=32)
    return AESGCM(key)


def seal_matter(archive: bytes, passphrase: str) -> bytes:
    if not archive or len(archive) > MAX_PACKAGE_BYTES - _HEADER - 16:
        raise ValueError("The snapshot exceeds the portable package budget or is empty.")
    salt, nonce = token_bytes(16), token_bytes(12)
    header = _MAGIC + salt + nonce
    return header + _cipher(passphrase, salt).encrypt(nonce, archive, header)


def open_matter(package: bytes, passphrase: str) -> bytes:
    if not _HEADER + 16 < len(package) <= MAX_PACKAGE_BYTES or not package.startswith(_MAGIC):
        raise ValueError("Invalid or unsupported matter package.")
    header = package[:_HEADER]
    cipher = _cipher(passphrase, header[len(_MAGIC):-12])
    try:
        return cipher.decrypt(header[-12:], package[_HEADER:], header)
    except InvalidTag:
        raise ValueError("Passphrase or package authentication failed.") from None
