"""Race a real second writer at SQLite's first write reservation."""
from contextlib import closing

import pytest

from case_intelligence.workspace_store import WorkspaceStore
from tests.fixture_write import fixture_write
from tests.test_case_lifecycle import MEMBER, OWNER, setup as setup


@pytest.mark.parametrize("operation", [
    "create_source_collection", "rename_source_collection", "register_source_organizations",
    "update_source_review_state", "move_sources_to_collection", "create_source_set",
    "add_sources_to_set", "record_matter_activity", "create_notebook_item", "create_report",
])
def test_revocation_before_write_reservation_stops_member_mutation(setup, operation):
    store, matter, _ = setup
    mid = matter.matter_id
    first, other = "a" * 32, "b" * 32
    collection = store.create_source_collection(mid, "Synthetic", "upload", OWNER).collection_id
    target = store.create_source_collection(mid, "Target", "upload", OWNER).collection_id
    store.register_source_organizations(mid, collection, [(first, "a.txt"), (other, "b.txt")], OWNER)
    selection = store.create_source_set(mid, "Selection", [first], OWNER).source_set_id
    actions = {
        "create_source_collection": lambda: store.create_source_collection(mid, "Third", "upload", MEMBER),
        "rename_source_collection": lambda: store.rename_source_collection(mid, collection, "Changed", MEMBER),
        "register_source_organizations": lambda: store.register_source_organizations(
            mid, collection, [("c" * 32, "c.txt")], MEMBER),
        "update_source_review_state": lambda: store.update_source_review_state(mid, [first], "reviewed", MEMBER),
        "move_sources_to_collection": lambda: store.move_sources_to_collection(mid, [first], target, MEMBER),
        "create_source_set": lambda: store.create_source_set(mid, "Both", [first, other], MEMBER),
        "add_sources_to_set": lambda: store.add_sources_to_set(mid, selection, [other], MEMBER),
        "record_matter_activity": lambda: store.record_matter_activity(mid, MEMBER, "source", first),
        "create_notebook_item": lambda: store.create_notebook_item(
            mid, MEMBER, item_type="note", status="suggested", title="Synthetic note"),
        "create_report": lambda: store.create_report(mid, MEMBER, "Synthetic report"),
    }
    with closing(WorkspaceStore(store.path)) as second:
        revoked = []

        def revoke(statement):
            if statement.startswith("BEGIN") and not revoked:
                second.revoke_member(mid, MEMBER, OWNER)
                revoked.append(True)

        changes = store.connection.total_changes
        with fixture_write(store) as connection:
            connection.set_trace_callback(revoke)
        try:
            with pytest.raises(KeyError):
                actions[operation]()
        finally:
            with fixture_write(store) as connection:
                connection.set_trace_callback(None)
        assert revoked == [True]
        assert store.connection.total_changes == changes
        assert not store.connection.in_transaction


def test_singleton_lookup_and_insert_have_one_writer(setup):
    store, matter, _ = setup
    mid = matter.matter_id
    source = "d" * 32
    group = store.create_source_collection(mid, "Synthetic", "upload", OWNER)
    store.register_source_organizations(mid, group.collection_id, [(source, "item.txt")], OWNER)
    inserted = []
    with closing(WorkspaceStore(store.path)) as second:
        def insert(statement):
            if statement.startswith("BEGIN") and not inserted:
                inserted.append(second.singleton_source_set(mid, source, "Other", OWNER))

        with fixture_write(store) as connection:
            connection.set_trace_callback(insert)
        try:
            result = store.singleton_source_set(mid, source, "First", MEMBER)
        finally:
            with fixture_write(store) as connection:
                connection.set_trace_callback(None)
    assert inserted == [result]
    assert len(store.source_sets(mid)) == 1
