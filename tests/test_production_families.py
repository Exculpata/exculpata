"""Comparable physical membership requires explicit, current load-file assertions."""
from hashlib import sha256
import json

import pytest

from case_intelligence import source_load_files
from case_intelligence.case_assistant_tools import MatterToolRuntime
from case_intelligence.production_summary import build_summary, render_markdown
from case_intelligence.source_roles import SourceRoleService
from tests.test_discovery_compiler import admit, linked as linked


HEADER = ("BEGDOC", "ENDDOC", "BEGATTACH", "ENDATTACH", "NATIVEPATH")
ROWS = [
    ("G010", "G010", "G010", "G012", "gate.txt"),
    ("G011", "G012", "G010", "G012", "cart.txt"),
]
INDEX = b"G010,V1,gate.tif,Y,,,1\nG011,V1,cart1.tif,Y,,,2\nG012,V1,cart2.tif,,,,\n"


def dat(rows=ROWS, header=HEADER):
    return "".join("\x14".join(row) + "\n" for row in [header, *rows]).encode()


def pair(tmp_path, raw, image=INDEX, suffix="opt"):
    first, second = tmp_path / "records.dat", tmp_path / f"records.{suffix}"
    first.write_bytes(raw)
    second.write_bytes(image)
    return source_load_files.production_families(first, second)


def test_family_with_multipage_attachment_retains_membership_and_physical_lines(tmp_path):
    result = pair(tmp_path, dat(ROWS[::-1]))
    group, = result["families"]
    assert not result["gaps"] and group["rows"] == [3, 2]
    assert group["parent"] == "G010" and group["children"] == ["G011"]
    assert group["end_attachment"] == "G012" and group["index_format"] == "opt"
    parent, child = group["members"]
    assert parent["index_rows"] == [1] and child["index_rows"] == [2, 3]
    assert child["end_bates"] == "G012" and child["row"] == 2
    assert child["native_path"] == "cart.txt"
    assert group["dat_sha256"] == sha256(dat(ROWS[::-1])).hexdigest()
    assert group["index_sha256"] == sha256(INDEX).hexdigest()


@pytest.mark.parametrize("defect", [
    "orphan", "bad_first", "duplicate_parent", "duplicate_index", "missing_terminal", "bad_count",
    "interior_hole", "alias", "no_start", "foreign_end", "orphan_image", "untrusted_reference",
    "untrusted_index", "unbounded", "missing_page", "omitted_member", "overlap",
])
def test_malformed_production_cannot_corroborate_a_family(tmp_path, defect):
    rows = [list(row) for row in ROWS]
    header, image = HEADER, INDEX
    if defect == "orphan":
        rows.pop(0)
    if defect == "bad_first":
        rows[0][2] = "G011"
    if defect == "duplicate_parent":
        rows.append(rows[0])
    if defect == "duplicate_index":
        image += INDEX.splitlines(keepends=True)[0]
    if defect == "missing_terminal":
        rows[1][1] = "G011"
    if defect == "bad_count":
        image = INDEX.replace(b",,,2\n", b",,,3\n")
    if defect == "interior_hole":
        rows[1][0] = "G012"
        image = b"G010,V1,gate.tif,Y,,,1\nG012,V1,cart.tif,Y,,,1\n"
    if defect == "alias":
        header += ("BEGBATES",)
        for row in rows:
            row.append("G900")
    if defect == "no_start":
        image = INDEX.replace(b",Y,", b",,", 1)
    if defect == "foreign_end":
        rows[1][1] = "H012"
    if defect == "orphan_image":
        image = INDEX.replace(b"G010", b"G020")
    if defect == "untrusted_reference":
        rows[0][-1] = "..\\gate.txt"
    if defect == "untrusted_index":
        image = INDEX.replace(b"cart2.tif", b"../cart2.tif")
    if defect == "unbounded":
        rows[0][3] = rows[1][3] = rows[1][1] = "G" + "9" * 18
    if defect == "missing_page":
        image = INDEX.replace(b"G012", b"G013")
    if defect == "omitted_member":
        rows[1][2] = rows[1][3] = ""
    if defect == "overlap":
        rows.append(["G012", "G012", "G012", "G012", "other.txt"])
    result = pair(tmp_path, dat(rows, header), image)
    assert result["gaps"] and not result["families"]
    assert all(g["reason"] and g["row"] >= 1 and len(g["sha256"]) == 64 for g in result["gaps"])


def test_dii_image_counts_cannot_create_unsupplied_page_labels(tmp_path):
    raw = (b"@FULLTEXT DOC\n@T first\n@BATESBEG G010\n@D @I\\\ngate.tif\n"
           b"@T sec\n@BATESBEG G011\n@D @I\\\nfirst.tif\nsecond.tif\n")
    result = pair(tmp_path, dat(), raw, "dii")
    group, = result["families"]
    parent, child = group["members"]
    assert parent["index_rows"] == [2] and child["index_rows"] == [6]
    assert child["image_count"] == 2 and not child["page_labels"]
    assert not result["gaps"]
    mismatch = pair(tmp_path, dat(), raw.replace(b"second.tif\n", b""), "dii")
    assert mismatch["gaps"] and not mismatch["families"]


def test_no_relationship_without_declared_bounds(tmp_path):
    rows = [tuple([x[0], x[1], "", "", x[4]]) for x in ROWS]
    result = pair(tmp_path, dat(rows))
    assert not result["families"] and result["status"] == "not_declared"


def intake(backend, matter):
    return [admit(backend, matter, name, raw, media_type="text/plain") for name, raw in (
        ("gate.txt", b"north entry"), ("cart.txt", b"blue carriage"),
        ("records.dat", dat()), ("records.opt", INDEX),
    )]


def test_active_family_is_the_same_in_review_assistant_search_and_exports(linked):
    client, backend, matter, _ = linked
    parent, child, load, index = intake(backend, matter)
    store = backend.bench.source_store(matter)
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend)
    change = runtime.invoke("compare_productions", {})
    family, = change["families"]
    assert [m["document_id"] for m in family["members"]] == [parent.document_id, child.document_id]
    assert [m["sha256"] for m in family["members"]] == [parent.digest, child.digest]
    assert [m["source_version_id"] for m in family["members"]] == [parent.version_id, child.version_id]
    assert family["dat_document_id"] == load.document_id and family["index_document_id"] == index.document_id
    assert family["dat_sha256"] == load.digest and family["index_sha256"] == index.digest
    summary = build_summary(matter.display_name, matter.slug, store, store.action_token(load))
    assert summary["families"] == [family]
    rendered = render_markdown(summary)
    assert all(label in rendered for label in ["G010", "G011", "G012", "records.opt", "records.dat"])
    assert "Attachment families" in rendered
    exact = backend.bench.exact_search(matter, 'bates:G012 AND "blue carriage"')
    hit, = exact.items
    assert hit.document_id == child.document_id and hit.family_parent == "G010"
    page = client.get(f"/matters/{matter.slug}/dossier", headers={"Accept": "application/json"}).json()
    assert page["delta"]["families"] == [family]


def test_narrow_scope_and_reclassified_members_do_not_leak_a_family(linked):
    _, backend, matter, _ = linked
    parent, child, load, index = intake(backend, matter)
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend)
    scoped = runtime.invoke("compare_productions", {"document_ids": [parent.document_id]})
    assert not scoped["families"]
    assert "G011" not in json.dumps(scoped) and child.digest not in json.dumps(scoped)
    store = backend.bench.source_store(matter)
    SourceRoleService(backend.bench.workspace).update(matter.matter_id, backend.actor_id, store.action_token(child),
        source_role="defense_background", expected_revision=1, request_id="remove-member")
    current = runtime.invoke("compare_productions", {})
    assert not current["families"] and child.digest not in json.dumps(current)
    assert current["gaps"]


@pytest.mark.parametrize("start,end", [("G012", "G012"), ("G009", "G015"), ("G012", "G050")])
def test_undeclared_document_intersecting_a_family_must_invalidate_it(tmp_path, start, end):
    extra = (start, end, "", "", "other.txt")
    result = pair(tmp_path, dat([*ROWS, extra]))
    assert not result["families"]
    assert {g["row"] for g in result["gaps"] if "overlap" in g["reason"]} >= {2, 4}


def test_missing_companion_in_an_authorized_selection_is_a_cited_gap(linked):
    _, backend, matter, _ = linked
    parent, child, load, index = intake(backend, matter)
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend)
    selection = [parent.document_id, child.document_id, load.document_id]
    data = runtime.invoke("compare_productions", {"document_ids": selection})
    assert not data["families"] and index.digest not in json.dumps(data)
    assert any(load.digest in gap and "image_index" in gap and "row 2" in gap for gap in data["gaps"])


def test_image_only_dat_can_bind_only_unique_explicit_single_images(linked):
    _, backend, matter, _ = linked
    from tests.omega_crucible_media import stack

    store = backend.bench.source_store(matter)
    parent = admit(backend, matter, "gate.tif", stack(1), media_type="image/tiff")
    child = admit(backend, matter, "cart.tif", stack(1), media_type="image/tiff")
    body = dat([("G010", "G010", "G010", "G011"), ("G011", "G011", "G010", "G011")], HEADER[:4])
    load = admit(backend, matter, "pages.dat", body, media_type="text/plain")
    index = b"G010,V1,gate.tif,Y,,,1\nG011,V1,cart.tif,Y,,,1\n"
    admit(backend, matter, "pages.opt", index, media_type="text/plain")
    summary = build_summary(matter.display_name, matter.slug, store, store.action_token(load))
    family, = summary["families"]
    assert [m["document_id"] for m in family["members"]] == [parent.document_id, child.document_id]
    assert [row["path"] for row in summary["load_rows"]] == ["gate.tif", "cart.tif"]
    assert "Attachment families" in render_markdown(summary)
