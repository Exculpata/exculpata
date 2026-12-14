"""LF1b acceptance items 17 to 29, including both tests named in item 27."""

import gc
import hashlib
import importlib.util
import time
import tracemalloc
from pathlib import Path

import pytest

from case_intelligence import bates_gaps
from case_intelligence.source_load_file_qc import BatesRange, QCReport, parse_plain_label, qc_volume
from case_intelligence.source_load_files import FieldProfile, parse_dat, parse_opt, propose_field_map

_spec = importlib.util.spec_from_file_location("load_file_fixtures", Path(__file__).parent / "fixtures/load_files/generate.py")
fixtures = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fixtures)

def _qc(root, fields=None):
    if fields is None:
        records = parse_dat(root / "DATA/volume.dat", findings=[])
        try:
            fields = propose_field_map(next(records).headers)
        finally:
            records.close()
    return qc_volume(root, dat_path=root / "DATA/volume.dat", opt_path=root / "DATA/volume.opt",
                     profile=FieldProfile("synthetic", fields))
def _lines(report, code, root, name="volume.dat"):
    return sorted(f.line for f in report.findings
                  if f.code == code and Path(f.file).resolve() == root / "DATA" / name)
@pytest.mark.parametrize("ambiguous,check_date", [(False, False), (False, True), (True, True)])
def test_missing_bates_mapping_is_reported(tmp_path, ambiguous, check_date):
    headers = ("Bates Begin", "Bates Begin" if ambiguous else "Bates End", "DATE")
    root = fixtures.volume(tmp_path, headers, [("A1", "A1", "Jan 5")])
    fields = {"DATE": "date"} if check_date else {}
    if ambiguous:
        fields["Bates Begin"] = "begin_bates"
    report = _qc(root, fields)
    code = "ambiguous_mapping" if ambiguous else "missing_bates_mapping"
    assert _lines(report, code, root) == [1]
    assert report.document_count == 1
    assert report.ranges == ()
    assert _lines(report, "unparseable_date", root) == ([2] if check_date else [])
def test_every_row_counted_or_cited(tmp_path):
    rows = [("A1", "A1"), ("ragged",), "\n", ("x" * (2 * 1024 * 1024), "A2"), ("A3", "A3")]
    root = fixtures.volume(tmp_path, ("BEGDOC", "ENDDOC"), rows)
    report = _qc(root)
    counted = {row.line for row in report.documents}
    cited = set(_lines(report, "field_count_mismatch", root) + _lines(report, "record_too_large", root))
    assert counted == {2, 6}
    assert cited == {3, 4, 5}
    assert report.document_count == len(counted)
    assert counted.isdisjoint(cited)
    assert report.document_count + len(cited) == len(rows)
def test_generated_volume_exact(tmp_path):
    root = fixtures.exact_volume(tmp_path)
    before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    report = _qc(root)
    assert isinstance(report, QCReport)
    assert report.document_count == len(report.documents) == 50
    assert report.page_count == len(report.pages) == 180
    assert tuple(report.documents) == tuple(parse_dat(root / "DATA/volume.dat"))
    assert tuple(report.pages) == tuple(parse_opt(root / "DATA/volume.opt"))
    expected_ranges, expected_join = [], {}
    start = 1
    for index in range(50):
        count = 4 if index < 30 else 3
        expected_ranges.append((f"SYN{start:04}", f"SYN{start + count - 1:04}", index + 2, count))
        expected_join[index + 2] = tuple(f"SYN{n:04}" for n in range(start, start + count))
        start += count
    assert all(isinstance(r, BatesRange) and Path(r.file) == root / "DATA/volume.dat" for r in report.ranges)
    assert [(r.begin, r.end, r.line, r.page_count) for r in report.ranges] == expected_ranges
    assert {line: tuple(p.values[0] for p in pages) for line, pages in report.joined_pages.items()} == expected_join
    assert tuple(p for pages in report.joined_pages.values() for p in pages) == tuple(report.pages)
    assert report.families == (("SYN0001", "SYN0005", "SYN0009"),)
    assert report.findings == ()
    assert {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
def test_range_checks(tmp_path):
    rows = [("A-7", "A-7"), ("B1", "C2"), ("D9", "D1"), ("E1", "E1"),
            ("E1", "E1"), ("A1", "A100"), ("A10", "A20"), ("A30", "A40"),
            ("F1", "F2"), ("G1", "G2"), ("H1", "H1")]
    pages = [fixtures.opt_page("F1", count=2), fixtures.opt_page("F3", first=False),
             fixtures.opt_page("G1"), fixtures.opt_page("J1"), fixtures.opt_page("J1")]
    root = fixtures.volume(tmp_path, ("BEGDOC", "ENDDOC"), rows, pages)
    report = _qc(root)
    assert [(r.begin, r.end, r.line) for r in report.ranges] == [(*row, index + 2) for index, row in enumerate(rows)]
    for code, lines in {"unparseable_label": [2], "prefix_mismatch": [3],
                        "reversed_range": [4], "duplicate_begin": [5, 6]}.items():
        assert _lines(report, code, root) == lines
    assert {8, 9} <= set(_lines(report, "overlap", root))
    assert _lines(report, "page_outside_range", root, "volume.opt") == [2]
    assert 11 in _lines(report, "page_count_mismatch", root)
    assert _lines(report, "duplicate_opt_key", root, "volume.opt") == [4, 5]
    assert 12 in _lines(report, "dat_only", root)
    assert _lines(report, "opt_only", root, "volume.opt") == [4, 5]
def _gap_volume(tmp_path):
    return fixtures.volume(tmp_path, ("BEGDOC", "ENDDOC"), [("A001", "A002"), ("A005", "A006")],
                           [fixtures.opt_page("A001", count=2), fixtures.opt_page("A002", first=False),
                            fixtures.opt_page("A005", count=2), fixtures.opt_page("A006", first=False)])
def test_no_gap_facts_in_qc(tmp_path):
    report = _qc(_gap_volume(tmp_path))
    assert report.findings == ()
    assert [(r.begin, r.end) for r in report.ranges] == [("A001", "A002"), ("A005", "A006")]
def test_ranges_feed_bates_gaps(tmp_path):
    report = _qc(_gap_volume(tmp_path))
    assert [r.page_count for r in report.ranges] == [2, 2]
    docs = [bates_gaps.BatesDocument(str(r.line), "synthetic-v1", ((r.begin, r.end),),
                                     page_count=r.page_count) for r in report.ranges]
    facts = bates_gaps.compute_bates_gaps(docs)
    missing = [f for f in facts if f.kind == "missing"]
    assert len(missing) == 1
    assert (missing[0].series, missing[0].lower, missing[0].upper) == ("A", 3, 4)
    assert missing[0].cited_ids == (("2", "synthetic-v1"), ("3", "synthetic-v1"))
    assert {f.kind for f in facts} == {"missing", "computed"}
@pytest.mark.parametrize("label,expected", [
    ("A1", ("A", 1, 1)), ("a000", ("a", 0, 3)), ("Ab001", ("Ab", 1, 3)),
    ("Z" + "9" * 18, ("Z", 999999999999999999, 18)), ("A" + "9" * 19, None),
    ("A-7", None), ("A®1", None), (" A1", None), ("A1 ", None), ("A1\n", None),
    ("A１", None), ("A١", None), ("Å1", None), ("A1a", None), ("1", None), ("", None),
])
def test_plain_label_rule_agrees_with_bates_gaps(label, expected):
    assert parse_plain_label(label) == bates_gaps._plain(label) == expected
@pytest.mark.parametrize("column", ["TEXT", "NATIVE"])
@pytest.mark.parametrize("value", [r"..\..\x", r"C:\x", r"\\synthetic\share\x", "/x",
                                   r"\x", "", ".", r"TEXT\\x", "a:b", "escape"])
def test_unsafe_dat_paths_via_qc(tmp_path, column, value):
    root = fixtures.volume(tmp_path / "volume", ("BEGDOC", column), [("A1", value)])
    outside = fixtures.write_file(tmp_path, "outside.txt", b"synthetic")
    (root / "escape").symlink_to(outside)  # fixture-write: Synthetic escape inside tmp_path.
    report = _qc(root)
    assert _lines(report, "unsafe_path", root) == [2]
    assert report.document_count == 1

def test_orphan_scan_limited_to_root(tmp_path, monkeypatch):
    root = fixtures.volume(tmp_path / "volume", ("BEGDOC", "TEXT"), [("A1", r"TEXT\001\D.txt")],
                           [fixtures.opt_page("A1")], {"TEXT/001/D.txt": b"synthetic"})
    fixtures.write_file(root, "orphan.txt", b"synthetic orphan")
    fixtures.write_file(tmp_path, "beside.txt", b"synthetic outside")
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)  # fixture-write: Synthetic root alias.
    monkeypatch.chdir(tmp_path)
    for path in (root, Path("volume"), alias):
        report = _qc(path)
        assert [(f.code, Path(f.file).resolve(), f.line) for f in report.findings] == [("orphan_file", root / "orphan.txt", 0)]
        assert [(r.begin, r.end, r.page_count) for r in report.ranges] == [("A1", "A1", 1)]

def test_dates_accepted_formats(tmp_path):
    valid = [date + suffix for date in ("2026-01-05", "20260105", "01/05/2026", "1/5/2026")
             for suffix in ("", " 03:04", " 03:04:05")]
    dates = valid + ["31/01/2026", "2026-13-01", "Jan 5"]
    root = fixtures.volume(tmp_path, ("BEGDOC", "DATE"), [(f"A{i}", d) for i, d in enumerate(dates)])
    report = _qc(root)
    assert _lines(report, "unparseable_date", root) == list(range(len(valid) + 2, len(dates) + 2))
    assert [row.values[1] for row in report.documents] == dates

@pytest.mark.parametrize("algorithm", ["md5", "sha1", "sha256"])
def test_hash_mismatch_cited(tmp_path, algorithm):
    digest = hashlib.new(algorithm, b"synthetic native").hexdigest()
    root = fixtures.volume(tmp_path, ("BEGDOC", "NATIVE", algorithm.upper()),
                           [("A1", "NATIVES/a.bin", digest), ("A2", "NATIVES/b.bin", "0" * len(digest))],
                           files={"NATIVES/a.bin": b"synthetic native", "NATIVES/b.bin": b"synthetic native"})
    assert _lines(_qc(root), "hash_mismatch", root) == [3]

def test_family_and_orphan_attachment(tmp_path):
    rows = [("A1", "A2", "A1", "A4"), ("A3", "A4", "A1", "A4"), ("B2", "B2", "B1", "B2")]
    root = fixtures.volume(tmp_path, ("BEGDOC", "ENDDOC", "BEGATTACH", "ENDATTACH"), rows)
    report = _qc(root)
    assert report.families == (("A1", "A3"),)
    assert _lines(report, "orphan_attachment", root) == [4]

def test_qc_hostile_labels_scale_linearly(tmp_path, monkeypatch):
    from case_intelligence import source_load_file_qc

    _qc(fixtures.hostile_volume(tmp_path / "warmup", 30))
    parse_label = source_load_file_qc.parse_plain_label
    parse_calls = 0

    def counted_parse_label(label):
        nonlocal parse_calls
        parse_calls += 1
        return parse_label(label)

    monkeypatch.setattr(source_load_file_qc, "parse_plain_label", counted_parse_label)
    elapsed, work = [], []
    for count in (5000, 20000):
        root = fixtures.hostile_volume(tmp_path / str(count), count)
        parse_calls = 0
        started = time.perf_counter()
        report = _qc(root)
        elapsed.append(time.perf_counter() - started)
        work.append(parse_calls)
        assert report.document_count == len(report.documents) == count
        assert len([f for f in report.findings if f.code == "unparseable_label"]) == 1000
        summaries = [f for f in report.findings if f.code == "findings_truncated" and f.truncated_code == "unparseable_label"]
        assert len(summaries) == 1
        assert summaries[0].count == (count + 1) // 3 - 1000
    assert work[0] >= 5000, work
    assert work[1] <= 4 * work[0] + 8, work
    assert max(elapsed) < 15, elapsed

def test_qc_memory_grows_linearly(tmp_path):
    roots = [fixtures.hostile_volume(tmp_path / str(count), count) for count in (5000, 20000)]
    _qc(fixtures.hostile_volume(tmp_path / "warmup", 30))
    peaks = []
    for count, root in zip((5000, 20000), roots, strict=True):
        gc.collect()
        tracemalloc.start()
        try:
            report = _qc(root)
            peaks.append(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()
        assert report.document_count == len(report.documents) == count
        del report
    assert peaks[0] > 0
    assert peaks[1] < 6 * peaks[0], peaks

@pytest.mark.parametrize("load", ["dat_path", "opt_path"])
def test_load_files_must_be_inside_volume(tmp_path, load):
    root = fixtures.volume(tmp_path / "volume", ("BEGDOC",), [("A1",)])
    paths = {"dat_path": root / "DATA/volume.dat", "opt_path": root / "DATA/volume.opt"}
    paths[load] = fixtures.write_file(tmp_path, "outside", b"synthetic")
    with pytest.raises(ValueError, match="unsafe_path"):
        qc_volume(root, **paths, profile=FieldProfile("synthetic", {"BEGDOC": "begin_bates"}))

def test_parser_findings_share_volume_cap(tmp_path):
    root = fixtures.volume(tmp_path, ("BEGDOC",), [("A1",)] + [("bad", "row")] * 1200, [fixtures.opt_page("A1", count="001")])
    fixtures.write_file(root, "DATA/volume.opt", (root / "DATA/volume.opt").read_bytes() + b"bad,row\n" * 1300)
    report = _qc(root)
    assert len([f for f in report.findings if f.code == "field_count_mismatch"]) == 1000
    summaries = [f for f in report.findings if f.truncated_code == "field_count_mismatch"]
    assert len(summaries) == 1 and summaries[0].count == 1500
    assert report.document_count == report.page_count == 1
    assert report.pages[0].values[6] == "001" and not any(f.code == "page_count_mismatch" for f in report.findings)

@pytest.mark.parametrize("algorithm", ["md5", "sha1", "sha256"])
def test_hash_match_is_case_insensitive(tmp_path, algorithm):
    digest = " " + hashlib.new(algorithm, b"synthetic native").hexdigest().upper() + " "
    root = fixtures.volume(tmp_path, ("BEGDOC", "NATIVE", algorithm.upper()), [("A1", "native", digest)],
                           [fixtures.opt_page("A1")], {"native": b"synthetic native"})
    report = _qc(root)
    assert report.findings == ()
    assert report.documents[0].values[2] == digest

def test_dat_only_does_not_also_report_page_count_mismatch(tmp_path):
    root = fixtures.volume(tmp_path, ("BEGDOC", "ENDDOC"), [("A1", "A1")])
    assert [(f.code, f.line) for f in _qc(root).findings] == [("dat_only", 2)]

def test_blank_and_t_separated_dates(tmp_path):
    dates = ["", " \t", "2026-01-05T10:00", "2026-01-05T10:00:30", "2/30/2026"]
    root = fixtures.volume(tmp_path, ("BEGDOC", "DATE"), [(f"A{i}", d) for i, d in enumerate(dates)])
    report = _qc(root)
    assert _lines(report, "unparseable_date", root) == [6]
    assert [row.values[1] for row in report.documents] == dates

@pytest.mark.parametrize("name", ["a:b", r"x\y"])
def test_orphan_with_colon_name(tmp_path, name):
    root = fixtures.volume(tmp_path, ("BEGDOC", "TEXT"), [("A1", "x/y")],
                           [fixtures.opt_page("A1")], {name: b"synthetic", "x/y": b"referenced synthetic"})
    assert [(f.code, Path(f.file).name, f.line) for f in _qc(root).findings] == [("orphan_file", name, 0)]

@pytest.mark.parametrize("rows", [[], [("A1",)], [("ragged", "row")]])
def test_parse_dat_exposes_headers_without_valid_rows(tmp_path, rows):
    root = fixtures.volume(tmp_path, ("BEGDOC",), rows)
    headers = []
    tuple(parse_dat(root / "DATA/volume.dat", findings=[], headers_out=headers))
    assert headers == ["BEGDOC"]


def test_family_parent_order_and_invalid_relationships():
    from case_intelligence.source_load_file_qc import (
        family_diagnostics, family_order_key, family_pair_diagnostics, family_record,
    )

    def member(begin, end, first="A1", last="A12"):
        return family_record({"begin_bates": begin, "end_bates": end,
            "begin_attachment": first, "end_attachment": last})
    rows = [member("A10", "A12"), member("A2", "A9"), member("A1", "A1")]
    assert [row.begin_bates for row in sorted(rows, key=family_order_key)] == ["A1", "A2", "A10"]
    assert all(not family_diagnostics(row, parent_count=1, terminal_count=1) for row in rows)
    assert family_diagnostics(rows[0], parent_count=0, terminal_count=1) == ("orphan_attachment",)
    assert family_diagnostics(rows[0], parent_count=2, terminal_count=1) == ("family_conflict",)
    assert "invalid_family_range" in member("A2", "A1").diagnostics
    assert "invalid_family_range" in member("A1", "A2", "A1", "B2").diagnostics
    assert "invalid_family_range" in member("A1", "A2", "A1", "").diagnostics
    assert "invalid_family_range" in member("A1", "A20").diagnostics
    assert "invalid_family_range" in member("A-1", "A-2").diagnostics
    other = member("A10", "A20", "A10", "A20")
    assert "family_overlap" in family_pair_diagnostics(rows[0], other)
    nested = member("A3", "A5", "A3", "A5")
    assert "family_conflict" in family_pair_diagnostics(rows[0], nested)
    assert "family_cycle" in family_diagnostics(rows[0], parent_count=1, terminal_count=1, cyclic=True)
    undeclared = family_record({"begin_bates": "A4", "end_bates": "A5"})
    assert not undeclared.declared and undeclared.attachment_bounds is None
    assert family_pair_diagnostics(rows[0], undeclared) == ()


def test_family_ranges_never_expand_numeric_spans(monkeypatch):
    from case_intelligence import source_load_file_qc

    calls = []
    original = source_load_file_qc.parse_plain_label
    def counted(value):
        calls.append(value)
        return original(value)
    monkeypatch.setattr(source_load_file_qc, "parse_plain_label", counted)
    values = {"begin_bates": "A1", "end_bates": "A2", "begin_attachment": "A1",
              "end_attachment": "A999999999999999999"}
    record = source_load_file_qc.family_record(values)
    assert record.attachment_bounds == ("A", 1, 999999999999999999)
    assert not source_load_file_qc.family_diagnostics(record, parent_count=1, terminal_count=1)
    assert len(calls) == 4
    invalid = source_load_file_qc.family_record(dict(values, end_bates="B2"))
    assert invalid.diagnostics == ("invalid_family_range",)
    assert len(calls) == 8
