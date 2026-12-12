"""Bounded, restartable review on the Case Assistant's read-only runtime."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
from threading import BoundedSemaphore, Event, Lock
from time import monotonic

from .case_assistant import CaseAssistant
from .case_assistant_tools import MatterToolRuntime, AssistantToolError
from .matter_authority import authorize_matter, matter_unit_of_work
from .production_delta import run_agenda
from .trial_dossier import agenda_for, commitment
from .workbench_assistant import WorkbenchToolBackend


class _Interrupted(Exception):
    pass


@dataclass
class _Run:
    backend: WorkbenchToolBackend
    mid: str
    generation: int
    basis: str
    jobs: list
    saved: dict
    budget: int


def _row(connection, mid, actor):
    return connection.execute(
        "SELECT state,generation,fingerprint,checkpoint,updated_at FROM workbench_review_sweep "
        "WHERE matter_id=? AND actor_id=?", (mid, actor)).fetchone()


class ReviewSweep:
    def __init__(self, bench):
        self.bench = bench
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="review-sweep")
        self.stop = Event()
        self.slots = BoundedSemaphore(4)
        self.lock = Lock()
        self.running = set()

    def close(self):
        self.stop.set()
        self.pool.shutdown(wait=True)

    def status(self, mid, actor, basis):
        unit = self.bench.workspace.entity_repository()
        with unit.reading(mid, actor):
            record = _row(unit.connection, mid, actor)
        if not record:
            return dict(state="idle", generation=0, proposals=[])
        current = record["fingerprint"] == basis
        state = record["state"] if current else "stale"
        generation = record["generation"]
        with self.lock:
            if state == "running" and (mid, actor, generation) not in self.running:
                state = "interrupted"
        return dict(state=state, generation=generation, updated_at=record["updated_at"],
                    proposals=json.loads(record["checkpoint"]).get("proposals", []) if current else [])

    def submit(self, mid, actor, action, expected, budget):
        if action not in {"start", "resume", "cancel"} or not 1 <= budget <= 1000:
            raise ValueError("Invalid review action or step budget.")
        ws = self.bench.workspace
        scope = authorize_matter(ws, mid, actor)
        backend = WorkbenchToolBackend(self.bench, actor)
        basis, _, jobs = agenda_for(backend, mid)
        execute = action != "cancel"
        if execute and not self.slots.acquire(blocking=False):
            raise ValueError("Review queue busy.")
        pending = None
        try:
            with matter_unit_of_work(scope, ws, mid, actor) as db:
                row = _row(db, mid, actor)
                if expected != (row["generation"] if row else 0):
                    raise ValueError("The review was updated. Refresh the dossier.")
                if not execute:
                    if not row or row["state"] not in {"running", "paused"}:
                        raise ValueError("The review is no longer running.")
                    db.execute("UPDATE workbench_review_sweep SET generation=generation+1,state='cancelled',"
                               "updated_at=? WHERE matter_id=? AND actor_id=?", (ws._now(), mid, actor))
                    return
                saved = {}
                if action == "resume":
                    if not row or row["fingerprint"] != basis or row["state"] not in {"running", "paused", "failed"}:
                        raise ValueError("The review cannot resume. Check the current selection.")
                    saved = json.loads(row["checkpoint"])
                db.execute("INSERT INTO workbench_review_sweep "
                           "(matter_id,actor_id,generation,state,fingerprint,checkpoint,updated_at) "
                           "VALUES (?,?,?,'running',?,?,?) ON CONFLICT(matter_id,actor_id) DO UPDATE SET "
                           "generation=excluded.generation,state=excluded.state,fingerprint=excluded.fingerprint,"
                           "checkpoint=excluded.checkpoint,updated_at=excluded.updated_at",
                           (mid, actor, expected + 1, basis, json.dumps(saved), ws._now()))
            pending = (mid, actor, expected + 1)
            with self.lock:
                self.running.add(pending)
            self.pool.submit(self._run, _Run(backend, mid, expected+1, basis, jobs, saved, budget))
        except BaseException:
            if pending is not None:
                with self.lock:
                    self.running.discard(pending)
            if execute:
                self.slots.release()
            raise

    def _run(self, run):
        ws, mid, actor = self.bench.workspace, run.mid, run.backend.actor_id
        lease = None
        scope = None
        try:
            scope = authorize_matter(ws, mid, actor)
            lease = self.bench.begin_matter_response(ws.get_matter_by_id(mid, actor))
            deadline = monotonic() + 8 * 3600
            runtime = MatterToolRuntime(mid, actor, run.backend, max_calls=run.budget)
            keys = [commitment([i, job]) for i, job in enumerate(run.jobs)]
            jobs = dict(zip(keys, run.jobs, strict=True))

            def check():
                if self.stop.is_set():
                    raise _Interrupted
                unit = ws.entity_repository()
                with unit.reading(mid, actor):
                    row = _row(unit.connection, mid, actor)
                    if not row or row["generation"] != run.generation or row["state"] != "running":
                        raise _Interrupted
                if monotonic() >= deadline:
                    raise TimeoutError
                return False

            def save(data):
                check()
                if agenda_for(run.backend, mid)[0] != run.basis:
                    raise ValueError("Review inputs changed.")
                encoded = json.dumps(data, allow_nan=False, separators=(",", ":"))
                if len(encoded) > 8 * 1024**2:
                    raise ValueError("Checkpoint size budget reached.")
                with matter_unit_of_work(scope, ws, mid, actor) as db:
                    cursor = db.execute("UPDATE workbench_review_sweep SET state=?,checkpoint=?,updated_at=? "
                                        "WHERE matter_id=? AND actor_id=? AND generation=? AND state='running'",
                                        (data["state"], encoded, ws._now(), mid, actor, run.generation))
                    if cursor.rowcount != 1:
                        raise _Interrupted

            def visit(key):
                name, args = jobs[key]
                try:
                    return CaseAssistant.review_step(runtime, name, args)
                except AssistantToolError as exc:
                    return dict(tool=name, gaps=[str(exc)], observations={}, source_refs=[])

            run_agenda(keys, run.saved, visit, save, budget=run.budget, cancelled=check)
        except (_Interrupted, KeyError, PermissionError):
            return
        except Exception:
            # Leave the last complete checkpoint intact. A superseded worker cannot record failure.
            try:
                if scope is not None:
                    with matter_unit_of_work(scope, ws, mid, actor) as db:
                        db.execute("UPDATE workbench_review_sweep SET state='failed',updated_at=? WHERE matter_id=? "
                                   "AND actor_id=? AND generation=? AND state='running'",
                                   (ws._now(), mid, actor, run.generation))
            except (KeyError, PermissionError, RuntimeError):
                return
        finally:
            if lease is not None:
                self.bench.finish_matter_response(mid, lease)
            with self.lock:
                self.running.discard((mid, actor, run.generation))
            self.slots.release()
