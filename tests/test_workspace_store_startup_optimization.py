"""Synthetic regressions for WorkspaceStore schema-version fast path and safety checks."""
from __future__ import annotations

from contextlib import closing
import pytest

from case_intelligence.oidc_network_policy import ascii_hostname
from case_intelligence.sqlite_store import workspace_schema_stamp
from case_intelligence.workspace_store import (
    WorkspaceStore,
    _migration_extra_fingerprint,
    _workspace_migration_catalog,
)
from tests.fixture_write import fixture_write


def _current_stamp(schema_version: int) -> int:
    _, catalog_fp = _workspace_migration_catalog()
    return workspace_schema_stamp(
        schema_version,
        catalog_fingerprint=catalog_fp,
        extra_fingerprint=_migration_extra_fingerprint(),
    )


def test_workspace_store_fast_path_reuses_stamped_schema_and_recovers_after_ddl(tmp_path):
    db_path = tmp_path / "workbench.sqlite"
    with closing(WorkspaceStore(db_path)) as store:
        schema_version = int(store.connection.execute("PRAGMA schema_version").fetchone()[0])
        user_version = int(store.connection.execute("PRAGMA user_version").fetchone()[0])
        assert schema_version > 0
        assert user_version == _current_stamp(schema_version)

    # Warm reopen hits the fast path without modifying schema_version or user_version.
    with closing(WorkspaceStore(db_path)) as reopened:
        assert int(reopened.connection.execute("PRAGMA schema_version").fetchone()[0]) == schema_version
        assert int(reopened.connection.execute("PRAGMA user_version").fetchone()[0]) == user_version
        assert reopened.connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        # Simulate an offline schema drift (dropping an additive column); SQLite increments schema_version.
        with fixture_write(reopened) as connection:
            connection.execute("ALTER TABLE workbench_report_section DROP COLUMN compilation_basis")
        drifted_schema_version = int(reopened.connection.execute("PRAGMA schema_version").fetchone()[0])
        assert drifted_schema_version != schema_version

    # Reopening after external DDL automatically invalidates the fast path and restores the column.
    with closing(WorkspaceStore(db_path)) as recovered:
        columns = {
            str(row[1])
            for row in recovered.connection.execute("PRAGMA table_info(workbench_report_section)")
        }
        assert "compilation_basis" in columns
        restored_sv = int(recovered.connection.execute("PRAGMA schema_version").fetchone()[0])
        assert int(recovered.connection.execute("PRAGMA user_version").fetchone()[0]) == _current_stamp(restored_sv)


def test_workspace_store_fast_path_recovers_dropped_content_fence_trigger(tmp_path):
    db_path = tmp_path / "workbench.sqlite"
    with closing(WorkspaceStore(db_path)) as store:
        trigger_name = "case_fence_workbench_report_insert"
        present = store.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name=?",
            (trigger_name,),
        ).fetchone()
        assert present is not None
        with fixture_write(store) as connection:
            connection.execute(f'DROP TRIGGER "{trigger_name}"')

    with closing(WorkspaceStore(db_path)) as recovered:
        restored = recovered.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name=?",
            (trigger_name,),
        ).fetchone()
        assert restored is not None


def test_workspace_store_fast_path_still_fails_legacy_active_review_without_basis(tmp_path):
    db_path = tmp_path / "workbench.sqlite"
    with closing(WorkspaceStore(db_path)) as store:
        actor = store.upsert_principal("preview", "synthetic-reviewer", "Reviewer", "reviewer")
        matter = store.create_matter("Synthetic Basis Check", "", actor.principal_id)
        store.upsert_source_catalog(
            matter.matter_id,
            [
                {
                    "document_id": "a" * 32,
                    "version_id": "b" * 32,
                    "action_token": "c" * 32,
                    "display_name": "memo.txt",
                    "relative_path": "memo.txt",
                    "media_type": "text/plain",
                    "kind": "TXT",
                    "source_state": "ready",
                    "tone": "ready",
                    "state_label": "Searchable",
                    "count_label": "1 page",
                    "processing_stage": "",
                    "completed_units": 1,
                    "total_units": 1,
                    "page_count": 1,
                    "duration_ms": 0,
                    "byte_size": 120,
                    "origin": "upload",
                    "retryable": False,
                    "removable": True,
                    "has_video": False,
                    "content_basis_digest": "d" * 64,
                }
            ],
        )
        criterion, version = store.create_review_criterion(
            matter.matter_id,
            actor.principal_id,
            title="Check basis",
            instructions="Verify exact basis tracking",
        )
        run = store.queue_review_run(
            matter.matter_id, actor.principal_id, version.criterion_version_id, run_kind="full"
        )
        schema_before = int(store.connection.execute("PRAGMA schema_version").fetchone()[0])
        with fixture_write(store) as connection:
            connection.execute(
                "UPDATE workbench_review_decision SET source_basis_digest='' WHERE run_id=?",
                (run.run_id,),
            )

    with closing(WorkspaceStore(db_path)) as reopened:
        assert int(reopened.connection.execute("PRAGMA schema_version").fetchone()[0]) == schema_before
        recovered = reopened.review_run(matter.matter_id, actor.principal_id, run.run_id)
        assert recovered.state == "failed"
        assert "predates exact source-content tracking" in recovered.message


def test_workspace_schema_stamp_is_content_derived_and_rejects_future_policy_version(tmp_path):
    # Content-derived stamp must change whenever migration/guard digest changes.
    s1 = workspace_schema_stamp(42, catalog_fingerprint="cat-v1", extra_fingerprint="digest-v1")
    s2 = workspace_schema_stamp(42, catalog_fingerprint="cat-v2", extra_fingerprint="digest-v1")
    s3 = workspace_schema_stamp(42, catalog_fingerprint="cat-v1", extra_fingerprint="digest-v2")
    assert s1 != s2
    assert s1 != s3

    # Fast-path reopen must still fail closed on an unsupported policy_version row.
    db_path = tmp_path / "policy.sqlite"
    with closing(WorkspaceStore(db_path)) as store:
        with fixture_write(store) as connection:
            connection.execute("DROP TABLE workbench_case_policy")
            connection.execute("CREATE TABLE workbench_case_policy (policy_version INTEGER NOT NULL)")
            connection.execute("INSERT INTO workbench_case_policy VALUES (99)")
            sv = int(connection.execute("PRAGMA schema_version").fetchone()[0])
            connection.execute(f"PRAGMA user_version = {_current_stamp(sv)}")

    with pytest.raises(RuntimeError, match="Unsupported case lifecycle policy version"):
        WorkspaceStore(db_path)


def test_oidc_ascii_hostname_lazy_idna_handles_ascii_and_non_ascii():
    assert ascii_hostname("Auth.Example.TEST.") == "Auth.Example.TEST."
    assert ascii_hostname("münchen.example.test") == "xn--mnchen-3ya.example.test"
