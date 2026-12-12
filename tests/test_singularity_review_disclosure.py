"""Synthetic regressions for independent and retained roots and projection inputs."""
import hashlib
import io
import json
import subprocess
import sys
import zipfile

import pytest

from case_intelligence import courtroom_binder, portable_proof as proof
from case_intelligence.source_roles import SourceRoleService
from tests.test_singularity_gauntlet_courtroom import _items
from tests.test_trial_review import linked as linked

ROOT_HEADER = "X-Exculpata-Root-SHA256"
KIND_HEADER = "X-Exculpata-Root-Kind"


def test_independent_http_roots_and_retained_archive_opening(linked, tmp_path):
    client, _, matter, citations = linked
    target = citations[2].document_id
    endpoint = f"/matters/{matter.slug}/courtroom-binder"
    binder = client.get(endpoint)
    first, second = (client.get(endpoint, params={"disclose": target}) for _ in range(2))
    assert binder.status_code == first.status_code == second.status_code == 200
    retained, standalone, other = (r.headers[ROOT_HEADER] for r in (binder, first, second))
    assert len({retained, standalone, other}) == 3
    assert binder.headers.get(KIND_HEADER) == "private-binder"
    for response in first, second:
        assert response.headers.get(KIND_HEADER) == "independent-disclosure"
        assert "independent-disclosure.zip" in response.headers["Content-Disposition"]
        assert "X-Courtroom-Manifest-SHA256" not in response.headers
    binder_file, opened = tmp_path / "binder.zip", tmp_path / "opening.zip"
    binder_file.write_bytes(binder.content)
    command = [sys.executable, "-I", "-S", "tools/verify_exculpata_proof.py"]
    select = [*command, str(binder_file), "--select", target, "--output", str(opened)]
    assert subprocess.run([*select, "--root", standalone], timeout=15).returncode == 1
    assert not opened.exists()
    assert subprocess.run([*select, "--root", retained], timeout=15).returncode == 0
    verify = [*command, str(opened), "--selective", "--root", retained]
    assert subprocess.run(verify, timeout=15).returncode == 0
    assert subprocess.run([*verify[:-1], standalone], timeout=15).returncode == 1
    for body, root, wrong in ((opened.read_bytes(), retained, standalone),
                              (first.content, standalone, retained), (second.content, other, retained)):
        part = proof.verify_zip(body, expected_root=root, selective=True)
        assert [r["id"] for r in part["records"]] == [target]
        assert "seed" not in part
        with pytest.raises(ValueError):
            proof.verify_zip(body, expected_root=wrong)
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            assert len(archive.namelist()) == 3
            for name in archive.namelist():
                payload = archive.read(name)
                assert b"Private hypothesis" not in payload and b"Observer" not in payload
                assert all(c.document_id.encode() not in payload for c in citations if c.document_id != target)


@pytest.mark.parametrize("change", ["reverted-role", "original"])
def test_export_refuses_midflight_changes(linked, monkeypatch, change):
    client, backend, matter, citations = linked
    source = citations[2].document_id
    store = backend.bench.source_store(matter)
    build = courtroom_binder.build_courtroom_binder_artifact

    def changed(**kwargs):
        artifact = build(**kwargs)
        if change == "original":
            store.source_path(source, verify_digest=False).write_bytes(b"changed original")
        else:
            roles = SourceRoleService(backend.bench.workspace)
            for revision, role in enumerate(("defense_background", "discovery_production"), 1):
                roles.update(matter.matter_id, backend.actor_id, store.action_token(store.get(source)),
                             source_role=role, expected_revision=revision, request_id="synthetic-race")
        return artifact

    monkeypatch.setattr(courtroom_binder, "build_courtroom_binder_artifact", changed)
    response = client.get(f"/matters/{matter.slug}/courtroom-binder", params={"disclose": source})
    assert response.status_code == 409
    assert ROOT_HEADER not in response.headers and not response.content.startswith(b"PK")


def test_opening_uses_128_bit_positions_and_rejects_each_mutated_sibling():
    full = proof.merkle_evidence(_items())
    part = proof.disclose_evidence(full, ["gate"])
    siblings = part["paths"]["gate"]
    assert len(siblings) == 128
    index = int.from_bytes(hashlib.sha256(b"\x02gate").digest()[:16], "big")
    node = hashlib.sha256(b"\x00" + proof.canonical(part["records"][0])).digest()
    for i, sibling in enumerate(siblings):
        neighbor = bytes.fromhex(sibling)
        node = hashlib.sha256(b"\x01" + (neighbor + node if index & 1 else node + neighbor)).digest()
        index >>= 1
        siblings[i] = (bytes([neighbor[0] ^ 1]) + neighbor[1:]).hex()
        assert not proof.verify_disclosure(part, {"gate": b"42"}, expected_root=full["root_sha256"])
        siblings[i] = sibling
    assert node.hex() == full["root_sha256"]


@pytest.mark.parametrize("box", ["0011", ["0", "0", "1", "100000"], ["0", "0", "1", "1", "1"]])
def test_frame_requires_four_bounded_coordinates(box):
    source = _items()[0]
    frame = dict(id="page", kind="frame", source=source["id"], page=1, sha256=source["sha256"], bbox=box)
    with pytest.raises(ValueError):
        proof.merkle_evidence([source, frame])


@pytest.mark.parametrize("tamper", ["sidecar", "total_bytes", "total_files"])
def test_binder_rejects_uncommitted_sidecar_metadata(linked, tamper):
    client, _, matter, _ = linked
    response = client.get(f"/matters/{matter.slug}/courtroom-binder")
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(response.content)) as original, zipfile.ZipFile(output, "w") as forged:
        for name in original.namelist():
            data = original.read(name)
            if name == "manifest.json":
                manifest = json.loads(data)
                if tamper == "sidecar":
                    entry, = (r for r in manifest["files"] if r["path"] == "proof.json")
                    entry["note"] = "synthetic unsigned field"
                else:
                    manifest[tamper] = float(manifest[tamper])
                data = proof.canonical(manifest)
            forged.writestr(name, data)
    with pytest.raises(ValueError):
        proof.verify_zip(output, expected_root=response.headers[ROOT_HEADER])


@pytest.mark.parametrize("query", ["scope=cite", "scope=cited&scope=all"])
def test_unknown_or_duplicate_scope_cannot_widen_a_private_binder(linked, query):
    client, _, matter, _ = linked
    response = client.get(f"/matters/{matter.slug}/courtroom-binder?{query}")
    assert response.status_code == 422 and not response.content.startswith(b"PK")


@pytest.mark.parametrize("name", ["../hidden", "fake\u202efdp.txt", "bad\x85name"])
def test_control_and_traversal_paths_cannot_be_committed(name):
    from case_intelligence.courtroom_integrity import safe_member

    assert not safe_member(f"originals/{name}")
    with pytest.raises(ValueError):
        proof.merkle_evidence([dict(_items()[0], path=f"originals/{name}")])


def test_hostile_source_has_no_raw_navigation_around_folder_verification(linked):
    client, backend, matter, _ = linked
    store = backend.bench.source_store(matter)
    doc, _ = store.store_stream(
        "synthetic-page.txt", "text/plain", io.BytesIO(b"<p>Original</p><script>alert(1)</script>"),
    )
    backend.bench._ensure_source_organizations(matter, store)
    backend.bench.index_document(matter, doc.document_id)
    response = client.get(f"/matters/{matter.slug}/courtroom-binder")
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        index = archive.read("index.html").decode()
        active, = [path for path in archive.namelist() if path.endswith("synthetic-page.txt")]
        assert "alert(1)" not in index and "synthetic-page.txt" not in archive.read("jury.html").decode()
        assert f'href="{active}"' not in index
        assert 'id="stage-raw-link" download' in index


def test_overflowing_movement_proof_leaves_independent_flow_available(linked, monkeypatch):
    from tests.singularity_case import productions
    from tests.test_review_tools import CleanScanner
    from tests.test_singularity_gauntlet_solvers import _A, _B, _MOVES

    client, backend, matter, _ = linked
    bench = backend.bench
    store = bench.source_store(matter)
    monkeypatch.setattr(store, "malware_scanner", CleanScanner())
    _, first, _, _ = productions(multimedia=False)
    travel = _MOVES + "\n".join(row.replace(",120,", ",0.000000000001,") for row in (_A, _B))
    for name, data in (("movement.csv", travel.encode()), ("positions.csv", first["positions.csv"])):
        doc, _ = store.store_stream(name, "text/csv", io.BytesIO(data))
        bench._ensure_source_organizations(matter, store)
        bench.index_document(matter, doc.document_id)
        SourceRoleService(bench.workspace).update(
            matter.matter_id, backend.actor_id, store.action_token(doc), source_role="discovery_production",
            expected_revision=0, request_id="synthetic-movement",
        )
    response = client.get(f"/matters/{matter.slug}/courtroom-binder")
    assert response.status_code == 200
    binder = proof.verify_zip(response.content, expected_root=response.headers[ROOT_HEADER])
    assert any(row["kind"] == "calculation" for row in binder["records"])
    assert not any(row["kind"] == "unsat" for row in binder["records"])
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert any("movement proof" in gap for gap in json.loads(archive.read("manifest.json"))["solver_gaps"])


@pytest.mark.parametrize("prefix", ["C\\", "C\0", "C\u202e"])
def test_gap_replay_rejects_unsafe_label_prefix(prefix):
    def edge(source, number):
        return dict(source=source, label=prefix + number, basis="filename candidate", load_sha256="")

    gap = dict(id="gap", kind="label_gap", before=edge("gate", "1"), after=edge("wire", "3"),
               first=prefix + "2", last=prefix + "2")
    with pytest.raises(ValueError):
        proof.merkle_evidence([*_items(), gap])
