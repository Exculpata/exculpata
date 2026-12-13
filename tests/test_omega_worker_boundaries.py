"""Control the interleaving, including denial and shutdown during handoff."""
from contextlib import closing
import os
import signal
import subprocess
import sys
from threading import Event, Thread

from fastapi.testclient import TestClient
import pytest
from starlette.templating import Jinja2Templates

from case_intelligence.identity import IdentityService
from case_intelligence.report_compilation_jobs import ReportCompilationJobs
from case_intelligence.workspace_store import WorkspaceStore
from tests.fixture_write import fixture_write
from tests.test_browser_acceptance_runner import runner as runner
from tests.test_source_role_workflow import ACTOR, application


def test_idle_report_claim_never_reserves_the_checkpoint_writer(tmp_path):
    with closing(WorkspaceStore(tmp_path / "queue.sqlite")) as workspace:
        statements = []
        with fixture_write(workspace) as db:
            db.set_trace_callback(statements.append)
            try:
                assert ReportCompilationJobs(workspace).claim("idle-worker") is None
            finally:
                db.set_trace_callback(None)
        assert any("workbench_report_compilation_job" in sql for sql in statements)
        assert not [sql for sql in statements if sql.startswith(("BEGIN IMMEDIATE", "UPDATE"))]


@pytest.mark.parametrize("surface", ["context", "notebook"])
def test_changed_matter_binding_denies_and_audits_once(tmp_path, monkeypatch, surface):
    with TestClient(application(tmp_path)) as client:
        bench = client.app.state.workbench
        admitted = bench.create_matter("First synthetic matter", "", ACTOR)
        replacement = bench.create_matter("Second synthetic matter", "", ACTOR)
        render = Jinja2Templates.TemplateResponse
        observed = []

        def change_binding(self, *args, **kwargs):
            response = render(self, *args, **kwargs)
            if kwargs.get("name") == f"workbench_{surface}.html":
                observed.append(response.body)
                monkeypatch.setattr(bench, "matter", lambda *_args, **_kwargs: replacement)
            return response

        monkeypatch.setattr(Jinja2Templates, "TemplateResponse", change_binding)
        rejected = client.get(f"/matters/{admitted.slug}/{surface}")
        assert len(observed) == 1 and observed[0]
        assert rejected.status_code == 404 and rejected.headers["cache-control"] == "no-store"
        assert "First synthetic matter" not in rejected.text and "Second synthetic matter" not in rejected.text
        assert [(e.actor_principal_id, e.outcome) for e in bench.workspace.audit_events()
                if e.action == "matter.access"] == [(ACTOR, "denied")]


def test_demoted_reader_is_audited_while_an_unrelated_writer_is_running(tmp_path, monkeypatch):
    from tests import test_matter_knowledge_workflow as workflow

    resolve = IdentityService.resolve
    append = WorkspaceStore.append_audit_event
    entered, auditing = Event(), Event()
    writers = []

    def write(store):
        with ReportCompilationJobs(store)._transaction():
            entered.set()
            auditing.wait(3)

    def overlapping_writer(self, *args, **kwargs):
        context = resolve(self, *args, **kwargs)
        if (kwargs.get("read_only") and self.auth_mode == "local"
                and (context is None or not context.is_administrator) and not writers):
            worker = Thread(target=write, args=(self.store,))
            writers.append(worker)
            worker.start()
            assert entered.wait(3)
        return context

    def signal_denial(self, **fields):
        if fields["action"] == "matter.access" and fields["outcome"] == "denied":
            auditing.set()
        return append(self, **fields)

    monkeypatch.setattr(IdentityService, "resolve", overlapping_writer)
    monkeypatch.setattr(WorkspaceStore, "append_audit_event", signal_denial)
    try:
        workflow.test_notebook_rechecks_live_local_authority_after_render(
            tmp_path, monkeypatch, "demote", False, "context")
        assert entered.is_set() and auditing.is_set()
    finally:
        auditing.set()
        for worker in writers:
            worker.join(5)
            assert not worker.is_alive()


@pytest.mark.parametrize("stage", ["spawn", "reap"])
def test_signal_cannot_strand_a_child_between_spawn_and_reap(stage, runner, tmp_path, monkeypatch):
    processes = []
    spawn, kill_group = subprocess.Popen, os.killpg
    delivered = []

    def interrupt_once():
        if not delivered:
            delivered.append(True)
            signal.raise_signal(signal.SIGTERM)

    def launch(*args, **kwargs):
        child = spawn(*args, **kwargs)
        processes.append(child)
        if stage == "spawn":
            interrupt_once()
        return child

    def send(group, signum):
        if stage == "reap":
            interrupt_once()
        kill_group(group, signum)

    monkeypatch.setattr(runner.subprocess, "Popen", launch)
    monkeypatch.setattr(runner.os, "killpg", send)
    previous = signal.signal(signal.SIGTERM, runner.interrupted)
    try:
        with pytest.raises(InterruptedError):
            runner.run_process([sys.executable, "-c", "import time; time.sleep(60)"],
                               tmp_path / "log", dict(os.environ), 0.25)
        assert delivered and len(processes) == 1
        assert processes[0].returncode in {-signal.SIGTERM, -signal.SIGKILL}
        assert signal.getsignal(signal.SIGTERM) is runner.interrupted
    finally:
        signal.signal(signal.SIGTERM, previous)
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=3)
