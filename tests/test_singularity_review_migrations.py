"""Exercise the three migrated content tables through backup and explicit case exit."""
from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from case_intelligence.workspace_store import WorkspaceStore
from tests.case_lifecycle_helpers import claim_synthetic_exit
from tests.fixture_write import fixture_write
from tests.test_source_roles import ACTOR, seed, snapshot, update

_TABLES = ("workbench_source_organization", "workbench_trial_review", "workbench_review_sweep")


def test_trial_migration_mirrors_backup_fences_and_exit(tmp_path):
    root = Path(__file__).resolve().parents[1]
    for script in ("0054_trial_roles.sql", "0055_trial_review.sql", "0056_review_sweep.sql"):
        path = Path("migrations/sqlite") / script
        assert (root / path).read_bytes() == (root / "src/case_intelligence" / path).read_bytes()

    backup = tmp_path / "restored.sqlite"
    with closing(WorkspaceStore(tmp_path / "original.sqlite")) as store:
        matter = seed(store)
        mid = matter.matter_id
        update(store, matter, role="discovery_production")
        expected = snapshot(store, mid)
        now = store._now()
        with fixture_write(store) as connection:
            connection.execute(
                "INSERT INTO workbench_trial_review VALUES(?,?,'chapter',1,0,'Synthetic question?','[]',?,?)",
                (mid, "a" * 64, ACTOR, now))
            connection.execute(
                "INSERT INTO workbench_review_sweep VALUES(?,?,1,'paused',?,'{}',?)",
                (mid, ACTOR, "b" * 64, now))
        with store._lock, closing(sqlite3.connect(backup)) as target:
            store.connection.backup(target)

    with closing(WorkspaceStore(backup)) as restored:
        assert snapshot(restored, mid) == expected
        assert restored.connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not list(restored.connection.execute("PRAGMA foreign_key_check"))
        _, lifecycle = claim_synthetic_exit(restored, matter, ACTOR, source_count=1)
        for table in _TABLES:
            with pytest.raises(sqlite3.IntegrityError, match="frozen"), fixture_write(restored) as connection:
                connection.execute(f"DELETE FROM {table} WHERE matter_id=?", (mid,))
        assert restored.complete_matter_purge(mid, lifecycle.purge_id).state == "deleted"
        for table in _TABLES:
            assert not list(restored.connection.execute(f"SELECT 1 FROM {table} WHERE matter_id=?", (mid,)))
        assert not list(restored.connection.execute("PRAGMA foreign_key_check"))
