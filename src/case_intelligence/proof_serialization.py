"""Bounded v1 answer proof encoding shared by verification and preservation."""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Mapping, TypedDict
import zlib


class ProofBundle(TypedDict):
    schema: str
    matter_id: str
    inventory: list[dict]
    spans: list[dict]
    receipts: list[dict]
    claims: list[dict]
    ledger: list[dict]
    coverage: dict
    gaps: list[str]
    root_sha256: str


SCHEMA = "exculpata.proof.v1"


def canonical(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def proof_root(bundle: Mapping) -> str:
    chain = bytes(32)
    for key in sorted(set(bundle) - {"root_sha256"}):
        chain = hashlib.sha256(chain + canonical([key, bundle[key]])).digest()
    return chain.hex()


# The existing saved-answer budget includes all receipts. Pack large proofs
# losslessly and leave their independent commitment visible to the reviewer.
_MAX_REPLAY_BYTES = 64 * 1024 * 1024


def pack_proof(bundle):
    if not bundle:
        return None
    raw = canonical(bundle)
    if len(raw) < 16_384:
        return bundle
    return {
        "root_sha256": bundle["root_sha256"],
        "encoding": "zlib+base64",
        "data": base64.b64encode(zlib.compress(raw, level=9)).decode("ascii"),
    }


def unpack_proof(data):
    if not isinstance(data, dict):
        raise ValueError("Missing proof.")
    if "encoding" not in data:
        return data
    if data.get("encoding") != "zlib+base64" or not isinstance(data.get("data"), str):
        raise ValueError("Unsupported proof encoding.")
    try:
        reader = zlib.decompressobj()
        raw = reader.decompress(
            base64.b64decode(data["data"], validate=True), _MAX_REPLAY_BYTES
        )
        if not reader.eof or reader.unused_data or reader.unconsumed_tail:
            raise ValueError("Invalid proof length.")
        proof = json.loads(raw)
        if (
            not isinstance(proof, dict)
            or proof.get("root_sha256") != data.get("root_sha256")
            or proof_root(proof) != data.get("root_sha256")
        ):
            raise ValueError("Invalid proof digest.")
        return proof
    except (zlib.error, RecursionError) as exc:
        raise ValueError("Invalid proof encoding.") from exc
