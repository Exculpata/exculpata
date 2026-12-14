"""Synthetic database parity, live changes and transactional failure fencing."""
from contextlib import closing
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest

from case_intelligence.exact_index import ExactIndex, ProjectionChanged
from case_intelligence.postgres_retrieval import delete_postgres_matter
from tests.exact_oracle import OracleRun
from tests.omega_crucible_case import population, source

pytestmark = pytest.mark.postgres


def test_both_engines_match_independent_unicode_and_scope_oracle(postgres_base_dsn):
    receipt = OracleRun(count=200, dsn=postgres_base_dsn).run()
    assert receipt["engines"] == ["sqlite", "postgres"]
    assert receipt["reference_sha256"] == "8ab248a4fe018696c83751051742ca3c9b4b97334f01d9921782fdfc11166013"


def test_postgres_pages_rollback_and_scope_retirement(postgres_test_dsn):
    key = f"ci-matter-{uuid4().hex}"
    docs = population()
    with psycopg.connect(postgres_test_dsn, autocommit=True) as db:
        with closing(ExactIndex(connection=db)) as index:
            index.put_many(key, docs.values())
            assert index.audit(key, resolve=docs.get)["corrupt"] == 0
            options = dict(resolve=docs.get, authorize=lambda: True, limit=1)
            page = index.search(key, "red", **options)
            assert page["total"] == 3
            assert page["hits"][0]["document_id"] == "a"
            original = index.generation(key)

            def aborted():
                yield source("b", "replacement")
                raise OSError("synthetic interruption")

            with pytest.raises(OSError):
                index.put_many(key, aborted())
            assert index.generation(key) == original
        with closing(ExactIndex(connection=db)) as reopened:
            following = reopened.search(key, "red", after=page["next"], **options)
            assert following["hits"][0]["document_id"] == "b"
            docs["b"] = source("b", "replacement", version="revision")
            reopened.put(key, docs["b"])
            with pytest.raises(ProjectionChanged):
                reopened.search(key, "red", after=page["next"], **options)
            reopened.remove(key, "b")
            assert reopened.search(key, "red", **options)["total"] == 2
            delete_postgres_matter(db, matter_id=key)
            assert not reopened.bindings(key)
            assert reopened.audit(key)["orphans"] == 0


def test_postgres_generation_fence_before_page_release(postgres_test_dsn):
    key = f"ci-matter-{uuid4().hex}"
    docs = population()
    with (psycopg.connect(postgres_test_dsn, autocommit=True) as first,
          psycopg.connect(postgres_test_dsn, autocommit=True) as second,
          closing(ExactIndex(connection=first)) as reader, closing(ExactIndex(connection=second)) as writer):
        writer.put_many(key, docs.values())

        def resolve(doc):
            writer.remove(key, doc)
            return docs[doc]

        with pytest.raises(ProjectionChanged):
            reader.search(key, "cart", resolve=resolve, authorize=lambda: True)
        writer.clear(key)
        assert not reader.bindings(key)
        delete_postgres_matter(second, matter_id=key)


def test_real_workbench_route_uses_postgres_and_the_same_source_fences(postgres_test_dsn, tmp_path):
    from io import BytesIO

    from fastapi.testclient import TestClient

    from case_intelligence.workbench import create_workbench_app
    from tests.test_review_tools import CleanScanner

    with psycopg.connect(postgres_test_dsn) as db:
        app = create_workbench_app(tmp_path / "work", auth_mode="test", malware_scanner=CleanScanner(),
                                   background_ingestion=False, postgres_connection=db, learned_retrieval=False)
        with TestClient(app) as client:
            response = client.post("/matters", data={"name": "Synthetic parity", "descriptor": ""},
                                   follow_redirects=False)
            slug = response.headers["location"].split("/")[2]
            bench = app.state.workbench
            assert bench.postgres_ready
            matter = bench.matter(slug, "development-taylor-morgan")
            store = bench.source_store(matter)
            doc, _ = store.store_stream("letter.txt", "text/plain", BytesIO("Café red cart".encode()))
            endpoint = f"/matters/{slug}/exact-search"
            params = {"q": "kind:text AND café ONEAR/1 C?rt"}
            response = client.get(endpoint, params=params)
            assert response.status_code == 200 and "1 source found" in response.text
            assert "0 sources found" in client.get(endpoint, params={**params, "case_sensitive": True}).text
            assert not (store.root / "verified-exact.sqlite3").exists()
            with psycopg.connect(postgres_test_dsn, autocommit=True) as observer:
                with closing(ExactIndex(connection=observer)) as projection:
                    assert projection.bindings(matter.matter_id)[doc.document_id][:2] == (doc.version_id, doc.digest)
                    store.remove(doc.document_id)
                    assert "0 sources found" in client.get(endpoint, params=params).text
                    assert not projection.bindings(matter.matter_id)
                delete_postgres_matter(observer, matter_id=matter.matter_id)


def test_each_postgres_delta_uses_one_statement_and_honors_the_callers_rollback(postgres_test_dsn):
    matter = f"ci-matter-{uuid4().hex}"
    original = source("a", "red", kind="text", role="unclassified")
    changed = source("a", "blue", kind="email", version="v2", bates="JG001–JG003")
    with (psycopg.connect(postgres_test_dsn, autocommit=True) as db,
          closing(ExactIndex(connection=db)) as index,
          patch.object(psycopg.Cursor, "execute", autospec=True, side_effect=psycopg.Cursor.execute) as one,
          patch.object(psycopg.Cursor, "executemany", autospec=True, side_effect=psycopg.Cursor.executemany) as many):
        assert index.put(matter, original)
        one.assert_called_once()
        many.assert_not_called()
        with pytest.raises(OSError), db.transaction():
            one.reset_mock()
            assert index.put(matter, changed)
            one.assert_called_once()
            many.assert_not_called()
            assert index.audit(matter, resolve=lambda _: changed)["corrupt"] == 0
            assert index.search(matter, "bates:JG002", resolve=lambda _: changed, authorize=lambda: True)["total"] == 1
            one.reset_mock()
            index.remove(matter, "a")
            one.assert_called_once()
            many.assert_not_called()
            raise OSError("cancel enclosing transaction")
        assert index.audit(matter, resolve=lambda _: original)["corrupt"] == 0
        assert index.generation(matter) == 1
        assert not index.put(matter, original)
        assert index.generation(matter) == 1
        assert index.put(matter, changed)
        index.remove(matter, "a")
        index.remove(matter, "a")
        assert index.generation(matter) == 3 and not index.bindings(matter)
        delete_postgres_matter(db, matter_id=matter)


def test_postgres_audit_uses_repeatable_read_snapshot_under_concurrent_writes(postgres_test_dsn):
    matter = f"ci-matter-{uuid4().hex}"
    docs = {f"d{i}": source(f"d{i}", f"synthetic audit record {i}") for i in range(4)}
    with (psycopg.connect(postgres_test_dsn, autocommit=True) as writer_db,
          psycopg.connect(postgres_test_dsn, autocommit=True) as reader_db,
          closing(ExactIndex(connection=writer_db)) as writer,
          closing(ExactIndex(connection=reader_db)) as reader):
        writer.put_many(matter, docs.values())
        mutated = False

        def resolve_with_concurrent_write(key):
            nonlocal mutated
            if not mutated:
                mutated = True
                writer.put(matter, source("d9", "concurrently added synthetic doc"))
                writer.remove(matter, "d0")
            return docs[key]

        report = reader.audit(matter, resolve=resolve_with_concurrent_write)
        assert mutated
        assert report["corrupt"] == 0
        assert report["orphans"] == 0
        assert report["documents"] == 4
        delete_postgres_matter(writer_db, matter_id=matter)

