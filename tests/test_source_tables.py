"""Table extraction cannot reinterpret hostile XML or move a row locator."""
from io import BytesIO
from zipfile import ZipFile

import pytest

from case_intelligence.extended_extract import extract_xlsx
from tests.omega_crucible_case import bank


def tamper(path, old, new, name="xl/worksheets/sheet1.xml"):
    with ZipFile(BytesIO(bank("xlsx"))) as source, ZipFile(path, "w") as dest:
        for member in source.namelist():
            raw = source.read(member)
            if member == name:
                assert old in raw
                raw = raw.replace(old, new, 1)
            dest.writestr(member, raw)


@pytest.mark.parametrize("old,new,name", [
    (b"<worksheet", b'<!DOCTYPE worksheet [<!ENTITY field "value">]><worksheet', "xl/worksheets/sheet1.xml"),
    (b'r="A1"', b'r="A2"', "xl/worksheets/sheet1.xml"),
    (b'r="B1"', b'r="A1"', "xl/worksheets/sheet1.xml"),
    (b'<row r="2">', b'<row r="1">', "xl/worksheets/sheet1.xml"),
    (b'<row r="2">', b'<row r="0">', "xl/worksheets/sheet1.xml"),
    (b'name="Period 2"', b'name="Period 1"', "xl/workbook.xml"),
    (b'Id="rId2"', b'Id="rId1"', "xl/_rels/workbook.xml.rels"),
    (b'Target="worksheets/sheet1.xml"', b'Target="worksheets/sheet1.xml" TargetMode="External"',
     "xl/_rels/workbook.xml.rels"),
])
def test_unsafe_or_ambiguous_structure_is_rejected_at_intake(tmp_path, old, new, name):
    path = tmp_path / "sample.xlsx"
    tamper(path, old, new, name)
    with pytest.raises(ValueError):
        extract_xlsx(path)


def test_sparse_rows_keep_true_sheet_position(tmp_path):
    path = tmp_path / "sample.xlsx"
    with ZipFile(BytesIO(bank("xlsx"))) as source, ZipFile(path, "w") as dest:
        for member in source.namelist():
            raw = source.read(member)
            if member == "xl/worksheets/sheet1.xml":
                raw = raw.replace(b'r="7"', b'r="22"')
                for column in "ABCDEF":
                    raw = raw.replace(f'r="{column}7"'.encode(), f'r="{column}22"'.encode())
            dest.writestr(member, raw)
    section = extract_xlsx(path)[0]
    assert "Row 22: B22: Closing balance" in section.text
    assert "Row 7:" not in section.text and "22" in section.label
