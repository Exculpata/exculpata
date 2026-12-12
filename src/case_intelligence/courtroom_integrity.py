"""Portable courtroom manifest and proof checks. No database or model access."""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
from pathlib import Path, PurePosixPath
import re

COURTROOM_BINDER_SCHEMA = "exculpata-courtroom-binder-v4"
_LEGACY = "exculpata-courtroom-binder-v3"
MAX_COURTROOM_BINDER_BYTES = 250 * 1024 * 1024
INDEX_MEMBER = PurePosixPath("index").with_suffix(".html").as_posix()
MANIFEST_MEMBER = PurePosixPath("manifest").with_suffix(".json").as_posix()


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def safe_member(name: str) -> bool:
    path = PurePosixPath(name)
    return bool(name and path.parts and not path.is_absolute() and str(path) == name
                and ".." not in path.parts and not re.search(r"[\\:\x00-\x1f]", name))


def verify_bound_proof(bundle: dict, matter_id: str, exhibits: Mapping, originals: Mapping,
                       *, expected_root: str) -> bool:
    """Check the binding to this export, in addition to replaying the proof."""
    from .proof_bundle import verify_proof_bundle

    if not isinstance(bundle, dict) or bundle.get("matter_id") != matter_id:
        return False
    if not verify_proof_bundle(bundle, originals, expected_root=expected_root):
        return False
    for source in bundle["inventory"]:
        exhibit = exhibits.get(source["document_id"])
        if (not exhibit or source["source_version_id"] != exhibit["source_version_id"]
                or source["original_sha256"] != exhibit["sha256"]):
            return False
    return True


def verify_courtroom_binder(directory: Path, *, expected_sha256: str | None = None) -> bool:
    """Replay the extracted folder. Supply the separately held manifest hash to authenticate it."""
    try:
        return _verify_folder(Path(directory), expected_sha256)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError,
            ArithmeticError):
        return False


def _verify_folder(directory: Path, expected_sha256: str | None) -> bool:
    manifest_path = directory / MANIFEST_MEMBER
    if (directory.is_symlink() or manifest_path.is_symlink() or not manifest_path.is_file()
            or manifest_path.stat().st_size > MAX_COURTROOM_BINDER_BYTES):
        return False
    raw = manifest_path.read_bytes()
    if expected_sha256 is not None and hashlib.sha256(raw).hexdigest() != expected_sha256:
        return False
    manifest = json.loads(raw)
    if canonical(manifest) != raw or manifest["schema"] not in (_LEGACY, COURTROOM_BINDER_SCHEMA):
        return False
    files = manifest["files"]
    expected = {item["path"] for item in files}
    if (len(expected) != len(files) or len(files) != manifest["total_files"]
            or INDEX_MEMBER not in expected or MANIFEST_MEMBER in expected):
        return False
    actual = set()
    for path in directory.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            return False
        if path.is_file():
            actual.add(path.relative_to(directory).as_posix())
    if actual != expected | {MANIFEST_MEMBER}:
        return False
    total = 0
    exhibits = {}
    originals = {}
    proofs = []
    for item in files:
        name = item["path"]
        if not safe_member(name):
            return False
        path = directory / name
        size = path.stat().st_size
        total += size
        if size != item["bytes"] or total > MAX_COURTROOM_BINDER_BYTES:
            return False
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != item["sha256"]:
                return False
        if name.startswith("originals/"):
            key = item["document_id"]
            if key in exhibits:
                return False
            exhibits[key] = item
            originals[key] = path
        elif name.startswith("proofs/"):
            proofs.append((item, json.loads(path.read_bytes())))
    if total != manifest["total_bytes"] or len(proofs) != manifest["proof_count"]:
        return False
    # The page pins everything except itself. The separate manifest pins the page too.
    evidence = {key: value for key, value in manifest.items()
                if key not in {"evidence_sha256", "total_files", "total_bytes"}}
    outside = {INDEX_MEMBER}
    if manifest["schema"] == COURTROOM_BINDER_SCHEMA:
        from .portable_proof import verify_directory

        outside.add("proof.json")
        proof = json.loads((directory / "proof.json").read_bytes())
        if "seed" not in proof:
            return False
        verify_directory(directory, expected_root=proof["root_sha256"])
    evidence["files"] = [item for item in files if item["path"] not in outside]
    root = hashlib.sha256(canonical(evidence)).hexdigest()
    if root != manifest["evidence_sha256"] or (
        f'<meta name="evidence-sha256" content="{root}">'.encode() not in (directory / INDEX_MEMBER).read_bytes()
    ):
        return False
    from .courtroom_deck import clock_detail

    by_path = {entry["path"]: entry for entry in files}
    for slide in manifest["deck"]:
        if len(slide["panels"]) == 2 and canonical(slide["clock"]) != canonical(clock_detail(slide["panels"])):
            return False
        for panel in slide["panels"]:
            original = exhibits[panel["document_id"]]
            asset = by_path[panel["path"]]
            if (asset["document_id"] != panel["document_id"]
                    or asset["source_version_id"] != original["source_version_id"]
                    or (asset != original and asset["source_sha256"] != original["sha256"])):
                return False
            if "unit_text" in panel:
                text = panel["unit_text"]
                digest = original["sha256"] if panel["chunk_id"].startswith("img-p") else hashlib.sha256(text.encode()).hexdigest()
                if (panel["excerpt"] not in text or panel["source_version_id"] != original["source_version_id"]
                        or panel["excerpt_digest"] != digest):
                    return False
            if panel.get("trimmed") and (asset["start_ms"], asset["end_ms"]) != (
                    panel["start_ms"], panel["end_ms"]):
                return False
    return all(verify_bound_proof(proof, manifest["matter_id"], exhibits, originals,
                                  expected_root=file["root_sha256"]) for file, proof in proofs)
