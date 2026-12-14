"""Repository reads must own cursor lifetimes. No raw fetchall allowance remains."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
BASELINE = Path(__file__).parent / "snapshots" / "db_fetchall_counts.json"


def _fetchall_count(source: str) -> int:
    return sum(
        1 for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "fetchall"
    )


def _db_access_failures(current: dict[str, int], baseline: dict[str, int]) -> list[str]:
    failures = []
    for path, count in sorted(current.items()):
        limit = baseline.get(path, 0)
        if count > limit:
            failures.append(
                f"{path}: has {count} raw .fetchall() calls; baseline allows {limit}. "
                "Use the repository/DB interface instead of raw cursor reads."
            )

    for path in sorted(baseline.keys() - current.keys()):
        failures.append(
            f"{path}: file was removed. Remove its entry from "
            "tests/snapshots/db_fetchall_counts.json."
        )

    return failures


def test_db_access_ratchet():
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert baseline == {}, "Do not reintroduce per-file allowances for raw cursor reads"
    current = {}
    for source_root in (ROOT / "src", ROOT / "services/transcription/src"):
        for path in sorted(source_root.rglob("*.py")):
            current[path.relative_to(ROOT).as_posix()] = _fetchall_count(
                path.read_text(encoding="utf-8")
            )

    failures = _db_access_failures(current, baseline)
    assert not failures, "DB access ratchet failed:\n" + "\n".join(failures)


@pytest.mark.parametrize("fail", [False, True])
def test_borrowed_sqlite_cursor_is_closed_on_success_and_iteration_failure(fail):
    from case_intelligence.sqlite_store import read_rows

    class Cursor:
        closed = False

        def __iter__(self):
            yield (1,)
            if fail:
                raise OSError("synthetic interrupted read")

        def close(self):
            self.closed = True

    cursor = Cursor()

    class Borrowed:
        def execute(self, sql, parameters):
            assert (sql, parameters) == ("SELECT ?", (1,))
            return cursor

    if fail:
        with pytest.raises(OSError, match="interrupted"):
            read_rows(Borrowed(), "SELECT ?", (1,))
    else:
        assert read_rows(Borrowed(), "SELECT ?", (1,)) == [(1,)]
    assert cursor.closed


@pytest.mark.parametrize(
    ("path", "baseline", "source", "count"),
    (
        ("src/synthetic.py", {"src/synthetic.py": 1},
         "cursor.fetchall()\ncursor.fetchall()", 2),
        ("services/transcription/src/synthetic.py", {}, "cursor.fetchall()", 1),
    ),
)
def test_extra_fetchall_call_is_rejected(path, baseline, source, count):
    failures = _db_access_failures({path: _fetchall_count(source)}, baseline)
    assert len(failures) == 1
    assert path in failures[0]
    assert f"has {count} raw .fetchall() calls" in failures[0]
    assert "repository/DB interface" in failures[0]
    assert "raise" not in failures[0]


@pytest.mark.parametrize("count", (0, 1, 2))
def test_file_can_shrink_or_stay_at_baseline_without_a_baseline_edit(count):
    assert _db_access_failures(
        {"src/synthetic.py": count}, {"src/synthetic.py": 2}
    ) == []


def test_file_without_baseline_allows_zero_calls():
    assert _db_access_failures({"src/synthetic.py": 0}, {}) == []


def test_deleted_file_requires_baseline_cleanup():
    failures = _db_access_failures({}, {"src/synthetic.py": 2})
    assert len(failures) == 1
    assert "src/synthetic.py: file was removed. Remove its entry" in failures[0]
    assert "tests/snapshots/db_fetchall_counts.json" in failures[0]


@pytest.mark.parametrize(
    ("source", "count"),
    (
        ("# cursor.fetchall()\ntext = 'cursor.fetchall()'", 0),
        ("cursor.fetchall\nfetchall()\ncursor.fetchone()", 0),
        ("cursor.fetchall()", 1),
        ("connection.execute('SELECT 1').fetchall()", 1),
        ("async def read(cursor):\n    return await cursor.fetchall()", 1),
        ("cursor.fetchall(other.fetchall())", 2),
    ),
)
def test_counts_only_calls_to_fetchall_attributes(source, count):
    assert _fetchall_count(source) == count


def test_invalid_source_cannot_silently_pass():
    with pytest.raises(SyntaxError):
        _fetchall_count("cursor.fetchall(")


_LEGACY_EXECUTE_ITERATION_ALLOWLIST = frozenset({
    "src/case_intelligence/answer_context_repository.py",
    "src/case_intelligence/appearance.py",
    "src/case_intelligence/assertion_repository.py",
    "src/case_intelligence/case_lifecycle_guards.py",
    "src/case_intelligence/entity_repository.py",
    "src/case_intelligence/full_text_synthesis_repository.py",
    "src/case_intelligence/local_accounts.py",
    "src/case_intelligence/local_login_devices.py",
    "src/case_intelligence/matter_archive.py",
    "src/case_intelligence/matter_archive_schema.py",
    "src/case_intelligence/matter_context_exports.py",
    "src/case_intelligence/matter_context_repository.py",
    "src/case_intelligence/modules/discovery_review/codes.py",
    "src/case_intelligence/modules/discovery_review/identifiers.py",
    "src/case_intelligence/modules/discovery_review/production/repository.py",
    "src/case_intelligence/modules/discovery_review/stored_index/repository.py",
    "src/case_intelligence/pilot_source_changes.py",
    "src/case_intelligence/source_roles.py",
    "src/case_intelligence/sqlite_store.py",
    "src/case_intelligence/store/catalog.py",
    "src/case_intelligence/store/matters.py",
    "src/case_intelligence/store/model_grants.py",
    "src/case_intelligence/text_review_repository.py",
    "src/case_intelligence/trial_dossier.py",
    "src/case_intelligence/trial_review_repository.py",
    "src/case_intelligence/witness_inconsistency.py",
    "src/case_intelligence/workbench_index.py",
    "src/case_intelligence/workspace_store.py",
})


def _raw_execute_iteration_count(source: str) -> int:
    return sum(
        1 for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.For, ast.comprehension))
        and isinstance(node.iter, ast.Call)
        and isinstance(node.iter.func, ast.Attribute)
        and node.iter.func.attr == "execute"
    )


def test_no_new_raw_execute_cursor_iterations():
    offenders = []
    for source_root in (ROOT / "src", ROOT / "services/transcription/src"):
        for path in sorted(source_root.rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            count = _raw_execute_iteration_count(path.read_text(encoding="utf-8"))
            if count and rel not in _LEGACY_EXECUTE_ITERATION_ALLOWLIST:
                offenders.append(
                    f"{rel}: has {count} raw .execute(...) cursor iteration(s); use case_intelligence.sqlite_store.read_rows()."
                )
    assert not offenders, "\n".join(offenders)
    assert _raw_execute_iteration_count("for r in conn.execute('SELECT 1'): pass") == 1
    assert _raw_execute_iteration_count("[r for r in read_rows(conn, 'SELECT 1')]") == 0
