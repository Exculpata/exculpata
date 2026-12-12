"""Real loopback requests through preview auth, CSRF, intake, the assistant and offline exports."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import io
import json
import secrets
import subprocess
import sys
import time
import zipfile

import httpx

from case_intelligence.case_assistant import AssistantModelCall, AssistantTurn
from case_intelligence.workbench import create_workbench_app
from tests.singularity_case import productions
from tests.test_identity_membership_audit import _login
from tests.test_intake_receipt_http import put, selection, upload
from tests.test_matter_media_workflow import ACTOR
from tests.test_milestone_a_workbench import _create_matter
from tests.test_review_tools import CleanScanner
from tests.test_verify_exculpata import verifier as verifier


_JSON = {"Accept": "application/json"}
_THEORY = "No van arrived at the gate."
_PRIVATE = "Did the earlier statement include the dock?"


class _CheckAccounts:
    """Script only the model's tool selection and use the actual returned words."""
    available = True
    observed = None

    def complete_turn(self, messages, *, tools):
        results = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        if not results:
            return AssistantTurn(tool_calls=(
                AssistantModelCall("review", "stress_test_theory", {"theory": _THEORY}),
            ))
        self.observed = results[0]
        entry = self.observed["stress"]["branches"][0]["attack"]
        ref = {k: entry[k] for k in ("document_id", "source_name", "source_version_id", "location", "excerpt_digest")}
        return AssistantTurn(content=json.dumps({
            "answerable": True, "summary": entry["excerpt"],
            "findings": [{"text": entry["excerpt"], "citations": [ref], "calculation_ids": []}],
            "competing_accounts": [], "gaps": [],
        }))


def _upload(client, bench, matter, collection, items, role):
    base = f"/matters/{matter.slug}"
    store = bench.source_store(matter)
    before = set(store.documents)
    formats = {"txt": "text/plain", "pdf": "application/pdf", "csv": "text/csv"}
    files = [dict(name=name, relative_path=name, size=len(body), media_type=formats[name.split(".")[-1]])
             for name, body in items.items()]
    indexes = list(range(len(files)))
    receipt = selection(client, matter.slug, files, indexes, key=sha256(collection.encode()).hexdigest()[:32],
                        title=collection)
    session = upload(client, matter.slug, receipt, files, indexes, collection_name=collection)
    for item, data in zip(session["items"], items.values(), strict=True):
        put(client, item, data)
        finalized = client.post(item["finalize_url"])
        assert finalized.status_code == 200, finalized.text
    deadline = time.monotonic() + 40
    while any(bench.workspace.active_matter_work_counts(matter.matter_id).values()):
        assert time.monotonic() < deadline
        time.sleep(.05)
    fresh = [store.get(key) for key in set(store.documents) - before]
    assert len(fresh) == len(items)
    result = {}
    for doc in fresh:
        assert doc.state == "ready" and doc.digest == sha256(items[doc.display_name]).hexdigest()
        path = f"{base}/sources/{store.action_token(doc)}/role"
        saved = client.put(path, json={"source_role": role, "expected_revision": 0})
        assert saved.status_code == 200 and saved.json()["source_role"] == role, saved.text
        candidate = bench._candidate(matter, doc, next(doc.iter_parsed_units()), 1)
        result[doc.display_name] = bench._citation(matter, candidate, store=store)
    return result


def _action(client, base, kind, **entry):
    result = client.post(f"{base}/{kind}/actions", data=entry, follow_redirects=False)
    assert result.status_code == 303, result.text
    return result.headers["location"].split("?")[0].split("/")[-1]


def _review(client, bench, matter):
    base = f"/matters/{matter.slug}"
    charging, first, _, friday = productions(multimedia=False)
    charge = _upload(client, bench, matter, "Allegations", charging, "charging_document")["charge.txt"]
    prior = _upload(client, bench, matter, "Production 001", {
        "CH0001.pdf": first["CH0001.pdf"], "CH0006.pdf": first["CH0006.pdf"],
        "call.txt": b"River said a white van arrived.",
    }, "discovery_production")
    entity = _action(client, base, "entities", action="create", display_name="River")
    event = _action(client, base, "assertions", action="create", title="Count 1 | Presence",
                    statement="Compare the reported arrival.", record_type="event", attributed_to="Charge",
                    support=charge.support_token, entity_id=entity, entity_revision=1, role="witness")
    for revision, name in enumerate(("CH0001.pdf", "call.txt"), 1):
        _action(client, base, "assertions", action="attach", assertion_id=event,
                attributed_to=f"River | 2026-09-0{revision}T04:00:00Z", expected_revision=revision,
                support=prior[name].support_token, stance="supporting" if revision == 1 else "competing")
    response = client.post(base + "/trial-review/stress", data={"theory": _THEORY}, headers=_JSON)
    assert response.status_code == 200, response.text
    review = response.json()
    assert len(review["matrix"]) == 4
    branch, = review["stress"]["branches"]
    assert branch["attack"]["bbox"] and branch["rebuttals"][0]["excerpt"] == "River said a white van arrived."
    chapter, = review["chapters"]
    path = base + "/trial-review/chapters/" + chapter["chapter_id"]
    edit = {"expected_revision": chapter["revision"], "index": 1, "question": _PRIVATE}
    assert client.post(path, data=edit, follow_redirects=False).status_code == 303
    assert client.post(path, data=edit, follow_redirects=False).status_code == 409
    assert _PRIVATE in client.get(path + ".md").text
    with zipfile.ZipFile(io.BytesIO(client.get(path + ".docx").content)) as doc:
        assert _PRIVATE.encode() in doc.read("word/document.xml")
    return prior, friday


def _ask(client, bench, matter, model):
    conversation = bench.workspace.get_conversation(matter.matter_id).conversation_id
    response = client.post(f"/matters/{matter.slug}/ask", data={
        "conversation": conversation, "question": "Which recorded account challenges this theory? " + _THEORY,
        "request_key": "answer-request-" + "b" * 32,
    }, headers=_JSON)
    assert response.status_code == 202, response.text
    job = response.json()
    deadline = time.monotonic() + 35
    while job["state"] in {"queued", "running"} and time.monotonic() < deadline:
        time.sleep(.05)
        job = client.get(job["status_url"]).json()
    assert job["state"] == "succeeded", (job, model.observed)
    assert model.observed["stress"]["branches"] and _PRIVATE not in str(model.observed)
    message = bench.workspace.messages(matter.matter_id, conversation)[-1]
    assert "red van arrived" in message.content
    assert message.payload["case_assistant"]["proof_bundle"]["root_sha256"]


def _delta(client, bench, matter, friday):
    base = f"/matters/{matter.slug}"
    response = client.get(base + "/dossier", headers=_JSON)
    assert response.status_code == 200, response.text
    assert response.json()["review"]["matrix"]
    _upload(client, bench, matter, "Production 002",
            {name: body for name, body in friday.items() if name.startswith("CH")}, "discovery_production")
    response = client.get(base + "/dossier", headers=_JSON)
    assert response.status_code == 200, response.text
    delta = response.json()["delta"]
    assert delta["arrived"] == [["CH0002", "CH0003"]], delta
    assert delta["remaining"] == [["CH0004", "CH0005"]], delta
    assert [m["label"] for m in delta["mutations"]] == ["CH0001"]
    assert {item.split()[0] for item in delta["stale"]} >= {"Chapter", "Answer", "Proof"}
    print("Production change", delta["arrived"], "still missing", delta["remaining"], "stale", len(delta["stale"]))


def _binder(client, matter, prior):
    route = f"/matters/{matter.slug}/courtroom-binder"
    selected = prior["CH0001.pdf"].document_id
    limited = client.get(route, params={"disclose": selected})
    assert limited.status_code == 200, limited.text[:300]
    with zipfile.ZipFile(io.BytesIO(limited.content)) as archive:
        assert len(archive.namelist()) == 3
        public = json.loads(archive.read("proof.json"))
        assert [r["id"] for r in public["records"]] == [selected]
        assert all([_PRIVATE.encode() not in archive.read(name) for name in archive.namelist()])
        assert "CH0006" not in str(public) and "charge.txt" not in str(public)
    full = client.get(route)
    assert full.status_code == 200, full.text[:300]
    with zipfile.ZipFile(io.BytesIO(full.content)) as archive:
        assert archive.testzip() is None
        assert _PRIVATE.encode() in archive.read("manifest.json")
        assert _PRIVATE.encode() not in archive.read("jury.html")
        assert "index.html" in archive.namelist()
    return full, limited


def _handoff(client, matter):
    passphrase = secrets.token_hex(16)
    package = client.post(f"/matters/{matter.slug}/portable", data={"passphrase": passphrase})
    assert package.status_code == 200, package.text[:200]
    assert _PRIVATE.encode() not in package.content
    restored = client.post("/matters/restore-package",
                           data={"passphrase": passphrase, "name": "Synthetic second workspace"},
                           files={"package": ("review.exculpata-matter", package.content, "application/octet-stream")},
                           follow_redirects=False)
    assert restored.status_code == 303, restored.text[:200]
    assert matter.slug not in restored.headers["location"]
    refreshed = client.get(restored.headers["location"], headers=_JSON)
    assert refreshed.status_code == 200, refreshed.text[:200]
    chapter, = refreshed.json()["review"]["chapters"]
    assert chapter["questions"][1]["question"] == _PRIVATE
    assert chapter["questions"][1]["imported"] is True
    delta = refreshed.json()["delta"]
    assert delta["arrived"] == [["CH0002", "CH0003"]], delta
    assert delta["remaining"] == [["CH0004", "CH0005"]], delta
    assert [m["label"] for m in delta["mutations"]] == ["CH0001"]
    repeats = [r for r in delta["occurrences"] if r["label"] == "CH0001"]
    assert [r["name"] for r in repeats] == ["CH0001.pdf", "CH0001.pdf"]
    assert len({r["production"] for r in repeats}) == 2
    print("Authenticated handoff", len(package.content), "bytes")


def _offline(folder, response):
    root = response.headers["X-Exculpata-Root-SHA256"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert all([(folder / path).resolve().is_relative_to(folder) for path in archive.namelist()])
        archive.extractall(folder)
    command = [sys.executable, "-I", "-S", str(folder / "verify_exculpata_proof.py"), str(folder), "--root", root]
    assert subprocess.run(command, timeout=30).returncode == 0
    print(folder.name, "verified", len(response.content), "bytes", root)


def test_singularity_loopback(tmp_path, monkeypatch, verifier):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_CASE_ASSISTANT", "1")
    model = _CheckAccounts()
    app = create_workbench_app(tmp_path / "runtime", generator=model, auth_mode="preview", secure_cookie=False,
                               background_ingestion=True, ingestion_workers=1, learned_retrieval=False, malware_scanner=CleanScanner())
    with closing(app.state.workbench) as bench, verifier["serve_loopback"](app, timeout=20) as url:
        with httpx.Client(base_url=url, follow_redirects=True, trust_env=False, timeout=60) as client:
            _, csrf = _login(client, "taylor-morgan", "/matters/new")
            client.headers["X-CSRF-Token"] = csrf
            slug = _create_matter(client, "Synthetic trial review")
            matter = bench.matter(slug, ACTOR)
            prior, friday = _review(client, bench, matter)
            _ask(client, bench, matter, model)
            _delta(client, bench, matter, friday)
            full, limited = _binder(client, matter, prior)
            _handoff(client, matter)
    _offline(tmp_path / "full", full)
    _offline(tmp_path / "disclosure", limited)
