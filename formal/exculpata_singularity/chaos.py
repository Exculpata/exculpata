"""Opt-in fault injection against a disposable, synthetic workbench."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime
from email.message import EmailMessage
from hashlib import sha256
from io import BytesIO
import json
import multiprocessing
import os
from pathlib import Path
from random import Random
import signal
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event

from .refinement import INITIAL, canonical, tla_sequence

OWNER, PEER = "synthetic-issuer", "synthetic-peer"
DECISIONS = {"": 0, "include": 1, "exclude": 2}


def require(condition, why):
    if not condition:
        raise RuntimeError(why)


@contextmanager
def hook(method, on_call):
    """Watch one code object on this thread. Never record frame locals or arguments."""
    previous = sys.getprofile()
    target = method.__code__
    seen = False

    def profile(frame, event, value):
        nonlocal seen
        if previous is not None:
            previous(frame, event, value)
        if not seen and event == "call" and frame.f_code is target:
            seen = True
            on_call()

    sys.setprofile(profile)
    try:
        yield
        require(seen, "Expected application boundary was never called.")
    finally:
        sys.setprofile(previous)


def _interrupted(path, run, doc, inside):
    from case_intelligence.review_decision_repository import ReviewDecisionRepository
    from case_intelligence.workspace_store import WorkspaceStore

    with closing(WorkspaceStore(path)) as worker:
        def pause():
            require(worker.connection.in_transaction, "Worker was outside a transaction.")
            inside.set()
            Event().wait(45)
            raise TimeoutError("Expected parent interruption.")

        # _event follows both the decision and progress writes, before commit.
        with hook(ReviewDecisionRepository._event, pause):
            worker.record_review_decision(run, doc, decision="excluded",
                                          rationale="Interrupted", expected_attempt=1)


def _crash(path, run, doc):
    ctx = multiprocessing.get_context("spawn")
    inside = ctx.Event()
    child = ctx.Process(target=_interrupted, args=(path, run, doc, inside))
    child.start()
    try:
        require(inside.wait(30), "Worker never reached both uncommitted writes.")
    finally:
        if child.is_alive():
            child.kill()
        child.join(10)
    require(child.exitcode == -signal.SIGKILL, "Worker survived the injected crash.")
    child.close()


def _edit_race(store, peer, key, original, rng):
    from case_intelligence.store_records import ReviewDecisionConflict

    # Guarantee contention without relying on scheduling delays. The winner
    # holds BEGIN IMMEDIATE when the second submitted form enters the method.
    barrier = Barrier(2)
    held, contending = Event(), Event()
    writers = [(store, OWNER, "include"), (peer, PEER, "exclude")]
    rng.shuffle(writers)

    def submit(slot):
        writer, actor, choice = writers[slot]
        barrier.wait(10)

        def sync():
            if slot == 0:
                require(writer.connection.in_transaction, "Write lock absent.")
                held.set()
                require(contending.wait(10), "Contending editor did not start.")
            else:
                contending.set()

        watched = writer._review_decision_time if slot == 0 else writer.adjudicate_review_decision
        if slot:
            require(held.wait(10), "First editor did not acquire a write lock.")
        with hook(watched, sync):
            try:
                return writer.adjudicate_review_decision(
                    key[0], actor, *key[2:], human_decision=choice,
                    note="Synthetic review", expected_updated_at=original.updated_at,
                )
            except ReviewDecisionConflict:
                return None

    with ThreadPoolExecutor(2) as pool:
        wins, loses = [pool.submit(submit, slot) for slot in range(2)]
        result = wins.result(timeout=25)
        require(result is not None and loses.result(timeout=25) is None,
                "Two editors did not yield one winner and one stale form.")
    require(result.human_decision == writers[0][2] and result.updated_at != original.updated_at,
            "Wrong revision accepted.")
    return result


def _arrival():
    from tests.singularity_media import archive

    letter = EmailMessage()
    letter["Subject"] = "Synthetic arrival"
    letter.set_content("CrestlineReviewReceipt records an initial arrival.")
    child = b"Initial receipt for a red van."
    nested = archive({"record.txt": child})
    letter.add_attachment(nested, maintype="application", subtype="zip", filename="folder.zip")
    letter.set_boundary("synthetic-review-boundary")
    return letter.as_bytes(), nested, child


def _nested(source, doc):
    from case_intelligence.discovery_forensics import inspect_document, materialize_child

    report = inspect_document(source, doc)
    rows = {row["name"]: row for row in report["children"]}
    receipt = rows["record.txt"]
    reopened, payload = materialize_child(source, doc, receipt["occurrence"])
    raw, nested, child = _arrival()
    return (receipt["sha256"] == sha256(child).hexdigest() and reopened == receipt
            and receipt["parent_sha256"] == sha256(nested).hexdigest()
            and rows["folder.zip"]["parent_sha256"] == report["sha256"] == sha256(raw).hexdigest()
            and receipt["status"] == "admitted" and payload == child)


def _disclose(originals, source, saved):
    from case_intelligence.proof_bundle import merkle_evidence, disclose_evidence, verify_disclosure

    rows = [
        dict(kind="original", id=doc.document_id, sha256=doc.digest, version=doc.version_id,
             path=f"originals/{doc.document_id}", media_type=doc.media_type)
        for doc, _ in originals
    ]
    doc, raw = originals[-1]
    private = dict(kind="private", id="review", sha256=sha256(saved.human_note.encode()).hexdigest())
    full = merkle_evidence([*rows, private])
    proof = disclose_evidence(full, [doc.document_id])
    files = {doc.document_id: source.source_path(doc.document_id, verify_digest=True)}
    trusted = full["root_sha256"]
    verified = verify_disclosure(proof, files, expected_root=trusted)
    require(not verify_disclosure(proof, {doc.document_id: raw + b"x"}, expected_root=trusted),
            "Changed original accepted.")
    return dict(proof=len(rows), exposed=bool(verified), checked=bool(verified),
                cited=proof["records"] == rows[-1:],
                private=private["sha256"] in json.dumps(proof)
                or any(d.document_id in json.dumps(proof) for d, _ in originals[:-1]))


def _restore(bench, matter, originals, saved):
    from zipfile import ZipFile
    from case_intelligence.portable_matter import open_matter
    from case_intelligence.portable_restore import export_matter, restore_matter

    phrase = "Synthetic handoff for trace verification."
    sealed = export_matter(bench, matter.matter_id, OWNER, phrase)
    with ZipFile(BytesIO(open_matter(sealed, phrase))) as archive:
        entry, = archive.read("records/workbench_review_decision.jsonl").splitlines()
        review = json.loads(entry)
        require(review["human_decision"] == saved.human_decision and review["human_note"] == saved.human_note,
                "Reviewer history missing from the authenticated snapshot.")
    with TemporaryDirectory() as root, closing(_bench(Path(root))) as destination:
        ws = destination.workspace
        for actor in (OWNER, PEER):
            ws.upsert_principal("test", actor, actor, actor, preferred_principal_id=actor)
        try:
            restore_matter(destination, OWNER, sealed[:-1] + bytes([sealed[-1] ^ 1]), phrase)
        except ValueError:
            rejected = not ws.list_matters(OWNER)
        else:
            rejected = False
        imported = restore_matter(destination, OWNER, sealed, phrase)
        require(imported.matter_id != matter.matter_id and not ws.list_matters(PEER),
                "Import reused an old matter or inherited peer access.")
        store = destination.source_store(imported)
        actual = sorted(sha256(store.source_path(d.document_id, verify_digest=True).read_bytes()).hexdigest()
                        for d in store.documents.values())
        return dict(restored=actual == sorted(d.digest for d, _ in originals), authenticated=rejected)


def _supplement(source, originals):
    from case_intelligence.production_delta import compare_productions

    before = originals[0][0]
    raw = b"Supplemental receipt for a blue van.\n"
    doc, _ = source.store_stream("supplement.txt", "text/plain", BytesIO(raw))
    require(doc.state == "ready" and doc.digest == sha256(raw).hexdigest(), "Supplement failed.")
    originals.append((doc, raw))
    rows = [dict(production=i, label="CH0001", document_id=item.document_id,
                 sha256=item.digest, name=item.display_name)
            for i, (item, _) in enumerate(originals, 1)]
    impact = compare_productions(rows[:1], rows[1:], {"opening": [before.digest]})
    return dict(delta=bool(impact["mutations"]), proof=0 if "opening" in impact["stale"] else 1)


def _revocation(store, peer, matter, observe, during):
    from case_intelligence.matter_authority import authorize_matter, require_scope

    scope = authorize_matter(peer, matter.matter_id, PEER)
    waiting, release = Event(), Event()

    def delayed():
        def pause():
            waiting.set()
            require(release.wait(20), "Delayed export held too long.")

        with hook(peer._authorize_export_read, pause):
            try:
                peer.source_catalog_for_export(matter.matter_id, PEER)
            except KeyError:
                return False
            return True

    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(delayed)
        try:
            require(waiting.wait(10), "Export never reached its authorization boundary.")
            store.revoke_member(matter.matter_id, PEER, OWNER)
            try:
                require_scope(scope, peer, matter.matter_id, PEER)
            except PermissionError:
                exposed = False
            else:
                exposed = True
            observe("Revoke", exposed=exposed)
            if during is not None:
                during()
        finally:
            release.set()
        observe("DeniedRead", exposed=future.result(timeout=10))


def _purge(bench, peer, matter, rows):
    from case_intelligence.matter_authority import authorize_matter, require_scope

    # A second connection already holds an owner capability as exit starts.
    scope = authorize_matter(peer, matter.matter_id, OWNER)
    waiting, release = Event(), Event()

    def stale_owner():
        def pause():
            waiting.set()
            require(release.wait(45), "Purge did not finish.")

        with hook(peer.get_matter_by_id, pause):
            try:
                require_scope(scope, peer, matter.matter_id, OWNER)
            except PermissionError:
                return True
            return False

    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(stale_owner)
        try:
            require(waiting.wait(10), "Owner did not reach the read boundary.")
            _explicit_exit(bench, matter, rows)
        finally:
            release.set()
        require(result.result(timeout=10), "Stale capability survived deletion.")


def _explicit_exit(bench, matter, rows):
    from case_intelligence.store_records import WorkspaceProblem
    from tests.case_lifecycle_helpers import lifecycle_session

    store = bench.workspace
    session = lifecycle_session(store, OWNER)
    request = dict(session_id=session.session_id, mode="delete_without_export")
    current = store.case_lifecycle.begin_exit(matter.slug, OWNER, **request)
    rows.append(dict(action="Exit", state=dict(rows[-1]["state"], exposed=False,
                                              exiting=current.state == "closing")))
    try:
        store.case_lifecycle.issue_confirmation(matter.slug, OWNER, **request)
    except WorkspaceProblem as exc:
        require("seven-day" in str(exc), "Unexpected early confirmation refusal.")
    else:
        raise RuntimeError("Immediate confirmation allowed.")
    # Advance only this disposable store's synthetic clock to eligibility.
    eligible = datetime.fromisoformat(current.eligible_after.replace("Z", "+00:00"))
    store._clock = lambda: eligible
    nonce = store.case_lifecycle.issue_confirmation(matter.slug, OWNER, **request)
    _, ticket = bench.begin_matter_purge(
        matter.slug, OWNER, matter.display_name, token=nonce.token,
        no_backup_acknowledged=True, **request,
    )
    rows.append(dict(action="Confirm", state=dict(rows[-1]["state"],
                                                  confirmed=ticket.state == "purging")))
    result = bench.execute_matter_purge(matter, ticket)
    require(not (bench.storage.matters / matter.matter_id / "sources").exists(),
            "Original tree survived exit.")
    require(not (bench.storage.purging / ticket.purge_id).exists(), "Quarantine survived exit.")
    require(not store.list_matters(PEER) and not store.list_matters(OWNER),
            "Matter visible after purge.")
    rows.append(dict(action="Purge", state=dict(INITIAL, member=False, sources=0, attempt=0,
                                               purged=result.state == "deleted",
                                               exiting=True, confirmed=True)))


def _schedule(bench, peer, seed):
    from case_intelligence.store_records import WorkspaceProblem

    rng = Random(seed)
    store = bench.workspace
    bench.full_review.close()
    for actor in (OWNER, PEER):
        store.upsert_principal("test", actor, actor, actor, preferred_principal_id=actor)
    matter = bench.create_matter("Generated supplement", "", OWNER)
    store.add_member(matter.matter_id, PEER, OWNER)
    source = bench.source_store(matter)
    raw, _, _ = _arrival()
    doc, _ = source.store_stream("receipt.eml", "message/rfc822", BytesIO(raw))
    require(doc.state == "ready" and doc.digest == sha256(raw).hexdigest(), "Intake failed.")
    bench.index_document(matter, doc.document_id)
    citation, = bench.search(matter, "CrestlineReviewReceipt")
    require(citation.source_version_id == doc.version_id, "Missing original version.")
    originals = [(doc, raw)]
    _, version = store.create_review_criterion(
        matter.matter_id, OWNER, title="Synthetic review", instructions="Find the receipt.",
    )
    run = store.queue_review_run(matter.matter_id, OWNER, version.criterion_version_id, run_kind="full")
    first = store.claim_review_run("synthetic-first")
    require(first.run_id == run.run_id and first.attempts == 1, "First lease missing.")
    key = matter.matter_id, OWNER, run.run_id, doc.document_id
    rows = []

    def observe(action, **details):
        # Observe committed records, independently from worker return values.
        item = store.review_decision(*key)
        job = store.review_run(*key[:3])
        inventory = store.source_catalog_for_export(matter.matter_id, OWNER)
        try:
            store.membership(matter.matter_id, PEER)
            member = True
        except KeyError:
            member = False
        current = dict(rows[-1]["state"] if rows else INITIAL, **details)
        current.update(sources=len(inventory), member=member, attempt=job.attempts,
                       written=item.machine_decision != "pending", progress=job.reviewed_count,
                       revision=int(bool(item.reviewed_at)), human=DECISIONS[item.human_decision])
        rows.append(dict(action=action, state=current))

    def supplement():
        observe("Supplement", **_supplement(source, originals))

    observe("Start")
    _crash(store.path, run.run_id, doc.document_id)
    observe("Crash", crashed=True)
    require(store.recover_running_review_runs() == 1, "Lost interrupted worker.")
    second = store.claim_review_run("synthetic-recovered")
    observe("Resume", crashed=False, recovered=second.run_id == run.run_id)
    from case_intelligence.workflow_jobs import ReviewDecisionResult
    bench._record_review_decision(
        second, store.next_review_decision(run.run_id),
        ReviewDecisionResult("included", "Receipt", [bench._workflow_citation_payload(citation)]),
    )
    require(store.review_decision(*key).citations[0]["excerpt_digest"] == citation.excerpt_digest,
            "Recovery lost the original citation.")
    observe("Record")
    saved = _edit_race(store, peer, key, store.review_decision(*key), rng)
    observe("Edit", lastHuman=DECISIONS[saved.human_decision])
    observe("StaleEditor")
    try:
        store.record_review_decision(
            run.run_id, doc.document_id, decision="excluded", rationale="Late worker",
            expected_attempt=first.attempts,
        )
    except WorkspaceProblem as exc:
        require("attempt" in str(exc), "Unexpected reason for rejecting worker.")
    else:
        raise RuntimeError("Expired worker lease accepted.")
    observe("LateWorker")
    bench._finish_review_run(second)
    require(store.review_decision(*key) == saved, "Reviewed work changed during worker recovery.")

    def open_inventory():
        observe("Open", exposed=bool(peer.source_catalog_for_export(matter.matter_id, PEER)))

    def disclose():
        peer.membership(matter.matter_id, PEER)
        observe("Disclose", **_disclose(originals, source, saved))

    def restore():
        observe("Restore", **_restore(bench, matter, originals, saved))

    def child():
        observe("Child", child=_nested(source, doc))

    overlap = rng.choice((True, False))
    tasks = [open_inventory, disclose, restore, child]
    if not overlap:
        tasks.append(supplement)
    rng.shuffle(tasks)
    for task in tasks:
        task()
    _revocation(store, peer, matter, observe, supplement if overlap else None)
    require(store.review_decision(*key) == saved, "Supplement silently changed reviewed work.")
    _purge(bench, peer, matter, rows)
    return rows


def _bench(root):
    from case_intelligence.generation import UnavailableGenerator
    from case_intelligence.managed_storage import StoragePolicy
    from case_intelligence.workbench import CaseIntelligenceWorkbench
    from tests.test_review_tools import CleanScanner

    if os.environ.get("CASE_INTELLIGENCE_MANAGED_STORAGE_ROOT"):
        raise RuntimeError("Run the synthetic experiment without an external storage root.")
    return CaseIntelligenceWorkbench(
        root, generator=UnavailableGenerator(), learned_retrieval=False,
        malware_scanner=CleanScanner(), storage_policy=StoragePolicy(reserve_bytes=0),
    )


def experiment(root, *, seed):
    from case_intelligence.workspace_store import WorkspaceStore

    # A new directory per trial prevents any pre-existing matter from entering the experiment.
    with (TemporaryDirectory(dir=root) as temporary, closing(_bench(Path(temporary))) as bench,
          closing(WorkspaceStore(bench.workspace.path)) as peer):
        return _schedule(bench, peer, seed)


def main(output):
    compiled = []
    receipt = sha256()
    for seed in (59, 70, 74, 83, 89, 96, 100, 107, 109, 142, 208, 524, 601):
        rows = experiment(output, seed=seed)
        raw = canonical(rows)
        path = output / f"observed-{seed}.json"
        with path.open("xb") as handle:
            handle.write(raw)
        receipt.update(raw + b"\n")
        compiled.append(tla_sequence(json.loads(path.read_bytes())))
        print(f"seed={seed} observations={len(rows)} sha256={sha256(raw).hexdigest()}", flush=True)
    require(len(compiled) == len(set(compiled)), "Duplicate observed schedules.")
    with (output / "TraceData.tla").open("x", encoding="ascii") as handle:
        handle.write(
            "---------------- MODULE TraceData ----------------\nTraces == <<\n"
            + ",\n".join(compiled) + "\n>>\n==================================================\n"
        )
    print(f"schedules={len(compiled)} combined_sha256={receipt.hexdigest()}", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
