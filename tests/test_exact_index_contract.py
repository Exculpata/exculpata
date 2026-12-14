"""Cases outside the frozen population for v3 and WAL read fences."""
from contextlib import closing
import hashlib
from pathlib import Path

import pytest

from case_intelligence.exact_search import QuerySyntaxError, parse_query
from tests.omega_crucible_case import source


@pytest.mark.parametrize("query,expected", [
    ("role:Lead", True), ("role:lead", True), ('role:"Primary Lead"', True),
    ('"S* r?d"', True), ('"S? r?d"', False), ('"red iron"', False),
    ("red ONEAR/2 iron", False), ("RE? AND iron", True), ("RE? AND NOT iron", False),
    ("*r*e*d", True), ("?", False), ('"é-d\'or"', True), ("w", False),
    ("bates:AB001..AB010", True), ("bates:AB009..AB010", False),
    ("bates:AB006", True), ("collection:Two*", True), ("from:*@example.test", True),
    ("NOT (kind:pdf OR speaker:nobody)", True),
])
def test_extended_query_explains_only_eligible_text(query, expected):
    from case_intelligence.exact_search import parse_indexed_query

    program = parse_indexed_query(query)
    metadata = {"role": ("Lead", "Primary Lead"), "collection": "Two Words", "bates": "AB006",
                "from": "synthetic@example.test"}
    assert program.matches_units(["Søren, red.", "iron e\u0301-d’or"], fields=metadata) is expected
    assert not program.matches_units(["..."], fields=metadata)
    assert parse_indexed_query(program.normalized).expression == program.expression
    assert program.to_dict()["grammar_version"] == "exact-v3"


@pytest.mark.parametrize("query", [
    'role:""', 'kind:"email"suffix', "bates:AA001..", "bates:AA2..BB2", "date:2031-04-31",
    "x ONEAR/200 y", "speaker:elm NEAR/1 pen", "pen NEAR/0 role:test", "to:a:b",
    "unknown:*", 'from:"one\ntwo"', "name:never", "ONEAR/1", "date:20310401",
])
def test_unknown_or_malformed_index_predicates_are_explicit(query):
    from case_intelligence.exact_search import parse_indexed_query

    with pytest.raises(QuerySyntaxError):
        parse_indexed_query(query)


def test_case_is_a_replayable_part_of_the_plan():
    from case_intelligence.exact_search import parse_indexed_query

    plan = parse_indexed_query('NOT role:Lead AND "café CART"', case_sensitive=True)
    assert plan.to_dict()["case_sensitive"]
    assert plan.matches_units(["cafe\u0301 CART"], fields={"role": "lead"})
    assert not plan.matches_units(["cafe\u0301 cart"], fields={"role": "lead"})
    assert not plan.matches_units(["cafe\u0301 CART"], fields={"role": "Lead"})
    with pytest.raises(QuerySyntaxError):
        parse_query("role:lead")


@pytest.mark.parametrize("change", ["matter", "limit", "case", "forged", "scope"])
def test_cursor_never_grants_a_different_read(tmp_path, change):
    from case_intelligence.exact_index import ExactIndex

    docs = {key: source(key, "mark") for key in "abc"}
    with closing(ExactIndex(tmp_path / "test.sqlite")) as index:
        for matter in ("a", "b"):
            for row in docs.values():
                index.put(matter, row)
        options = dict(resolve=docs.get, authorize=lambda: True, limit=1)
        cursor = index.search("a", "mark", **options)["next"]
        if change == "limit":
            options["limit"] = 2
        if change == "case":
            options["case_sensitive"] = True
        if change == "forged":
            cursor = cursor[:-1] + ("0" if cursor[-1] != "0" else "1")
        if change == "scope":
            options["allowed"] = {"b", "c"}
        with pytest.raises(ValueError):
            index.search("b" if change == "matter" else "a", "mark", after=cursor, **options)


def test_crash_resume_empty_text_idempotence_and_no_reads_beyond_scope(tmp_path):
    from case_intelligence.exact_index import ExactIndex

    path = tmp_path / "test.sqlite"
    docs = {key: source(key, "mark") for key in "abcd"}
    docs["d"] = source("d", "...")
    with closing(ExactIndex(path)) as index:
        for row in docs.values():
            index.put("a", row)
        generation = index.generation("a")
        index.put("a", docs["a"])
        assert index.generation("a") == generation
        index.invalidate("a", ("b",))
    with closing(ExactIndex(path)) as index:
        seen = []

        def resolve(key):
            seen.append(key)
            return docs[key]

        def page():
            return index.search("a", "NOT absent", authorize=lambda: True, resolve=resolve,
                                allowed={"a", "b", "d"})

        result = page()
        assert seen == ["a"]
        assert {g["document_id"]: g["reason"] for g in result["gaps"]} == {
            "c": "excluded", "b": "pending", "d": "unsearchable",
        }
        index.resume("a", resolve=resolve)
        assert page()["total"] == 2
        assert index.audit("a")["corrupt"] == 0


def test_changed_metadata_is_not_a_verified_occurrence(tmp_path):
    from case_intelligence.exact_index import ExactIndex

    row = source("a", "mark", speaker="Elm")
    with closing(ExactIndex(tmp_path / "test.sqlite")) as index:
        index.put("a", row)
        row["fields"]["speaker"] = "Pine"
        page = index.search("a", "speaker:elm", authorize=lambda: True, resolve=lambda _: row)
        assert page["total"] == 0 and page["gaps"][0]["reason"] == "stale"


def test_projection_file_cannot_alias_another_file(tmp_path):
    from case_intelligence.exact_index import ExactIndex

    path = Path(tmp_path / "test.sqlite")
    real = tmp_path / "outside"
    real.write_bytes(b"Synthetic unrelated bytes")
    before = hashlib.sha256(real.read_bytes()).hexdigest()
    path.symlink_to(real)
    with pytest.raises((OSError, ValueError)):
        ExactIndex(path)
    assert hashlib.sha256(real.read_bytes()).hexdigest() == before


def test_sqlite_unicode_oracle_fingerprint():
    from tests.exact_oracle import OracleRun

    receipt = OracleRun(count=200).run()
    assert receipt["reference_sha256"] == "8ab248a4fe018696c83751051742ca3c9b4b97334f01d9921782fdfc11166013"
    assert receipt["engines"] == ["sqlite"]


def test_conflicted_read_retries_once_at_the_source_fence(tmp_path):
    from case_intelligence.exact_index import ExactIndex
    from threading import RLock

    path = tmp_path / "wal.sqlite"
    docs = {"a": source("a", "mark"), "b": source("b", "mark")}
    lock = RLock()
    with closing(ExactIndex(path)) as writer, closing(ExactIndex(path)) as reader:
        writer.put("sample", docs["a"])
        seen = []

        def resolve(key):
            if not seen:
                with lock:
                    writer.put("sample", docs["b"])
            seen.append(key)
            return docs[key]

        page = reader.search_stable("sample", "mark", resolve=resolve, authorize=lambda: True,
                                    mutation_guard=lambda: lock)
        assert [hit["document_id"] for hit in page["hits"]] == ["a", "b"]
        assert seen == ["a", "a", "b"]


def test_conflict_retry_never_reuses_an_old_grant(tmp_path):
    from case_intelligence.exact_index import ExactIndex
    from contextlib import contextmanager

    path = tmp_path / "wal.sqlite"
    row = source("a", "mark")
    active = True

    @contextmanager
    def enter():
        nonlocal active
        active = False
        yield

    with closing(ExactIndex(path)) as writer, closing(ExactIndex(path)) as reader:
        writer.put("sample", row)

        def resolve(key):
            writer.remove("sample", key)
            return row

        with pytest.raises(PermissionError):
            reader.search_stable("sample", "mark", resolve=resolve, authorize=lambda: active,
                                 mutation_guard=enter)


@pytest.mark.parametrize("query,expected", [
    ("bates:AB002", 1), ("bates:AB004..AB006", 1), ("bates:ab01?", 1),
    ("bates:*055", 1), ("bates:AB?75", 1), ("bates:AB09?", 0), ("bates:?B0*2", 1),
    ("bates:AB085..AB086", 0), ("bates:AB082..AB098", 1), ("bates:AC001..AC082", 0),
])
def test_produced_ranges_do_not_disappear_during_candidate_selection(query, expected):
    from case_intelligence.exact_index import ExactIndex

    row = source("a", "report", bates="AB001–AB082")
    with closing(ExactIndex(":memory:")) as index:
        index.put("matter", row)
        result = index.search("matter", query, resolve=lambda _: row, authorize=lambda: True)
        assert result["total"] == expected


def test_open_does_not_accept_an_unrelated_v1_database(tmp_path):
    import sqlite3
    from threading import RLock
    from types import SimpleNamespace

    from case_intelligence.exact_index import ExactIndex
    from tests.fixture_write import fixture_write

    path = tmp_path / "private.sqlite"
    with closing(sqlite3.connect(path)) as db:
        workspace = SimpleNamespace(connection=db, _lock=RLock())
        with fixture_write(workspace) as connection:
            connection.execute("PRAGMA user_version=1")
    path.chmod(0o600)
    with pytest.raises(ValueError, match="Unrecognized"):
        with closing(ExactIndex(path)):
            pass


def test_selective_queries_visit_index_keys_instead_of_walking_the_population():
    from case_intelligence.exact_index import ExactIndex

    rows = {str(n): source(str(n), f"common register entry JG{n:05}", role="file", bates=f"JG{n:05}")
            for n in range(4000)}
    with closing(ExactIndex(":memory:")) as index:
        index.put_many("matter", rows.values())
        observed = {}
        for query in ("JG03014", "JG03014 OR unknown", "role:file AND JG03014",
                      "bates:JG03014", "bates:JG03013..JG03015 AND JG03014",
                      "JG03014 AND common", "JG03*014"):
            steps = 0

            def count():
                nonlocal steps
                steps += 100
                return 0

            index._db.db.set_progress_handler(count, 100)
            try:
                result = index.search("matter", query, resolve=rows.get, authorize=lambda: True)
            finally:
                index._db.db.set_progress_handler(None, 0)
            assert result["total"] == 1
            observed[query] = steps
        assert max(observed.values()) < 10_000, observed


def test_stored_interval_wildcards_agree_with_enumeration():
    from fnmatch import fnmatchcase

    from case_intelligence.exact_terms import Field

    for prefix, lo, hi in (("Z", "1", "1024"), ("ß", "0041", "0155"), ("XY", "588", "701")):
        labels = [prefix + str(i).zfill(len(lo)) for i in range(int(lo), int(hi) + 1)]
        for query in ("*77?", "*3*9", "?09*", "*111", "*0*6", "Z?2", "XY*8?", "ß0*7", "?99*", "*1*3*"):
            rule = Field.parse("bates", query, True)
            assert rule.matches({"bates": labels[0] + "–" + labels[-1]}, True) == any(
                fnmatchcase(label, query) for label in labels)


def test_dense_source_stops_construction_at_the_frame_budget(monkeypatch):
    from case_intelligence import exact_postings as positions

    receipt = positions.Source.read("matter", source("a", "a " * 50_000))
    seen = 0
    actual = positions._positions

    def traced(unit):
        nonlocal seen
        for value in actual(unit):
            seen += 1
            yield value

    monkeypatch.setattr(positions, "_positions", traced)
    monkeypatch.setattr(positions, "MAX_POSTING_BYTES", 128)
    with pytest.raises(ValueError, match="budget"):
        positions.Posting.build(receipt)
    assert seen <= 17


def test_full_authority_audit_finds_absent_field_keys(tmp_path):
    import sqlite3
    from threading import RLock
    from types import SimpleNamespace

    from case_intelligence.exact_index import ExactIndex
    from tests.fixture_write import fixture_write

    path = tmp_path / "fields.sqlite"
    row = source("item", "log", bates="ET001", kind="email")
    with closing(ExactIndex(path)) as index:
        index.put("m", row)
        with closing(sqlite3.connect(path)) as raw:
            workspace = SimpleNamespace(connection=raw, _lock=RLock())
            with fixture_write(workspace) as db:
                db.execute("DELETE FROM review_exact_field WHERE name='bates'")
        assert index.audit("m", resolve=lambda _: row)["corrupt"] == 1
        index.put("m", row, force=True)
        assert index.audit("m", resolve=lambda _: row)["corrupt"] == 0


def test_rebuilt_index_with_same_generation_cannot_release_old_hits(tmp_path):
    from case_intelligence.exact_index import ExactIndex, ProjectionChanged

    path = tmp_path / "rebuild.sqlite"
    row = source("a", "red")
    with closing(ExactIndex(path)) as reader, closing(ExactIndex(path)) as writer:
        writer.put("m", row)

        def rebuild(_):
            writer.clear("m")
            writer.put("m", source("b", "blue"))
            return row

        with pytest.raises(ProjectionChanged):
            reader.search("m", "red", resolve=rebuild, authorize=lambda: True)


@pytest.mark.parametrize("entry", ["omega-scale-100k.py", "omega-search-oracle.py"])
def test_drills_are_runnable_without_an_implicit_repository_python_path(tmp_path, entry):
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    check = subprocess.run([sys.executable, str(root / "scripts" / entry), "--help"],
                           text=True, capture_output=True, timeout=45, cwd=tmp_path,
                           env={**os.environ, "PYTHONPATH": str(root / "src")})
    assert check.returncode == 0, check.stderr
    assert entry in check.stdout


def test_oracle_times_all_three_delta_kinds_without_touching_other_rows():
    from tests.exact_oracle import OracleRun

    proof = OracleRun(count=3, updates=5).run()
    engine = proof["update_ms"]["sqlite"]
    assert set(engine) == {"add", "replace", "remove"}
    assert all(row["n"] == 5 and 0 < row["p50"] <= row["p95"] <= row["max"] for row in engine.values())


@pytest.mark.parametrize("change", ["append", "replace", "remove", "rebuild", "scope"])
def test_retry_reproves_every_match_and_only_replans_after_non_append(tmp_path, monkeypatch, change):
    from case_intelligence.exact_index import ExactIndex
    from threading import RLock

    path, lock = tmp_path / "delta.sqlite", RLock()
    docs = {key: source(key, "violet gate") for key in ("g", "l")}
    with closing(ExactIndex(path)) as writer, closing(ExactIndex(path)) as reader:
        writer.put_many("matter", docs.values())
        visited, plans = [], []
        select = reader._db.candidates

        def observed(*args, **kwargs):
            plans.append(True)
            return select(*args, **kwargs)

        monkeypatch.setattr(reader._db, "candidates", observed)

        def resolve(key):
            if not visited:
                with lock:
                    if change == "replace":
                        docs["g"] = source("g", "green")
                        writer.put("matter", docs["g"])
                    elif change == "remove":
                        writer.remove("matter", "l")
                    elif change == "rebuild":
                        writer.clear("matter")
                        writer.put("matter", docs["l"])
                    docs["a"] = source("a", "violet side gate")
                    docs["z"] = source("z", "closed")
                    writer.put_many("matter", [docs["a"], docs["z"]])
                    writer.invalidate("matter", ["todo"])
            visited.append(key)
            return docs[key]

        options = dict(allowed={"a", "g", "todo"}) if change == "scope" else {}
        result = reader.search_stable("matter", "violet NEAR/2 gate", resolve=resolve, authorize=lambda: True,
                                      mutation_guard=lambda: lock, **options)
        assert len(plans) == (1 if change in ("append", "scope") else 2)
        direct = writer.search("matter", "violet NEAR/2 gate", resolve=docs.get, authorize=lambda: True, **options)
        assert result == direct
        assert {"document_id": "todo", "reason": "pending"} in result["gaps"]
        assert result["hits"][0]["document_id"] == "a"
        if change in ("append", "scope"):
            assert visited.count("g") == 2
        if change == "scope":
            assert {"z", "l"}.isdisjoint(visited)


@pytest.mark.parametrize("interleaving", ["append", "publish-again", "revoke", "replace", "clear"])
def test_only_proven_appends_can_recheck_candidates_before_the_publication_fence(tmp_path, interleaving):
    from contextlib import contextmanager
    from case_intelligence.exact_index import ExactIndex

    db = tmp_path / "wal.sqlite"
    docs = {key: source(key, "violet") for key in "abc"}
    observations = []
    entries, active, held = 0, True, False
    with closing(ExactIndex(db)) as writer, closing(ExactIndex(db)) as reader:
        writer.put("sample", docs["a"])

        def resolve(key):
            if not observations:
                if interleaving == "replace":
                    docs["a"] = source("a", "indigo")
                    writer.put("sample", docs["a"])
                elif interleaving == "clear":
                    writer.clear("sample")
                writer.put("sample", docs["b"])
            observations.append((key, held))
            return docs[key]

        @contextmanager
        def fence():
            nonlocal active, held, entries
            if not entries and interleaving == "publish-again":
                writer.put("sample", docs["c"])
            entries += 1
            held = True
            if interleaving == "revoke":
                active = False
            try:
                yield
            finally:
                held = False

        def search():
            return reader.search_stable("sample", "violet", resolve=resolve, authorize=lambda: active,
                                        mutation_guard=fence)

        if interleaving == "revoke":
            with pytest.raises(PermissionError):
                search()
        else:
            assert search() == writer.search("sample", "violet", resolve=docs.get, authorize=lambda: True)
        assert not held
        if interleaving in ("replace", "clear"):
            assert entries == 1 and observations == [("a", False), ("b", True)]
        else:
            assert observations[:3] == [("a", False), ("a", False), ("b", False)]
            if interleaving == "publish-again":
                assert entries == 2 and observations[3:] == [("a", True), ("b", True), ("c", True)]
            else:
                assert entries == 1 and len(observations) == 3


@pytest.mark.parametrize("documents,supplement", [(500, 25), (100_000, 1000)])
def test_scale_command_fails_on_any_missed_timing_target(tmp_path, documents, supplement, monkeypatch):
    import runpy

    root = Path(__file__).resolve().parents[1]
    command = runpy.run_path(str(root / "scripts/omega-scale-100k.py"))["run"]
    received = []

    def measured(folder, *, count, delta):
        received.append((folder, count, delta))
        return {"passed": False, "update_p95_ms": 25.001}

    monkeypatch.setitem(command.__globals__, "run_drill", measured)
    with pytest.raises(RuntimeError, match="Operating target missed"):
        command(tmp_path, documents, supplement)
    assert received == [(tmp_path, documents, supplement)]
