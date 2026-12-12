"""Two real connections, revocation, confused deputies and stale capabilities."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from case_intelligence.workspace_store import WorkspaceStore


@pytest.fixture
def team(tmp_path):
    with closing(WorkspaceStore(tmp_path / "synthetic.db")) as workspace:
        owner = workspace.upsert_principal("preview", "alpha", "Alpha", "alpha").principal_id
        peer = workspace.upsert_principal("preview", "beta", "Beta", "beta").principal_id
        matter = workspace.create_matter("Crestline", "Production review", owner)
        other = workspace.create_matter("Harbor", "Separate discovery", peer)
        workspace.add_member(matter.matter_id, peer, owner)
        yield workspace, matter, other, peer


def test_visibility_tracks_grants_on_an_independent_connection(team):
    workspace, matter, other, peer = team
    with closing(WorkspaceStore(workspace.path)) as observer:
        assert observer.get_matter_by_id(matter.matter_id, peer) == matter
        workspace.revoke_member(matter.matter_id, peer, matter.owner_id)
        with pytest.raises(KeyError):
            observer.get_matter_by_id(matter.matter_id, peer)
        assert observer.get_matter_by_id(other.matter_id, peer) == other


def test_foreign_owner_cannot_enumerate_by_slug_or_internal_id(team):
    workspace, matter, other, _ = team
    with pytest.raises(KeyError):
        workspace.get_matter(other.slug, matter.owner_id)
    with pytest.raises(KeyError):
        workspace.get_matter_by_id(other.matter_id, matter.owner_id)
    assert workspace.list_matters(matter.owner_id) == (matter,)


def test_authorization_requires_live_membership_at_issue(team):
    from case_intelligence.matter_authority import authorize_matter

    workspace, matter, other, _ = team
    with pytest.raises(PermissionError):
        authorize_matter(workspace, other.matter_id, matter.owner_id)


def test_same_actor_cannot_reuse_scope_across_two_accessible_matters(team):
    from case_intelligence.matter_authority import authorize_matter, require_scope

    workspace, matter, other, peer = team
    scope = authorize_matter(workspace, matter.matter_id, peer)
    assert require_scope(scope, workspace, matter.matter_id, peer) == matter
    with pytest.raises(PermissionError):
        require_scope(scope, workspace, other.matter_id, peer)


def test_same_matter_cannot_launder_scope_between_two_current_members(team):
    from case_intelligence.matter_authority import authorize_matter, require_scope

    workspace, matter, _, peer = team
    scope = authorize_matter(workspace, matter.matter_id, peer)
    with pytest.raises(PermissionError):
        require_scope(scope, workspace, matter.matter_id, matter.owner_id)


def test_fabricated_scope_of_correct_type_has_no_authority(team):
    from case_intelligence.matter_authority import AuthorizedMatterScope, require_scope

    workspace, matter, _, peer = team
    forged = object.__new__(AuthorizedMatterScope)
    with pytest.raises(PermissionError):
        require_scope(forged, workspace, matter.matter_id, peer)


def test_late_worker_must_revalidate_after_revocation(team):
    from case_intelligence.matter_authority import authorize_matter, require_scope

    workspace, matter, _, peer = team
    scope = authorize_matter(workspace, matter.matter_id, peer)
    with closing(WorkspaceStore(workspace.path)) as second, ThreadPoolExecutor(1) as pool:
        pool.submit(second.revoke_member, matter.matter_id, peer, matter.owner_id).result(timeout=10)
    with pytest.raises(PermissionError):
        require_scope(scope, workspace, matter.matter_id, peer)


def test_reopen_requires_a_new_capability(team):
    from case_intelligence.matter_authority import authorize_matter, require_scope

    workspace, matter, _, peer = team
    scope = authorize_matter(workspace, matter.matter_id, peer)
    with closing(WorkspaceStore(workspace.path)) as second:
        with pytest.raises(PermissionError):
            require_scope(scope, second, matter.matter_id, peer)
        fresh = authorize_matter(second, matter.matter_id, peer)
        assert require_scope(fresh, second, matter.matter_id, peer) == matter


def test_protected_transaction_rejects_second_workspace_connection(team):
    from case_intelligence.matter_authority import authorize_matter, matter_unit_of_work

    workspace, matter, _, peer = team
    scope = authorize_matter(workspace, matter.matter_id, peer)
    with matter_unit_of_work(scope, workspace, matter.matter_id, peer) as connection:
        assert connection is workspace.connection and connection.in_transaction
        with pytest.raises(RuntimeError, match="transaction"):
            with closing(WorkspaceStore(workspace.path)):
                pytest.fail("second connection admitted inside protected write")
    assert not workspace.connection.in_transaction


def test_interrupted_authorized_work_releases_transaction_and_scope_lock(team):
    from case_intelligence.matter_authority import authorize_matter, matter_unit_of_work

    workspace, matter, _, peer = team
    scope = authorize_matter(workspace, matter.matter_id, peer)
    with pytest.raises(InterruptedError):
        with matter_unit_of_work(scope, workspace, matter.matter_id, peer):
            raise InterruptedError("synthetic worker interruption")
    assert not workspace.connection.in_transaction
    with closing(WorkspaceStore(workspace.path)) as second:
        second.revoke_member(matter.matter_id, peer, matter.owner_id)
    with pytest.raises(PermissionError):
        with matter_unit_of_work(scope, workspace, matter.matter_id, peer):
            pytest.fail("stale authority reacquired a transaction")
    assert not workspace.connection.in_transaction
