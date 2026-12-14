"""A legacy executable may launch only the authorized application."""
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from case_intelligence import review_bench, workbench


def test_review_command_keeps_loopback_port_and_workbench_authority(monkeypatch, tmp_path):
    sentinel = object()
    factory = Mock(return_value=sentinel)
    monkeypatch.setattr(workbench, "create_workbench_app", factory)
    monkeypatch.setattr(workbench, "resolve_auth_mode", lambda: "local")
    monkeypatch.setattr(review_bench, "create_app", lambda *args: pytest.fail("opened pilot UI"))
    serve = Mock()
    monkeypatch.setattr(workbench.uvicorn, "run", serve)
    monkeypatch.setattr(sys, "argv", ["case-review-bench", "--runtime", str(tmp_path)])
    review_bench.main()
    factory.assert_called_once_with(tmp_path, auth_mode="local")
    serve.assert_called_once_with(sentinel, host="127.0.0.1", port=8765, access_log=False, proxy_headers=False)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.0.2.1"])
def test_review_command_never_inherits_container_bind(monkeypatch, host):
    monkeypatch.setenv("EXCULPATA_ALLOW_CONTAINER_BIND", "1")
    monkeypatch.setattr(sys, "argv", ["case-review-bench", "--host", host])
    forbidden = Mock(side_effect=AssertionError("unauthorized listener"))
    monkeypatch.setattr(workbench.uvicorn, "run", forbidden)
    with pytest.raises(SystemExit) as error:
        review_bench.main()
    assert error.value.code == 2
    forbidden.assert_not_called()


@pytest.mark.parametrize("flag", ["0", None, "true"])
def test_pilot_fixture_cannot_mount_outside_test_runtime(tmp_path, monkeypatch, flag):
    name = "CASE_INTELLIGENCE_TEST_MODE"
    if flag is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, flag)
    with pytest.raises(RuntimeError, match="synthetic"):
        review_bench.create_app(tmp_path / "runtime")
    assert not list(tmp_path.iterdir())


def test_pilot_fixture_requires_explicit_root_even_in_tests():
    import inspect
    with pytest.raises(TypeError):
        inspect.signature(review_bench.create_app).bind()


@pytest.mark.parametrize("path", ["/matters/alpha", "/matters/alpha/sources/report?line=1",
                                  "/matters/alpha/sources/synthetic-report?page=2"])
def test_evaluation_sources_share_the_current_theme(tmp_path, path):
    with TestClient(review_bench.create_app(tmp_path / "runtime")) as client:
        page = client.get(path)
        assert page.status_code == 200
        assert 'data-theme="light"' in page.text
        assert page.text.index("theme-tokens.css?v=") < page.text.index("case-intelligence.css?v=")
        assert "review-bench." not in page.text
        assert client.get("/static/review-bench.js").status_code == 404
        assert client.get("/static/review-bench.css").status_code == 404


def test_only_one_evaluation_template_and_no_parallel_bundle():
    root = Path(review_bench.__file__).parent
    for path in ["templates/source.html", "templates/workspace.html", "static/review-bench.css",
                 "static/review-bench.js"]:
        assert not (root / path).exists(), path


@pytest.mark.parametrize("name", ["catalog.sqlite", "sources/canary.txt"])
def test_restarting_evaluation_must_preserve_foreign_records(tmp_path, name):
    root = tmp_path / "runtime"
    target = root / name
    target.parent.mkdir(parents=True)
    target.write_bytes(b"Independent synthetic archive")
    for _ in range(2):
        with TestClient(review_bench.create_app(root)) as client:
            assert client.get("/matters/alpha").status_code == 200
        assert target.read_bytes() == b"Independent synthetic archive"
        assert not list(root.glob("review-fixture-*"))


def test_runtime_symlink_rejected_before_opening_pilot(tmp_path):
    target = tmp_path / "foreign"
    target.mkdir()
    root = tmp_path / "link"
    root.symlink_to(target, target_is_directory=True)
    with pytest.raises(RuntimeError, match="symlink"):
        review_bench.create_app(root)
    assert not list(target.iterdir())
