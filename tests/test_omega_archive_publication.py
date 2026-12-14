"""A short member write must not produce a downloadable verified package."""
from hashlib import sha256
import zipfile

import pytest

from case_intelligence import portable_proof


@pytest.mark.parametrize("kind", ["original", "proof", "verifier"])
@pytest.mark.parametrize("damage", ["short", "substitute"])
def test_opened_archive_is_replayed_before_publication(monkeypatch, kind, damage):
    key, raw = "receipt", b"entry 37\n"
    path = "originals/" + key
    original = dict(kind="original", id=key, path=path, version="v8", media_type="text/plain",
                    sha256=sha256(raw).hexdigest())
    proof = portable_proof.merkle_evidence([original])
    untouched = portable_proof.disclosure_zip(proof, [key], {path: raw}.__getitem__)
    assert portable_proof.verify_zip(untouched, expected_root=proof["root_sha256"], selective=True)
    output = {"original": path, "proof": portable_proof.PROOF_MEMBER, "verifier": "verify_exculpata_proof.py"}
    write = zipfile.ZipFile.writestr
    touched = []

    def incomplete(archive, member, payload, *args, **kwargs):
        if member == output[kind]:
            touched.append(member)
            payload = payload[:-1] if damage == "short" else bytes([payload[0] ^ 1]) + payload[1:]
        return write(archive, member, payload, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "writestr", incomplete)
    with pytest.raises(ValueError):
        portable_proof.disclosure_zip(proof, [key], {path: raw}.__getitem__)
    assert touched == [output[kind]]
