"""The row, reference and totals of a notebook read share a live grant."""
from contextlib import closing

import pytest

from case_intelligence.workspace_store import WorkspaceStore
from tests.test_notebook_conflicts import _edit, _seed


METHODS = ("notebook_item", "notebook_references", "notebook_page", "all_notebook_items")


def read(store, matter, note, method):
    more = [note.item_id] if method in {"notebook_item", "notebook_references"} else []
    return getattr(store, method)(matter.matter_id, "principal-member", *more)


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("cut", ["authorization", "materialization"])
def test_revocation_after_entry_suppresses_every_projection(tmp_path, monkeypatch, method, cut):
    store, matter, note = _seed(tmp_path)
    with closing(store), closing(WorkspaceStore(tmp_path / "workspace.sqlite")) as concurrent:
        hook = "_authorize_export_read" if cut == "authorization" else (
            "_notebook_reference" if method == "notebook_references" else "_notebook_item")
        original = getattr(store, hook)
        changed = False
        def revoke(*args, **kw):
            nonlocal changed
            result = original(*args, **kw)
            if not changed:
                changed = True
                concurrent.revoke_member(matter.matter_id, "principal-member", "principal-owner")
            return result

        monkeypatch.setattr(store, hook, revoke)
        with pytest.raises(KeyError):
            read(store, matter, note, method)
        assert changed and not store.connection.in_transaction
        with pytest.raises(KeyError):
            read(store, matter, note, method)
        assert not store.connection.in_transaction
        assert len(store.all_notebook_items(matter.matter_id, "principal-owner")) == 1


@pytest.mark.parametrize("method", METHODS)
def test_read_never_ends_a_callers_transaction(tmp_path, monkeypatch, method):
    store, matter, note = _seed(tmp_path)
    with closing(store):
        load = store._notebook_item_by_id_locked
        def observe(*args, **kw):
            pending = load(*args, **kw)
            if pending.title == "Transient title":
                monkeypatch.setattr(store, "_notebook_item_by_id_locked", load)
                assert store.connection.in_transaction
                assert read(store, matter, note, method)
                assert store.connection.in_transaction
                raise ArithmeticError
            return pending

        monkeypatch.setattr(store, "_notebook_item_by_id_locked", observe)
        with pytest.raises(ArithmeticError):
            _edit(store, matter, note, title="Transient title")
        assert not store.connection.in_transaction
        assert store.notebook_item(matter.matter_id, "principal-member", note.item_id).title == note.title


def test_counts_and_rows_see_one_generation_during_a_team_edit(tmp_path, monkeypatch):
    store, matter, note = _seed(tmp_path)
    with closing(store), closing(WorkspaceStore(tmp_path / "workspace.sqlite")) as concurrent:
        rows = store._rows
        def insert_before_page(sql, *args, **kw):
            if "SELECT item.*" in sql:
                monkeypatch.setattr(store, "_rows", rows)
                concurrent.create_notebook_item(matter.matter_id, "principal-owner", item_type="note",
                                                status="needs_review", title="Next generation")
            return rows(sql, *args, **kw)

        monkeypatch.setattr(store, "_rows", insert_before_page)
        first = read(store, matter, note, "notebook_page")
        second = read(store, matter, note, "notebook_page")
        assert len(first.items) == first.total == first.counts["all"] == 1
        assert len(second.items) == second.total == second.counts["all"] == 2
