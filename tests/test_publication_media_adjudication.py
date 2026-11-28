import hashlib
import importlib.util
from pathlib import Path
import sys

SPEC = importlib.util.spec_from_file_location("media_publication", Path(__file__).resolve().parents[1] / "scripts/publication-check.py")
SCAN = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = SCAN
SPEC.loader.exec_module(SCAN)


def inspect(data, *, name="example.mp4", digests=(), deny=(b"xyz",)):
    return SCAN._scan_content(data, name=name, location="synthetic", deny=deny,
                              reviewed_media_digests=digests)


def test_only_exact_media_bytes_receive_short_match_disposition(monkeypatch):
    monkeypatch.setattr(SCAN, "_scan_media", lambda *args, **kwargs: [])
    data = b"synthetic-compressed-xyz-marker"
    digest = hashlib.sha256(data).hexdigest()
    assert inspect(data)
    assert not inspect(data, digests=(digest,))
    assert inspect(data + b"changed", digests=(digest,))
    assert inspect(data, name="example.txt", digests=(digest,))
    assert inspect(data, deny=(b"compressed",), digests=(digest,))


def _box(kind: bytes, payload: bytes) -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


def test_short_email_collision_requires_exact_reviewed_digest(monkeypatch):
    monkeypatch.setattr(SCAN, "_scan_media", lambda *args, **kwargs: [])
    short = b"\x00" + b"a" + b"@" + b"b.co" + b"\xff"
    longer = b"\x00" + b"someone" + b"@" + b"public.test" + b"\xff"
    media = _box(b"ftyp", b"isom") + _box(b"moov", b"clean") + _box(b"mdat", short)
    digest = hashlib.sha256(media).hexdigest()
    email = SCAN.Finding("synthetic", "non-example-email-address")
    assert email in inspect(media)
    assert email not in inspect(media, digests=(digest,))
    assert email in inspect(media + b"\x01", digests=(digest,))
    assert email in inspect(media, name="notes.txt", digests=(digest,))
    sample = _box(b"ftyp", b"isom") + _box(b"mdat", longer)
    assert email in inspect(sample, digests=(hashlib.sha256(sample).hexdigest(),))


def test_historical_launch_dispositions_are_preserved():
    # These original blobs remain in published history, even after compression.
    assert set(SCAN.REVIEWED_MEDIA_DIGESTS) == {
        "764e069b47c7fb122f7907376868e79498594710745247f0e46416e9f59bd7ca",
        "b82dceab0752282f7442eba2c8630f7f01e4bcd0ec46948c091aba4f8098a62d",
    }


def test_compressed_launch_videos_need_no_disposition():
    root = Path(__file__).resolve().parents[1]
    expected = {
        "16x9": "96649404d4e396ed5281237f4a739c59c34500c897597377e6ba843a3fb1b1f8",
        "9x16": "e5d8ef83157756883bd92784d7afa5f44c2a6fd7585eec08a871363f788f4efc",
    }
    for cut, digest in expected.items():
        rel = f"site/assets/exculpata-launch-{cut}.mp4"
        data = (root / rel).read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest
        assert 0 < len(data) < 10_000_000
        assert digest not in SCAN.REVIEWED_MEDIA_DIGESTS
        # Inspect real metadata and raw bytes, with no allowlisted digest.
        assert not inspect(data, name=rel, deny=())


def test_decoded_metadata_and_other_secret_checks_still_block(monkeypatch):
    def metadata(data, *, name, location, deny):
        return SCAN._scan_bytes(b"xyz", location=location, deny=deny)
    monkeypatch.setattr(SCAN, "_scan_media", metadata)
    data = b"synthetic-compressed-xyz-marker"
    assert inspect(data, digests=(hashlib.sha256(data).hexdigest(),))
    monkeypatch.setattr(SCAN, "_scan_media", lambda *args, **kwargs: [])
    data += b" -----BEGIN " + b"PRIVATE KEY-----"
    assert inspect(data, digests=(hashlib.sha256(data).hexdigest(),))


def _synthetic_gif_with_compressed_email(*, comment: bytes | None = None, trailing: bytes = b"") -> bytes:
    """Build a Pillow-valid GIF89a whose 8-bit LZW stream embeds an email-shaped 6-byte run."""
    gct = bytes(index % 256 for index in range(128 * 3))
    # LZW min_code_size=7: 0x80=CLEAR, literal ASCII bytes (97,64,98,46,99,100), 0x81=EOI.
    lzw = bytes([0x80, 97, 64, 98, 46, 99, 100, 0x81])
    blocks = bytearray()
    blocks += b"GIF89a"
    blocks += (6).to_bytes(2, "little") + (1).to_bytes(2, "little")
    blocks += bytes([0x80 | 0x06, 0x00, 0x00])
    blocks += gct
    if comment is not None:
        blocks += b"\x21\xfe" + bytes([len(comment)]) + comment + b"\x00"
    blocks += b"\x2c" + (0).to_bytes(2, "little") + (0).to_bytes(2, "little")
    blocks += (6).to_bytes(2, "little") + (1).to_bytes(2, "little") + b"\x00"
    blocks += bytes([7, len(lzw)]) + lzw + b"\x00"
    blocks += b"\x3b" + trailing
    return bytes(blocks)


def _synthetic_png(*, text_chunk: tuple[bytes, bytes] | None = None, compressed_chunk: tuple[bytes, bytes] | None = None) -> bytes:
    import struct
    import zlib

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\x00\x00\x00")
    out = bytearray(b"\x89PNG\r\n\x1a\n")
    out += chunk(b"IHDR", ihdr)
    if text_chunk is not None:
        key, value = text_chunk
        out += chunk(b"tEXt", key + b"\x00" + value)
    if compressed_chunk is not None:
        key, value = compressed_chunk
        out += chunk(b"zTXt", key + b"\x00\x00" + zlib.compress(value))
    out += chunk(b"IDAT", idat)
    out += chunk(b"IEND", b"")
    return bytes(out)


def test_synthetic_gif_compressed_email_passes_while_comment_metadata_still_fails(tmp_path):
    clean_gif = _synthetic_gif_with_compressed_email()
    # Raw byte scanning (pre-#301 behavior) flags the compressed email-shaped run.
    assert SCAN.Finding("synthetic.gif", "non-example-email-address") in SCAN._scan_bytes(
        clean_gif, location="synthetic.gif", deny=()
    )
    # After #301, verified binary GIF skips noisy compressed-pixel text regexes when metadata is clean.
    assert SCAN._scan_content(clean_gif, name="synthetic.gif", location="synthetic.gif", deny=()) == []

    # A GIF with an email in its comment block must still fail.
    comment_email = b"reviewer@" + b"private.invalid"
    commented_gif = _synthetic_gif_with_compressed_email(comment=comment_email)
    findings = SCAN._scan_content(commented_gif, name="commented.gif", location="commented.gif", deny=())
    assert any(item.rule == "non-example-email-address" and "#image-metadata" in item.location for item in findings)

    # Trailing bytes appended after the GIF trailer must also be scanned and rejected.
    trailing_gif = _synthetic_gif_with_compressed_email(trailing=b"reviewer@" + b"private.invalid")
    trailing_findings = SCAN._scan_content(trailing_gif, name="trailing.gif", location="trailing.gif", deny=())
    assert any(item.rule == "non-example-email-address" for item in trailing_findings)

    # Spoofed non-GIF bytes claiming .gif must fail closed.
    spoofed = b"not a real gif reviewer@" + b"private.invalid"
    spoofed_findings = SCAN._scan_content(spoofed, name="spoofed.gif", location="spoofed.gif", deny=())
    rules = {item.rule for item in spoofed_findings}
    assert {"media-inspection-failed", "non-example-email-address"} <= rules


def test_png_text_and_compressed_ztxt_metadata_are_scanned():
    clean = _synthetic_png()
    assert SCAN._scan_content(clean, name="clean.png", location="clean.png", deny=()) == []

    with_text = _synthetic_png(text_chunk=(b"Author", b"reviewer@" + b"private.invalid"))
    text_findings = SCAN._scan_content(with_text, name="text.png", location="text.png", deny=())
    assert any(item.rule == "non-example-email-address" for item in text_findings)

    with_ztxt = _synthetic_png(compressed_chunk=(b"Comment", b"reviewer@" + b"private.invalid"))
    ztxt_findings = SCAN._scan_content(with_ztxt, name="ztxt.png", location="ztxt.png", deny=())
    assert any(item.rule == "non-example-email-address" for item in ztxt_findings)


def test_reviewed_media_allowlist_validates_schema_and_expiry(tmp_path):
    from datetime import date
    import json
    import pytest

    digest = hashlib.sha256(b"synthetic-reviewed-media").hexdigest()
    allowlist = tmp_path / "allowlist.json"
    # fixture-write: synthetic allowlist JSON in temporary test directory.
    allowlist.write_text(json.dumps({
        "schema_version": 1,
        "entries": [{
            "sha256": digest,
            "reason": "Synthetic reviewed media blob",
            "approver": "maintainer-handle",
            "expires_on": "2099-01-01",
        }],
    }), encoding="utf-8")
    assert SCAN.load_media_allowlist(allowlist, today=date(2026, 11, 28)) == (digest,)

    # Expired entry must fail closed.
    with pytest.raises(RuntimeError, match="expired"):
        SCAN.load_media_allowlist(allowlist, today=date(2099, 1, 2))

    # Missing required field must fail closed.
    # fixture-write: synthetic invalid allowlist JSON in temporary test directory.
    allowlist.write_text(json.dumps({
        "schema_version": 1,
        "entries": [{"sha256": digest, "reason": "Missing approver", "expires_on": "2099-01-01"}],
    }), encoding="utf-8")
    with pytest.raises(RuntimeError, match="allowlist"):
        SCAN.load_media_allowlist(allowlist, today=date(2026, 11, 28))

    # Symlink allowlist must fail closed.
    link = tmp_path / "link.json"
    link.symlink_to(allowlist)
    with pytest.raises(RuntimeError, match="unsafe"):
        SCAN.load_media_allowlist(link, today=date(2026, 11, 28))


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    import struct
    import zlib

    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
    )


def test_malformed_image_framing_cannot_bypass_raw_scan_without_exiftool(monkeypatch):
    import struct

    monkeypatch.setattr(SCAN.shutil, "which", lambda _: None)
    secret = b"reviewer@" + b"private.invalid"

    # 1. PNG signature + IDAT (missing IHDR, non-zlib payload) + IEND must fail closed.
    no_ihdr_png = b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IDAT", secret) + _png_chunk(b"IEND", b"")
    rules = {item.rule for item in SCAN._scan_content(no_ihdr_png, name="fake.png", location="fake.png", deny=())}
    assert {"media-inspection-failed", "non-example-email-address"} <= rules

    # 2. PNG with valid IHDR but raw text stuffed into IDAT must also fail closed.
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    bad_idat_png = b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", secret) + _png_chunk(b"IEND", b"")
    rules2 = {item.rule for item in SCAN._scan_content(bad_idat_png, name="bad.png", location="bad.png", deny=())}
    assert {"media-inspection-failed", "non-example-email-address"} <= rules2

    # 3. GIF with raw text inside a fake 0x2C image block (not valid LZW) must fail closed.
    bad_gif = (
        b"GIF89a"
        + (2).to_bytes(2, "little") + (2).to_bytes(2, "little")
        + b"\x00\x00\x00"
        + b"\x2c" + (0).to_bytes(2, "little") * 2 + (2).to_bytes(2, "little") * 2 + b"\x00"
        + bytes([7, len(secret)]) + secret + b"\x00"
        + b"\x3b"
    )
    gif_rules = {item.rule for item in SCAN._scan_content(bad_gif, name="fake.gif", location="fake.gif", deny=())}
    assert {"media-inspection-failed", "non-example-email-address"} <= gif_rules

    # 4. JPEG missing SOF marker must fail closed.
    bad_jpg = b"\xff\xd8\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00" + secret + b"\xff\xd9"
    jpg_rules = {item.rule for item in SCAN._scan_content(bad_jpg, name="fake.jpg", location="fake.jpg", deny=())}
    assert {"media-inspection-failed", "non-example-email-address"} <= jpg_rules

    # 5. WebP with raw text inside a fake VP8 chunk (missing VP8 keyframe header) must fail closed.
    vp8_chunk = b"VP8 " + struct.pack("<I", len(secret)) + secret + (b"\x00" if len(secret) & 1 else b"")
    bad_webp = b"RIFF" + struct.pack("<I", 4 + len(vp8_chunk)) + b"WEBP" + vp8_chunk
    webp_rules = {item.rule for item in SCAN._scan_content(bad_webp, name="fake.webp", location="fake.webp", deny=())}
    assert {"media-inspection-failed", "non-example-email-address"} <= webp_rules


def test_png_splt_palette_name_is_scanned_without_exiftool(monkeypatch):
    import struct
    import zlib

    monkeypatch.setattr(SCAN.shutil, "which", lambda _: None)
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\x00\x00\x00")
    splt_payload = b"reviewer@" + b"private.invalid" + b"\x00\x08" + b"\x10\x20\x30\xff\x00\x01"
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"sPLT", splt_payload)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )
    findings = SCAN._scan_content(png, name="palette.png", location="palette.png", deny=())
    assert any(item.rule == "non-example-email-address" and "#image-metadata" in item.location for item in findings)


def test_image_named_zip_polyglot_still_runs_archive_inspection_without_exiftool(monkeypatch):
    import io
    import zipfile

    monkeypatch.setattr(SCAN.shutil, "which", lambda _: None)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("notes.txt", "contact reviewer@" + "private.invalid")
        zf.writestr(".env", "SECRET=1")
    polyglot = _synthetic_png() + archive.getvalue()
    findings = SCAN._scan_content(polyglot, name="polyglot.png", location="polyglot.png", deny=())
    rules = {item.rule for item in findings}
    assert "non-example-email-address" in rules
    assert "runtime-or-credential-file" in rules
    assert any("polyglot.png!" in item.location for item in findings)


def test_all_repository_images_validate_cleanly_without_exiftool(monkeypatch):
    monkeypatch.setattr(SCAN.shutil, "which", lambda _: None)
    root = Path(__file__).resolve().parents[1]
    checked = 0
    for pattern in ("docs/assets/brand/*.png", "site/assets/*.jpg", "src/case_intelligence/static/*.png"):
        for path in sorted(root.glob(pattern)):
            rel = path.relative_to(root).as_posix()
            assert SCAN._scan_content(path.read_bytes(), name=rel, location=rel, deny=()) == [], rel
            checked += 1
    assert checked >= 10


