"""Synthetic differential regressions for Slice 6 cold search .eml and anchor optimizations."""
from __future__ import annotations

from email.message import EmailMessage
from email.header import Header
import re

import pytest

from case_intelligence.extended_extract import extract_email_attachments
from case_intelligence.matter_search_query import (
    STOP_WORDS,
    all_query_tokens,
    extract_canonical_amounts,
    extract_canonical_anchors,
    extract_canonical_dates,
    extract_canonical_ids,
    extract_canonical_times,
    iter_canonical_date_matches,
    substantive_tokens,
)

# Reference regexes matching the baseline implementation prior to Slice 6.
_REF_MONEY_RE = re.compile(
    r"(?:\$\s*|\bUSD\s*)(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?\b"
    r"|\b(\d{1,3}(?:,\d{3})+)(?:\.(\d{1,2}))?\b"
    r"|\b(\d{4,})\.(\d{2})\b",
    re.IGNORECASE,
)
_REF_ID_RE = re.compile(
    r"\b(?=[A-Za-z0-9-]{4,}\b)(?=[A-Za-z0-9-]*[A-Za-z])(?=[A-Za-z0-9-]*\d)[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+\b"
    r"|\b(?=[A-Z0-9]{5,}\b)(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*\d)[A-Z0-9]+\b"
    r"|\b[A-Z]{1,3}-\d{2,}\b"
)
_REF_TOKEN_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)


def _ref_amounts(text: str) -> frozenset[str]:
    found = set()
    for match in _REF_MONEY_RE.finditer(text):
        g1 = match.group(1)
        if g1 is not None:
            whole, frac = g1, match.group(2)
        else:
            g3 = match.group(3)
            if g3 is not None:
                whole, frac = g3, match.group(4)
            else:
                whole, frac = match.group(5), match.group(6)
        if not whole:
            continue
        whole_int = int(whole.replace(",", ""))
        if whole_int >= 1 or g1 is not None:
            cents = (int(frac) * 10 if len(frac) == 1 else int(frac)) if frac else 0
            found.add(f"{whole_int}.{cents:02d}")
    return frozenset(found)


def _ref_ids_on_masked(text: str) -> frozenset[str]:
    return frozenset(m.group(0).casefold() for m in _REF_ID_RE.finditer(text))


def test_anchor_extractors_match_reference_on_edge_cases():
    samples = [
        "",
        "Plain prose with no numbers or punctuation at all",
        "Memorandum 1: Reviewed Harborline Advisory transfer of $185,000.50 and USD 4500.5 at 09:45 AM.",
        "Edge amounts: $0 $0.00 $0.50 USD 0.25 0,000.00 1,234 1,234.5 1,234.56 12345.67 999.99 foo$250",
        "Edge IDs: A-12 a-12 AB-123 ACCT-010-0045 self-signed 123-456 12345 ABCDE AB12C ab12c FOO-BAR1- X1-2",
        "Dates: 2035-04-12 04-12-2035 14-03-2035 2035/04/12 04/12/35 14/03/2035 March 5th, 2035 12 Jan 2035 12-Jan-35",
        "ISO timestamp: 2035-04-12T14:30:00Z and 04-12-2035T14:30 should not match US-dash before T",
        "Times: 09:05 a.m. 12:00 am 12:30 PM 23:59:10 1:05pm From: sender@example.test Page 1: 99:99",
        "Non-ASCII: İstanbul March 14, 2035 transferred $1,500.00 ref B-9012 at 08:15 AM",
    ]
    for sample in samples:
        assert extract_canonical_amounts(sample) == _ref_amounts(sample), sample
        amounts, ids, dates, times = extract_canonical_anchors(sample)
        assert amounts == extract_canonical_amounts(sample)
        assert ids == extract_canonical_ids(sample)
        assert dates == extract_canonical_dates(sample)
        assert times == extract_canonical_times(sample)
        # Verify tokenization matches reference exactly.
        ref_all = tuple(
            tok for tok in _REF_TOKEN_RE.findall(sample.casefold()) if len(tok) > 1 and tok not in STOP_WORDS
        )
        ref_sub = tuple(tok for tok in ref_all if not tok.isdigit())
        assert all_query_tokens(sample) == ref_all
        assert substantive_tokens(sample) == ref_sub

    # Direct ID parity on date-free string containing tricky hyphen/case combinations.
    id_probe = "A-12 a-12 AB-123 ACCT-010-0045 self-signed 123-456 12345 ABCDE AB12C ab12c X-1 X-12 FOO-BAR1"
    assert extract_canonical_ids(id_probe) == _ref_ids_on_masked(id_probe)

    # Non-ASCII expanding lowercase char must preserve exact span offsets.
    turkish = "İstanbul March 14, 2035 memo"
    matches = iter_canonical_date_matches(turkish)
    assert len(matches) == 1
    start, end, iso = matches[0]
    assert iso == "2035-03-14"
    assert turkish[start:end] == "March 14, 2035"


def test_extract_email_attachments_compat32_fast_path_and_fallbacks(tmp_path):
    # 1. Pure ASCII email -> compat32 fast path
    ascii_msg = EmailMessage()
    ascii_msg["From"] = "sender@example.test"
    ascii_msg["To"] = "counsel@example.test"
    ascii_msg["Subject"] = "ASCII attachment test"
    ascii_msg.set_content("Body text")
    ascii_msg.add_attachment(
        b"Harborline invoice INV-00123 for $12,500.00.\n",
        maintype="text",
        subtype="plain",
        filename="invoice.txt",
    )
    ascii_path = tmp_path / "ascii.eml"
    ascii_path.write_bytes(ascii_msg.as_bytes())
    res_ascii = extract_email_attachments(ascii_path)
    assert len(res_ascii.attachments) == 1
    assert res_ascii.attachments[0].filename == "invoice.txt"
    assert "INV-00123" in res_ascii.attachments[0].sections[0].text
    assert not res_ascii.unsearched

    # 2. RFC-2047 encoded filename -> policy.default fallback
    encoded_name = Header("résumé_2035.txt", "utf-8").encode()
    rfc2047_raw = (
        b"From: sender@example.test\r\n"
        b"To: counsel@example.test\r\n"
        b"Subject: Encoded filename\r\n"
        b"MIME-Version: 1.0\r\n"
        b'Content-Type: multipart/mixed; boundary="BOUND"\r\n\r\n'
        b"--BOUND\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"See attached.\r\n"
        b"--BOUND\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n"
        + f'Content-Disposition: attachment; filename="{encoded_name}"\r\n\r\n'.encode("ascii")
        + b"Attached content REF-9988.\r\n"
        b"--BOUND--\r\n"
    )
    rfc2047_path = tmp_path / "rfc2047.eml"
    rfc2047_path.write_bytes(rfc2047_raw)
    res_2047 = extract_email_attachments(rfc2047_path)
    assert len(res_2047.attachments) == 1
    assert res_2047.attachments[0].filename == "résumé_2035.txt"
    assert "REF-9988" in res_2047.attachments[0].sections[0].text

    # 3. Malformed MIME multipart missing close boundary still raises ValueError under compat32
    bad_path = tmp_path / "malformed.eml"
    bad_path.write_bytes(
        b"From: sender@example.test\r\n"
        b"MIME-Version: 1.0\r\n"
        b'Content-Type: multipart/mixed; boundary="UNCLOSED"\r\n\r\n'
        b"--UNCLOSED\r\n"
        b"Content-Type: text/plain\r\n\r\n"
        b"Truncated part without closing boundary"
    )
    with pytest.raises(ValueError, match="damaged or malformed"):
        extract_email_attachments(bad_path)


def test_money_extractor_no_phantom_csv_amounts():
    csv_samples = [
        ("2035-03-14,$12.50,250,widget", frozenset({"12.50"})),
        ("2035-03-15,1250.00,100,bolt", frozenset({"1250.00"})),
        ("USD 45.25,100,extra", frozenset({"45.25"})),
        ("$12.50,000,ledger", frozenset({"12.50"})),
        ("Row 1: $12.50,250 and $1,200.00,300", frozenset({"12.50", "1200.00"})),
    ]
    for sample, expected in csv_samples:
        assert _ref_amounts(sample) == expected
        assert extract_canonical_amounts(sample) == expected
        amounts, _, _, _ = extract_canonical_anchors(sample)
        assert amounts == expected


def test_extract_email_attachments_matches_policy_default_on_tricky_mime(tmp_path):
    from email import policy as email_policy
    from email.parser import BytesParser
    from unittest import mock

    cases: list[tuple[str, bytes]] = [
        (
            "multipart_related.eml",
            b"From: sender@example.test\r\n"
            b"MIME-Version: 1.0\r\n"
            b'Content-Type: multipart/related; boundary="REL"; start="<root@example.test>"\r\n\r\n'
            b"--REL\r\n"
            b"Content-Type: text/html; charset=utf-8\r\n"
            b"Content-ID: <root@example.test>\r\n\r\n"
            b"<p>Root body</p>\r\n"
            b"--REL\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n"
            b"Content-Disposition: attachment; filename=notes.txt\r\n\r\n"
            b"Related note REF-4401.\r\n"
            b"--REL--\r\n",
        ),
        (
            "unquoted_spaces_and_parens.eml",
            b"From: sender@example.test\r\n"
            b"MIME-Version: 1.0\r\n"
            b'Content-Type: multipart/mixed; boundary="SP"\r\n\r\n'
            b"--SP\r\n"
            b"Content-Type: text/plain\r\n\r\n"
            b"Body\r\n"
            b"--SP\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n"
            b"Content-Disposition: attachment; filename=quarterly report.txt\r\n\r\n"
            b"Report A REF-4402.\r\n"
            b"--SP\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n"
            b"Content-Disposition: attachment; filename=report(1).txt\r\n\r\n"
            b"Report B REF-4403.\r\n"
            b"--SP--\r\n",
        ),
        (
            "rfc2231_spaced_star.eml",
            b"From: sender@example.test\r\n"
            b"MIME-Version: 1.0\r\n"
            b'Content-Type: multipart/mixed; boundary="R2231"\r\n\r\n'
            b"--R2231\r\n"
            b"Content-Type: text/plain\r\n\r\n"
            b"Body\r\n"
            b"--R2231\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n"
            b"Content-Disposition: attachment; filename* = utf-8''r%C3%A9sum%C3%A9.txt\r\n\r\n"
            b"Resume text REF-4404.\r\n"
            b"--R2231--\r\n",
        ),
        (
            "malformed_quotes.eml",
            b"From: sender@example.test\r\n"
            b"MIME-Version: 1.0\r\n"
            b'Content-Type: multipart/mixed; boundary="MQ"\r\n\r\n'
            b"--MQ\r\n"
            b"Content-Type: text/plain\r\n\r\n"
            b"Body\r\n"
            b"--MQ\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n"
            b'Content-Disposition: attachment; filename="unterminated.txt\r\n\r\n'
            b"Malformed quote A REF-4405.\r\n"
            b"--MQ\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n"
            b'Content-Disposition: attachment; filename="foo\\"\r\n\r\n'
            b"Malformed quote B REF-4406.\r\n"
            b"--MQ--\r\n",
        ),
        (
            "duplicate_headers.eml",
            b"From: sender@example.test\r\n"
            b"MIME-Version: 1.0\r\n"
            b'Content-Type: multipart/mixed; boundary="DH"\r\n\r\n'
            b"--DH\r\n"
            b"Content-Type: text/plain\r\n\r\n"
            b"Body\r\n"
            b"--DH\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n"
            b'Content-Disposition: attachment; filename="first.txt"\r\n'
            b'Content-Disposition: attachment; filename="second.txt"\r\n\r\n'
            b"Duplicate header content REF-4407.\r\n"
            b"--DH--\r\n",
        ),
    ]

    for name, raw in cases:
        eml_path = tmp_path / name
        eml_path.write_bytes(raw)
        actual = extract_email_attachments(eml_path)
        with mock.patch(
            "case_intelligence.extended_extract._parse_email_bytes",
            side_effect=lambda data: BytesParser(policy=email_policy.default).parsebytes(data),
        ):
            baseline = extract_email_attachments(eml_path)
        assert [(a.part_index, a.filename, a.media_type, [s.text for s in a.sections]) for a in actual.attachments] == [
            (a.part_index, a.filename, a.media_type, [s.text for s in a.sections]) for a in baseline.attachments
        ], name
        assert actual.unsearched == baseline.unsearched, name

