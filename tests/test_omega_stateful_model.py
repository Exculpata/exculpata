"""Generated histories against two live SQLite connections and the normal workbench."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import gettempdir, TemporaryDirectory
from threading import Barrier
from time import perf_counter

from fastapi import HTTPException, Request
from hypothesis import settings, strategies as st
from hypothesis.configuration import set_hypothesis_home_dir, storage_directory
from hypothesis.stateful import (
    RuleBasedStateMachine, initialize, invariant, precondition, rule, run_state_machine_as_test,
)
import pytest

from case_intelligence.app_context import auth_context
from case_intelligence.case_assistant_tools import AssistantAccessError, MatterToolRuntime
from case_intelligence.generation_errors import GenerationApprovalRequired
from case_intelligence.generation_matter import generation_matter_scope, require_generation_grant
from case_intelligence.matter_authority import authorize_matter, matter_unit_of_work, require_scope
from case_intelligence.production_delta import compare_productions
from case_intelligence.proof_bundle import verify_proof_bundle
from case_intelligence.source_roles import SourceRoleConflict
from case_intelligence.store_records import WorkspaceProblem
from case_intelligence.workbench_assistant import WorkbenchToolBackend
from tests.omega_evidence import ask, selective, verify_answer
from tests.omega_live import DESTINATION, LiveMatter, MARKER, MODEL, ORIGIN, record_bytes

RULES = "A1 A2 A3 L1 L2 L3 E1 E2 E3 E4".split()
CREDITS = st.integers(min_value=10, max_value=999)
POSITIONS = st.integers(min_value=0, max_value=19)
ROLES = ("unclassified", "discovery_production", "background", "defense_investigation")


@dataclass
class _Expected:
    version: str
    digest: str
    label: int
    amount: int
    role: str = "unclassified"
    revision: int = 0


@dataclass
class _Metrics:
    actions: Counter = field(default_factory=Counter)
    coverage: Counter = field(default_factory=Counter)
    histograms: Counter = field(default_factory=Counter)
    shapes: set = field(default_factory=set)
    digests: list = field(default_factory=list)

    def finish(self, events):
        self.histograms[len(events)] += 1
        self.shapes.add(tuple(event[0] for event in events))
        self.digests.append(sha256(json.dumps(events, separators=(",", ":")).encode()).digest())
        if len(self.digests) % 100 == 0:
            print(f"Verified {len(self.digests)} schedules, {self.coverage['A1']} checkpoints", flush=True)

    def report(self):
        return dict(schedules=len(self.digests), distinct_schedules=len(set(self.digests)),
                    distinct_action_orders=len(self.shapes), checks=sum(self.coverage.values()),
                    checkpoints=self.coverage["A1"], rules=dict(self.coverage), actions=dict(self.actions),
                    lengths=dict(self.histograms), schedule_sha256=sha256(b"".join(self.digests)).hexdigest())


def _active(machine):
    return not machine.purged


class MatterMachine(RuleBasedStateMachine):
    """A small independent oracle, recording only predicted identity and review state."""

    def __init__(self, metrics=None):
        super().__init__()
        self.stats = metrics or _Metrics()
        self.case = LiveMatter(Path(gettempdir()))
        self.events = []
        self.documents = {}
        self.deltas = []
        self.answer = self.opening = self.copy = None
        self.member = self.approved = self.purged = False
        self.note = self.case.note
        self.body = "Original human note"
        self.guest_backend = WorkbenchToolBackend(self.case.bench, self.case.guest)
        self.guest_runtime = MatterToolRuntime(self.case.key, self.case.guest, self.guest_backend)
        self.permit = None

    def _event(self, name, *values):
        self.events.append((name, *values))
        self.stats.actions[name] += 1

    def _remember(self, doc, seq, amount, label):
        assert doc.document_id not in self.documents
        expected = sha256(record_bytes(seq, amount, label=label)).hexdigest()
        assert doc.digest == expected and doc.version_id
        self.documents[doc.document_id] = _Expected(doc.version_id, expected, label, amount)

    def _insert(self, amount, label):
        seq = len(self.documents) + 1
        doc = self.case.upload(seq, amount, label=label)
        self._remember(doc, seq, amount, label)
        return doc.document_id

    def _choose(self, index):
        return tuple(self.documents)[index % len(self.documents)]

    @initialize(amount=CREDITS, grant=st.booleans(), label=st.integers(1, 9))
    def first_receipt(self, amount, grant, label):
        key = self._insert(amount, label)
        bundle = ask(self.case, self.case.store.get(key), amount, self.case.owner)
        self.answer = key, bundle, bundle["root_sha256"]
        if grant:
            self._change_member()
        self._event("start", amount, grant, label)

    def _change_member(self):
        case = self.case
        if self.member:
            case.ws.revoke_member(case.key, case.guest, case.owner)
            with pytest.raises(PermissionError):
                require_scope(self.permit, case.peer, case.key, case.guest)
            with pytest.raises(AssistantAccessError):
                self.guest_runtime.invoke("list_sources", {}, call_id="late")
        else:
            case.ws.add_member(case.key, case.guest, case.owner)
            self.permit = authorize_matter(case.peer, case.key, case.guest)
        self.member = not self.member

    @precondition(_active)
    @rule()
    def membership_change(self):
        self._change_member()
        self._event("grant" if self.member else "revoke")

    @precondition(_active)
    @rule()
    def model_approval(self):
        case = self.case
        with pytest.raises((KeyError, WorkspaceProblem)):
            case.peer.set_model_grant(case.key, DESTINATION, case.guest, approved=not self.approved)
        assert case.ws.model_grant_allows(case.key, DESTINATION) is self.approved
        case.ws.set_model_grant(case.key, DESTINATION, case.owner, approved=not self.approved)
        self.approved = not self.approved
        self._event("approve" if self.approved else "withdraw")

    @precondition(_active)
    @rule(left=CREDITS, right=CREDITS)
    def concurrent_uploads(self, left, right):
        barrier = Barrier(2, timeout=30)
        number = len(self.documents) + 1

        def load(seq, amount):
            barrier.wait()
            return self.case.upload(seq, amount, label=seq + 10)

        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(load, seq, value) for seq, value in enumerate((left, right), number)]
            for seq, (future, value) in enumerate(zip(futures, (left, right), strict=True), number):
                self._remember(future.result(timeout=45), seq, value, seq + 10)
        self._event("concurrent_upload", left, right)

    @precondition(_active)
    @rule(which=POSITIONS, amount=CREDITS)
    def supplement(self, which, amount):
        prior = self._choose(which)
        label = self.documents[prior].label
        current = self._insert(amount, label)
        self.deltas.append((prior, current))
        self._event("supplement", which, amount)

    @precondition(_active)
    @rule(which=POSITIONS, role=st.sampled_from(ROLES))
    def designate(self, which, role):
        case = self.case
        key = self._choose(which)
        token = case.store.action_token(case.store.get(key))
        earlier = self.documents[key]
        revision = earlier.revision
        saved = case.roles.update(case.key, case.owner, token, expected_revision=revision,
                                  source_role=role, request_id="synthetic-role")
        if earlier.role != role:
            with pytest.raises(SourceRoleConflict):
                case.roles.update(case.key, case.owner, token, expected_revision=revision,
                                  source_role=earlier.role, request_id="synthetic-stale-role")
            earlier.role = role
            earlier.revision += 1
        assert saved["revision"] == earlier.revision
        self._event("role", which, role)

    @precondition(_active)
    @rule(index=POSITIONS)
    def human_edit(self, index):
        case = self.case
        actor = case.guest if self.member and index % 2 else case.owner
        earlier = case.peer.notebook_item(case.key, actor, self.note.item_id)
        self.body = f"Human review {index} at revision {len(self.events)}"
        self.note = case.edit(case.ws, earlier, self.body, actor=actor)
        with pytest.raises(WorkspaceProblem, match="changed"):
            case.edit(case.peer, earlier, "Superseded observation")
        assert self.note.updated_at != earlier.updated_at
        self._event("review", index)

    @precondition(_active)
    @rule(role=st.sampled_from(ROLES), scope=st.booleans())
    def search(self, role, scope):
        case = self.case
        query = f'role:{role} AND ("{MARKER} register" OR absent)'
        if scope and not self.member:
            with pytest.raises(PermissionError):
                case.search(query, actor=case.guest)
        else:
            result = case.search(query, actor=case.guest if scope else case.owner)
            expected = {key for key, doc in self.documents.items() if doc.role == role}
            assert result.total == len(expected) and {hit.document_id for hit in result.items} == expected
        self._event("search", role, scope)

    @precondition(_active)
    @rule(which=POSITIONS, fault=st.sampled_from(("", "number", "version", "location")))
    def question(self, which, fault):
        case = self.case
        key = self._choose(which)
        actor = case.guest if self.member else case.owner
        result = ask(case, case.store.get(key), self.documents[key].amount, actor, fault=fault)
        if result:
            self.answer = key, result, result["root_sha256"]
        self._event("reject_" + fault if fault else "proof", which)

    @precondition(_active)
    @rule(which=POSITIONS)
    def disclose(self, which):
        case = self.case
        key = self._choose(which)
        if not self.member:
            with pytest.raises(PermissionError):
                selective(case, key, case.guest)
        self.opening = selective(case, key, case.guest if self.member else case.owner)
        self._event("disclose", which)

    @precondition(lambda self: _active(self) and self.copy is None)
    @rule()
    def transfer(self):
        self.copy = self.case.transfer(), sorted(d.digest for d in self.documents.values())
        self._event("transfer")

    @precondition(lambda self: _active(self) and len(self.events) >= 6)
    @rule()
    def explicit_purge(self):
        self.case.purge()
        self.purged = True
        self.member = self.approved = False
        self._event("purge")

    @rule()
    def cross_matter(self):
        case = self.case
        with pytest.raises(PermissionError):
            authorize_matter(case.peer, case.other.matter_id, case.owner)
        with pytest.raises(PermissionError):
            require_scope(case.owner_scope, case.ws, case.other.matter_id, case.owner)
        if not self.purged:
            with pytest.raises(PermissionError):
                case.bench.exact_search(case.other, MARKER, authorize=lambda: False)
        else:
            with pytest.raises(AssistantAccessError):
                self.guest_runtime.invoke("list_sources", {}, call_id="after-purge")
        self._event("foreign")

    def _authority(self):
        case = self.case
        assert self.guest_backend.authorize(case.key, case.guest) is self.member
        assert not self.guest_backend.authorize(case.key, case.owner)
        for actor, allowed in ((case.owner, not self.purged), (case.guest, self.member)):
            if allowed:
                assert case.peer.get_matter_by_id(case.key, actor).matter_id == case.key
            else:
                with pytest.raises(PermissionError):
                    authorize_matter(case.peer, case.key, actor)
        assert case.peer.get_matter_by_id(case.other.matter_id, case.guest).matter_id == case.other.matter_id
        with matter_unit_of_work(case.other_scope, case.ws, case.other.matter_id, case.guest) as protected:
            assert protected is case.ws.connection and protected.in_transaction
            with pytest.raises(RuntimeError):
                authorize_matter(case.peer, case.other.matter_id, case.guest)
        assert not case.ws.connection.in_transaction and not case.peer.connection.in_transaction
        with pytest.raises(PermissionError):
            require_scope(case.owner_scope, case.peer, case.key, case.owner)
        if self.purged:
            with pytest.raises(PermissionError):
                require_scope(case.owner_scope, case.ws, case.key, case.owner)
            with pytest.raises(PermissionError):
                case.search()
        else:
            assert require_scope(case.owner_scope, case.ws, case.key, case.owner).matter_id == case.key
            result = case.search()
            assert result.total == result.eligible == result.population == len(self.documents)
            assert not result.gaps
            assert {hit.document_id: hit.source_version for hit in result.items} == {
                key: d.version for key, d in self.documents.items()}

    def _local(self):
        case = self.case
        assert not case.attempts
        assert case.peer.model_grant_allows(case.key, DESTINATION) is self.approved
        assert not case.peer.model_grant_allows(case.other.matter_id, DESTINATION)
        with generation_matter_scope(case.peer, case.key):
            url = ORIGIN + "/v1/chat/completions"
            if self.approved:
                require_generation_grant(url, MODEL)
            else:
                with pytest.raises(GenerationApprovalRequired):
                    require_generation_grant(url, MODEL)
            for target, model in ((url, "unapproved-model"), (ORIGIN + "/other/v1/chat/completions", MODEL)):
                with pytest.raises(GenerationApprovalRequired):
                    require_generation_grant(target, model)
        user = case.identity.resolve(case.cookie, read_only=True)
        assert user and user.principal_id == case.owner and case.identity.csrf_valid(user, case.signed.csrf_token)
        assert not case.identity.csrf_valid(user, case.visitor.csrf_token)
        request = Request({"type": "http", "headers": [(b"x-remote-user", case.owner.encode())]})
        with pytest.raises(HTTPException) as denied:
            auth_context(request)
        assert denied.value.status_code == 401
        assert not case.identity.resolve(case.owner, read_only=True)

    def _evidence(self):
        case = self.case
        if self.copy:
            snapshot, frozen = self.copy
            assert sorted(d.digest for d in case.bench.source_store(snapshot).documents.values()) == frozen
            assert not self.guest_backend.authorize(snapshot.matter_id, case.guest)
        if self.purged:
            assert not (case.bench.storage.matters / case.key).exists()
            assert case.peer.matter_lifecycle(case.key).state == "deleted"
            _, bundle, root = self.answer
            assert not verify_proof_bundle(bundle, {}, expected_root=root)
            with pytest.raises(KeyError):
                case.peer.source_catalog_for_export(case.key, case.owner)
            with case.peer._lock:
                assert not case.peer._rows(
                    "SELECT document_id FROM workbench_source_catalog WHERE matter_id=?", (case.key,),
                )
            with pytest.raises(KeyError):
                case.peer.notebook_item(case.key, case.owner, self.note.item_id)
            with pytest.raises(AssistantAccessError):
                self.guest_runtime.invoke("list_sources", {}, call_id="purged")
            return
        assert set(case.store.documents) == set(self.documents)
        catalog = {item.document_id: item for item in case.peer.source_catalog_for_export(case.key, case.owner)}
        assert set(catalog) == set(self.documents)
        for key, expected in self.documents.items():
            doc = case.store.get(key)
            assert doc.version_id == expected.version and doc.digest == expected.digest
            assert sha256(case.store.source_path(key, verify_digest=True).read_bytes()).hexdigest() == expected.digest
            role = case.roles.read(case.key, case.owner, case.store.action_token(doc))
            assert role["revision"] == expected.revision and catalog[key].source_role == expected.role
            assert catalog[key].version_id == expected.version
        verify_answer(case, *self.answer)
        if self.opening:
            self.opening.replay(case)
        for old, new in self.deltas:
            prior, current = self.documents[old], self.documents[new]
            assert prior.digest != current.digest and prior.label == current.label
            old_row = dict(label=f"CR{prior.label:04d}", document_id=old, sha256=prior.digest)
            new_row = dict(label=f"CR{current.label:04d}", document_id=new, sha256=current.digest)
            impact = compare_productions([old_row], [new_row], {"answer": [prior.digest], "chapter": ["answer"]})
            assert impact["mutations"] == [{"label": old_row["label"], "before": old_row, "after": new_row}]
            assert impact["stale"] == ["answer", "chapter"]
        current = case.peer.notebook_item(case.key, case.owner, self.note.item_id)
        assert current.body == self.body and current.updated_at == self.note.updated_at
        assert current.status == "needs_review"

    @invariant()
    def check_all(self):
        self._authority()
        self._local()
        self._evidence()
        self.stats.coverage.update(RULES)

    def teardown(self):
        self.case.close()
        if self.events:
            self.stats.finish(self.events)


@contextmanager
def _private_history():
    """Keep Hypothesis's derived source constants out of the checkout."""
    previous = storage_directory(intent_to_write=False).path
    with TemporaryDirectory(prefix="synthetic-histories-") as directory:
        set_hypothesis_home_dir(directory)
        try:
            yield
        finally:
            set_hypothesis_home_dir(previous)


def test_source_constants_are_ephemeral_even_on_failure():
    previous = storage_directory(intent_to_write=False).path
    with pytest.raises(RuntimeError, match="interrupted"), _private_history():
        cached = storage_directory("constants")
        cached.create_if_missing()
        assert cached.path.parent != previous
        (cached.path / "scratch").write_text("synthetic")
        raise RuntimeError("interrupted")
    assert not cached.path.exists() and storage_directory(intent_to_write=False).path == previous


def exercise(*, examples, steps):
    if not 1 <= examples or not 1 <= steps:
        raise ValueError("Use positive schedule and step counts")
    metrics = _Metrics()
    started = perf_counter()
    # Generated examples can repeat a complete history. The stress gate below
    # counts distinct sequences of actual inputs and actions independently.
    budget = examples + examples // 4 if examples >= 5000 else examples
    profile = settings(max_examples=budget, stateful_step_count=steps, deadline=None,
                       database=None, derandomize=True)
    with _private_history():
        run_state_machine_as_test(partial(MatterMachine, metrics), settings=profile)
    result = metrics.report()
    assert result["schedules"] >= examples and result["checkpoints"] >= result["schedules"]
    assert result["checkpoints"] == sum(n * count for n, count in result["lengths"].items())
    assert set(result["rules"]) == set(RULES)
    assert set(result["rules"].values()) == {result["checkpoints"]}
    result["seconds"] = round(perf_counter() - started, 3)
    return result


def test_hypothesis_histories():
    examples = int(os.getenv("OMEGA_FUZZ_EXAMPLES", "10"))
    summary = exercise(examples=examples, steps=16)
    print(json.dumps(summary, sort_keys=True), flush=True)
    if examples >= 5000:
        assert summary["distinct_schedules"] >= 5000
        assert set(summary["actions"]) >= {
            "start", "grant", "revoke", "approve", "withdraw", "concurrent_upload", "role", "review",
            "search", "proof", "reject_version", "reject_location", "reject_number", "supplement",
            "disclose", "transfer", "purge", "foreign",
        }


if __name__ == "__main__":
    test_hypothesis_histories()
