"""The fixture inventory must deny unowned writes even when they look documented."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from case_intelligence.local_login_devices import LocalLoginDevices
from tests.fixture_inventory import check_inventory_source
from tests.fixture_write_policy import check_fixture_writes


FILE = "tests/test_synthetic.py"
REASON = "# fixture-write: Seed ordinary synthetic rows for this test."
STATEMENT = """bench.workspace.connection.execute("UPDATE workbench_fixture SET value='after'")"""
SOURCE = f"def test_old_schema():\n    {REASON}\n    {STATEMENT}\n"


def test_ordinary_fixture_prose_does_not_authorize_raw_write():
    failures = check_fixture_writes(REASON + "\n" + STATEMENT, FILE)
    assert [(item.line, item.rule) for item in failures] == [(2, "SQL fixture write outside fixture_write")]


def test_only_the_exact_reviewed_operation_can_pass():
    from tests.fixture_inventory import Review

    raw, = check_fixture_writes(SOURCE, FILE)
    record = Review.from_violation(raw, "migration")
    assert not check_inventory_source(SOURCE, FILE, reviews=[record])
    assert not check_inventory_source(SOURCE.replace("execute(", "execute(  "), FILE, reviews=[record])
    for changed in (
        SOURCE.replace("after", "before"), SOURCE.replace("test_old_schema", "test_new_schema"),
        SOURCE.replace(STATEMENT, "pass"), SOURCE + "    " + STATEMENT,
        SOURCE + f"def another():\n    {STATEMENT}\n", SOURCE.replace("    " + STATEMENT, f"    with fixture_write(other):\n        {STATEMENT}"),
    ):
        failures = check_inventory_source(changed, FILE, reviews=[record])
        assert failures and all(f"{FILE}:" in str(item) for item in failures)
    assert check_inventory_source(SOURCE, "tests/test_another.py", reviews=[record])
    assert check_inventory_source(SOURCE, FILE, reviews=[record, record])
    for field in ("rule", "scope", "digest", "purpose"):
        assert check_inventory_source(SOURCE, FILE, reviews=[replace(record, **{field: "changed"})])


@pytest.mark.parametrize("source", [
    f"with fixture_write(other):\n    {STATEMENT}",
    f"callback = lambda: {STATEMENT}", f"later = ({STATEMENT} for item in items)",
    f"with fixture_write(bench.workspace):\n    def later():\n        {STATEMENT}",
    "try:\n    pass\nexcept* ValueError:\n    pass",
    "exec(unknown_operation)",
])
def test_records_cannot_be_created_for_structural_wrong_owner_or_deferred_access(source):
    from tests.fixture_inventory import Review

    failures = check_fixture_writes("def test_probe():\n    " + source.replace("\n", "\n    "), FILE)
    assert failures
    for raw in failures:
        with pytest.raises(ValueError):
            Review.from_violation(raw, "fault")


def test_real_fixture_preflight_rejects_comment_and_stale_file(tmp_path):
    source = tmp_path / FILE
    source.parent.mkdir()
    source.write_text(SOURCE)
    root = Path(__file__).resolve().parents[1]
    command = [sys.executable, "-m", "tests.fixture_inventory", "--root", str(tmp_path)]
    denied = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=15)
    assert denied.returncode == 1 and f"{FILE}:3" in denied.stderr
    source.write_text("with fixture_write(bench.workspace) as db:\n    db.execute('DELETE FROM workbench_fixture')\n")
    subprocess.run(command, cwd=root, check=True, timeout=15)
    (source.parent / "fixture_operations.csv").write_text(
        "tests/removed.py,test_old_schema,SQL fixture write outside fixture_write," + "a" * 64 + ",migration\n"
    )
    stale = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=15)
    assert stale.returncode == 1 and "tests/removed.py" in stale.stderr


def test_ci_uses_the_real_preflight_before_the_application_suite(tmp_path):
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/quality-gates.yml").read_text()
    command = "make fixture-check"
    assert workflow.index("run: " + command) < workflow.index("- name: Run application suite")
    (tmp_path / "tests").mkdir()
    for name in ("Makefile", "tests/fixture_inventory.py", "tests/fixture_write_policy.py"):
        shutil.copyfile(root / name, tmp_path / name)
    (tmp_path / "tests/__init__.py").touch()
    (tmp_path / FILE).write_text(SOURCE)
    check = subprocess.run([*command.split(), f"PYTHON={sys.executable}"], cwd=tmp_path,
                           text=True, capture_output=True, timeout=30)
    assert check.returncode != 0 and f"{FILE}:3" in check.stderr


def test_reviewed_operations_still_belong_to_inventoried_sources():
    from tests.fixture_inventory import orphan_reviews

    assert not orphan_reviews(Path(__file__).resolve().parents[1])


def test_registry_adapter_has_real_rollback_and_owns_the_handle(tmp_path):
    from tests.fixture_write import device_fixture

    devices = LocalLoginDevices(tmp_path)
    with device_fixture(devices) as db:
        db.execute("CREATE TABLE fixture_counter (n INTEGER)")
        db.execute("INSERT INTO fixture_counter VALUES(1)")
        with pytest.raises(RuntimeError, match="nest"):
            with device_fixture(devices):
                pytest.fail("entered two owner transactions")
        with ThreadPoolExecutor(max_workers=1) as pool:
            with pytest.raises(RuntimeError, match="owning boundary"):
                pool.submit(db.execute, "SELECT 1").result(timeout=5)
        with pytest.raises(RuntimeError, match="transaction"):
            db.commit()
        cursor = db.execute("SELECT n FROM fixture_counter")
    with pytest.raises(RuntimeError, match="owning boundary"):
        cursor.fetchone()
    with pytest.raises(RuntimeError, match="owning boundary"):
        db.execute("SELECT 1")
    with pytest.raises(ValueError, match="rollback"):
        with device_fixture(devices) as second:
            second.execute("UPDATE fixture_counter SET n=2")
            raise ValueError("rollback")
    with device_fixture(devices) as third:
        assert third.execute("SELECT n FROM fixture_counter").fetchone()[0] == 1
    with pytest.raises(TypeError):
        with device_fixture(object()):
            pytest.fail("a foreign owner entered the device transaction")


def test_registry_scope_never_protects_a_different_workspace():
    prefix = "from tests.fixture_write import device_fixture\nwith device_fixture(devices) as db:\n    "
    assert not check_fixture_writes(prefix + "db.execute('UPDATE devices SET failures=1')")
    assert check_fixture_writes(prefix + STATEMENT)
    assert check_fixture_writes(prefix + "pass\ndb.execute('DELETE FROM devices')")
    assert check_fixture_writes(prefix + "devices.connection.execute('DELETE FROM devices')")


def test_postgres_fixtures_cannot_issue_sqlite_writes():
    import sqlite3
    from tests.fixture_write import postgres_commit, postgres_cursor, postgres_execute

    with sqlite3.connect(":memory:") as isolated:
        with pytest.raises(TypeError):
            postgres_execute(isolated, "CREATE TABLE unexpected(value TEXT)")
        with pytest.raises(TypeError):
            postgres_execute(isolated.cursor(), "CREATE TABLE unexpected(value TEXT)")
        with pytest.raises(TypeError):
            postgres_cursor(isolated)
        with pytest.raises(TypeError):
            postgres_commit(isolated)
        assert isolated.execute("SELECT * FROM sqlite_master").fetchall() == []
    isolated.close()
