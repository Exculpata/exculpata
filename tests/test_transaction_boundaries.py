"""Catch split transaction owners dynamically and in protected Python blocks."""
from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from case_intelligence.matter_authority import authorize_matter, matter_unit_of_work
from case_intelligence.workspace_store import WorkspaceStore


def test_locked_repository_statements_have_one_transaction_owner():
    from tests.architecture_contract import transaction_diagnostics

    package = Path(__file__).parents[1] / "src" / "case_intelligence"
    failures = []
    for path in sorted(package.rglob("*.py")):
        failures.extend(transaction_diagnostics(path.read_text(), path.name))
    assert not failures, failures


@pytest.mark.parametrize("op", [
    "open_db(path)", "sql.connect(path)", "Store(path)", "sqlite3.Connection(path)",
    "getattr(sql, 'connect')(path)", "opener(path)", "open_workspace(path)",
])
def test_split_or_opaque_connection_factory_is_rejected(op):
    from tests.architecture_contract import transaction_diagnostics

    source = f"""
import sqlite3 as sql
from sqlite3 import connect as open_db
from case_intelligence.workspace_store import WorkspaceStore as Store
opener = sql.connect
def open_workspace(path):
    return Store(path)
def mutate(workspace, path):
    with workspace._lock, workspace.connection:
        return {op}
"""
    assert transaction_diagnostics(source, "synthetic.py")


def test_repository_cannot_commit_the_callers_write_or_split_the_transaction(tmp_path):
    with closing(WorkspaceStore(tmp_path / "control.sqlite")) as workspace:
        actor = workspace.upsert_principal("preview", "p", "Reviewer", "p")
        matter = workspace.create_matter("Crestline", "", actor.principal_id)
        scope = authorize_matter(workspace, matter.matter_id, matter.owner_id)
        with matter_unit_of_work(scope, workspace, matter.matter_id, matter.owner_id) as db:
            with pytest.raises(sqlite3.DatabaseError):
                # fixture-write: Deliberately ask SQLite to commit inside the protected unit to exercise its authorizer.
                db.commit()
            assert db.in_transaction
            with pytest.raises(RuntimeError, match="transaction"):
                with matter_unit_of_work(scope, workspace, matter.matter_id, matter.owner_id):
                    pytest.fail("a second transaction owner was admitted")
        assert not db.in_transaction
        assert workspace.get_matter_by_id(matter.matter_id, matter.owner_id) == matter


def test_already_open_repository_cannot_bypass_a_protected_connection(tmp_path):
    path = tmp_path / "control.sqlite"
    with closing(WorkspaceStore(path)) as first, closing(WorkspaceStore(path)) as second:
        actor = first.upsert_principal("preview", "p", "Reviewer", "p")
        matter = first.create_matter("Crestline", "", actor.principal_id)
        scope = authorize_matter(first, matter.matter_id, matter.owner_id)
        with matter_unit_of_work(scope, first, matter.matter_id, matter.owner_id):
            assert first.get_matter_by_id(matter.matter_id, matter.owner_id) == matter
            with pytest.raises(RuntimeError, match="transaction"):
                second.get_matter_by_id(matter.matter_id, matter.owner_id)
        assert second.get_matter_by_id(matter.matter_id, matter.owner_id) == matter
