"""ZIP64 locations are bound by the same checks as classic ZIP members."""
import struct

import pytest

from case_intelligence.discovery_forensics import inspect_artifact
from tests.omega_crucible_media import zip64
from tests.test_review_tools import CleanScanner


@pytest.mark.parametrize("field", ["locator", "disk", "count", "size", "length", "extra", "volume"])
def test_zip64_conflicting_or_overwide_sizes_are_rejected(field):
    raw = bytearray(zip64("receipt.txt", b"blue gate"))
    index = raw.index(b"PK\x06\x06")
    if field == "locator":
        struct.pack_into("<Q", raw, index + 64, index - 1)
    elif field == "disk":
        struct.pack_into("<I", raw, index + 16, 2)
    elif field == "count":
        struct.pack_into("<QQ", raw, index + 24, 2**48, 2**48)
    elif field == "size":
        struct.pack_into("<Q", raw, index + 40, 2**32)
    elif field == "length":
        struct.pack_into("<Q", raw, index + 4, 0)
    elif field == "extra":
        struct.pack_into("<Q", raw, 30 + len("receipt.txt") + 4, 1)
    else:
        struct.pack_into("<I", raw, index + 72, 3)
    result = inspect_artifact("invoice.zip", bytes(raw), scanner=CleanScanner())
    assert result["gaps"]
    assert not any(member["status"] == "admitted" for member in result["children"])


def test_force_zip64_with_ordinary_directory():
    raw = zip64("receipt.txt", b"blue gate")
    index = raw.index(b"PK\x06\x06")
    length, offset = struct.unpack_from("<QQ", raw, index + 40)
    raw = raw[:index] + struct.pack("<4s4H2IH", b"PK\x05\x06", 0, 0, 1, 1, length, offset, 0)
    result = inspect_artifact("invoice.zip", raw, scanner=CleanScanner())
    member, = result["children"]
    assert member["status"] == "admitted" and not result["gaps"]
