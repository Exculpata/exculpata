"""Real independent writer targets, isolated from the web fixture import tree."""
from pathlib import Path

from case_intelligence.local_accounts import LocalAccountRepository

ACTOR = "synthetic-operator"
PASSWORD = "synthetic-local-password"


def run_writers(workers):
    """Start all contenders before joining and reap children on every exit."""
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=20)
            assert worker.exitcode == 0
    finally:
        for worker in workers:
            if worker.pid is None:
                continue
            if worker.is_alive():
                worker.kill()
            worker.join()
            worker.close()


def _concurrent_change(path, operation, username, barrier, queue):
    repo = LocalAccountRepository(Path(path))
    barrier.wait(timeout=10)
    try:
        if operation == "create":
            repo.create(username, "Generated Reviewer", PASSWORD, actor=ACTOR)
        else:
            repo.set_administrator(username, False, actor=ACTOR)
        queue.put("ok")
    except RuntimeError:
        queue.put("denied")


def _change_accounts(path, operation):
    writer = LocalAccountRepository(Path(path))
    # Do not sleep between replacements or refresh any reader between removal
    # and restoration. The final file has the original size in every case.
    if operation == "password":
        writer.change_password("alice.admin", "synthetic-updated-password", actor=ACTOR)
    elif operation == "disable-enable":
        writer.set_enabled("alice.admin", False, actor=ACTOR)
        writer.set_enabled("alice.admin", True, actor=ACTOR)
    else:
        writer.set_administrator("alice.admin", False, actor=ACTOR)
        writer.set_administrator("alice.admin", True, actor=ACTOR)
