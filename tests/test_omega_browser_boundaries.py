"""Protect driver ownership and the narrow navigation API across the journey library."""
from pathlib import Path
from types import SimpleNamespace
import os
import runpy

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


@pytest.mark.parametrize("code", [
    "from browser_acceptance import Browser\nb = Browser(args)\nb.refresh()",
    "from browser_acceptance.runtime import Browser as C\ns = C(args)\ns.get(path)",
    "from browser_acceptance import serve\nwith serve(app, args) as host:\n host.browser().get(url)",
    "from browser_acceptance.runtime import serve as start\nwith start(app,args) as h:\n d=h.browser()\n d.refresh()",
    "from browser_acceptance import Browser\ndef run(d: Browser):\n d.get(path)",
    "from browser_acceptance import Browser\nb=Browser(args)\nb.wait.until(lambda x:x.refresh())",
    "from selenium.webdriver import Chrome\nclass S(Chrome):\n def unsafe(self): self.get(path)",
    "from selenium import webdriver\nclass C(webdriver.Chrome): pass\nC().refresh()",
    "from selenium.webdriver import Chrome\ndef check(d:Chrome): d.refresh()",
    "from selenium import webdriver\nwith webdriver.Chrome() as session:\n session.get(url)",
    "from browser_acceptance.runtime import Browser\ndef review(d: Browser | None): d.get(path)",
    "import browser_acceptance.runtime as r\nwith r.serve(app) as host:\n host.drivers[0].get(path)",
    "from browser_acceptance.runtime import serve\nwith serve(app) as host:\n a,b=host.browser(),host.browser()\n a.get(path)",
    "from browser_acceptance.runtime import Browser\ndef read(driver: Browser): driver.wait.until(lambda d: d.get(url))",
])
def test_navigation_rejects_raw_shared_driver_calls(code):
    lint = runpy.run_path(str(SCRIPTS / "browser_navigation_lint.py"))
    assert lint["navigation_violations"](code)


@pytest.mark.parametrize("source", [
    "scripts/browser_acceptance/nested/navigation.py",
    "scripts/browser-accept-future.py",
])
def test_browser_fixture_sources_cannot_bypass_the_write_inventory(tmp_path, source):
    from tests.fixture_inventory import check_repository_fixtures

    path = tmp_path / source
    path.parent.mkdir(parents=True)
    path.write_text("bench.workspace.queue_media_job('synthetic')\n")
    issues = check_repository_fixtures(tmp_path)
    assert any(issue.filename == source and "fixture_write" in issue.rule for issue in issues)


@pytest.mark.parametrize("filename", ["browser_acceptance/nested/helper.py", "browser_case_exit.py"])
def test_shared_helpers_cannot_escape_navigation_scan(tmp_path, monkeypatch, filename):
    from tests import test_browser_acceptance_runner as runner

    target = tmp_path / "scripts" / filename
    target.parent.mkdir(parents=True)
    target.write_text("from selenium import webdriver\nwebdriver.Chrome().refresh()\n")
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    with pytest.raises(AssertionError, match=target.name):
        runner.test_browser_journeys_use_supported_navigation_helper()


def test_journey_support_fixtures_trigger_browser_ci():
    scope = runpy.run_path(str(SCRIPTS / "classify-quality-change.py"))
    assert scope["browser_path"](b"tests/workbench_assets.py")
    assert scope["browser_path"](b"tests/new_scenarios.py")
    assert scope["browser_path"](b"tests/fixtures/new_scenarios.py")


def test_synthetic_exit_waits_for_first_chrome_navigation(monkeypatch):
    from unittest.mock import Mock
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from browser_case_exit import BrowserPage
    from selenium.common.exceptions import NoSuchElementException

    driver = Mock(base="http://127.0.0.1:12345")
    driver.find_element.side_effect = NoSuchElementException("No initial Chrome document")
    page = BrowserPage(driver, "http://127.0.0.1:12345")
    driver.go.side_effect = TimeoutError("navigation stalled")
    with pytest.raises(TimeoutError, match="navigation stalled"):
        page.go("/matters/new")
    driver.go.assert_called_once_with("/matters/new", readiness_timeout=60)
    driver.get.assert_not_called()


@pytest.fixture
def runtime(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from browser_acceptance import runtime
    return runtime


@pytest.mark.parametrize("mode", ["symlink", "occupied", "file"])
def test_outcomes_cannot_overwrite_artifacts(tmp_path, runtime, mode):
    artifact = tmp_path / "artifacts"
    existing = tmp_path / "previous"
    existing.mkdir()
    if mode == "symlink":
        artifact.symlink_to(existing, target_is_directory=True)
    elif mode == "occupied":
        artifact.mkdir()
        (artifact / "evidence.txt").write_text("prior observation")
    else:
        artifact.write_text("prior observation")
    with pytest.raises(ValueError):
        runtime.prepare_output(artifact)
    assert not list(existing.iterdir())
    if mode != "symlink":
        assert (artifact / "evidence.txt" if artifact.is_dir() else artifact).read_text() == "prior observation"


def test_driver_configuration_never_inherits_matter_settings(tmp_path, runtime, monkeypatch):
    value = "synthetic-must-not-be-used"
    monkeypatch.setenv("CASE_INTELLIGENCE_POSTGRES_DSN", value)
    monkeypatch.setenv("CASE_REVIEW_RUNTIME_ROOT", value)
    args = runtime.arguments(["--chrome-binary", "/synthetic/chrome", "--chromedriver",
                             "/synthetic/driver", "--output", str(tmp_path / "out")])
    assert "CASE_INTELLIGENCE_POSTGRES_DSN" not in os.environ
    assert "CASE_REVIEW_RUNTIME_ROOT" not in os.environ
    assert os.environ["CASE_INTELLIGENCE_TEST_MODE"] == "1"
    assert os.environ["CASE_INTELLIGENCE_STORAGE_RESERVE_GIB"] == "0"
    assert args.output == tmp_path / "out"


def test_failed_second_driver_shutdown_also_reaps_first_and_server(tmp_path, runtime, monkeypatch):
    stopped, drivers = [], []

    class Stub:
        def __init__(self, *args, **kwargs):
            drivers.append(self)

        def quit(self):
            stopped.append(self)
            if self is drivers[1]:
                raise RuntimeError("synthetic driver shutdown")

    async def app(scope, receive, send):
        assert scope["type"] == "lifespan"
        assert (await receive())["type"] == "lifespan.startup"
        await send({"type": "lifespan.startup.complete"})
        assert (await receive())["type"] == "lifespan.shutdown"
        stopped.append("server")
        await send({"type": "lifespan.shutdown.complete"})

    monkeypatch.setattr(runtime, "Browser", Stub)
    with pytest.raises(RuntimeError, match="synthetic driver shutdown"):
        with runtime.serve(app, SimpleNamespace(output=tmp_path)) as host:
            host.browser()
            host.browser()
            assert host.base.startswith("http://127.0.0.1:")
    assert stopped == [drivers[1], drivers[0], "server"]
    assert not host.thread.is_alive()
    assert host.listener.fileno() == -1


@pytest.mark.parametrize("outcome", ["incomplete", "failed", "lost-driver", "finished"])
def test_shared_journey_receipt_is_fail_closed(tmp_path, runtime, outcome):
    import json
    from unittest.mock import Mock

    driver = Mock(page_source="<title>Generated</title>")
    if outcome == "lost-driver":
        driver.save_screenshot.side_effect = OSError("synthetic screenshot failure")
    parent = runtime.Loopback(None, SimpleNamespace(output=tmp_path))
    parent.drivers.append(driver)
    report = {"synthetic_only": True, "checks": ["start"]}
    if outcome == "finished":
        with parent.record(report, html=True):
            report.update(passed=True)
    else:
        with pytest.raises(AssertionError, match="complete receipt" if outcome == "incomplete" else "earlier defect"):
            with parent.record(report, html=True):
                if outcome != "incomplete":
                    report["passed"] = True
                    raise AssertionError("earlier defect")
    saved = json.loads((tmp_path / "receipt.json").read_text())
    assert saved["checks"] == ["start"]
    assert saved["passed"] is (outcome == "finished")
    if outcome == "finished":
        assert not (tmp_path / "failure.html").exists()
        driver.save_screenshot.assert_not_called()
    else:
        assert saved["error"]["type"] == "AssertionError"
        assert (tmp_path / "failure.html").read_text() == driver.page_source
        assert ("screenshot_error" in saved) is (outcome == "lost-driver")

def test_initial_empty_document_cannot_count_as_a_completed_navigation(runtime, monkeypatch):
    from selenium.common.exceptions import StaleElementReferenceException
    from unittest.mock import Mock
    from selenium.webdriver.support.ui import WebDriverWait
    import browser_navigation as navigation

    target = "http://127.0.0.1:12345/"
    driver, root = Mock(), Mock()
    driver.capabilities = {"pageLoadStrategy": "none"}
    root.is_enabled.side_effect = StaleElementReferenceException()
    snapshots = iter((None, root))
    driver.execute_script.side_effect = lambda _, *args: (
        [next(snapshots), "data:,", target] if args else "complete")
    monkeypatch.setattr(navigation, "WebDriverWait", lambda d, t: WebDriverWait(d, t, poll_frequency=0.001))
    navigation.navigate_to(driver, target, diagnostics=None)
    root.is_enabled.assert_called_once()
    driver.get.assert_called_once_with(target)


def test_slow_requests_are_released_individually_after_their_assertions():
    """Exercise the actual in-page fetch wrapper with a fake clock and no network."""
    import ast
    import subprocess

    script = (SCRIPTS / "browser-accept-assistant-dock.py").read_text()
    tree = ast.parse(script)
    hold, = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "hold"]
    body = ast.literal_eval(hold.body[0].value.args[0])
    result = subprocess.run(["node", "-e", r"""
        const assert = require("node:assert/strict");
        global.window = {};
        let calls = [];
        window.fetch = async function (url, init) {
          assert.equal(this, window);
          calls.push([url, init]);
          return init.id;
        };
        global.setTimeout = () => assert.fail("An elapsed delay cannot authorize release");
        const saved = window.fetch;
        Function(process.argv[1])("/questions/save$", 2);
        (async function () {
          const first = window.fetch("/a/questions/save", {id: 1});
          assert.equal(await window.fetch("/status", {id: 0}), 0);
          const second = window.fetch("/b/questions/save", {id: 2});
          assert.equal(window.fetch, saved);
          assert.equal(window.__blocked.length, 2);
          assert.deepEqual(calls, [["/status", {id: 0}]]);
          window.__blocked.shift()();
          assert.equal(await first, 1);
          assert.deepEqual(calls.at(-1), ["/a/questions/save", {id: 1}]);
          assert.equal(window.__blocked.length, 1);
          window.__blocked.shift()();
          assert.equal(await second, 2);
          assert.deepEqual(calls.at(-1), ["/b/questions/save", {id: 2}]);
          assert.equal(calls.length, 3);
          console.log("both complete");
        })().catch(error => { console.error(error); process.exitCode = 1; });
    """, body], check=True, text=True, timeout=10, stdout=subprocess.PIPE)
    assert result.stdout.strip() == "both complete"


def test_screenshot_cannot_be_saved_before_layout_checks(runtime):
    captured = []
    standin = SimpleNamespace(output=ROOT, save_screenshot=lambda path: captured.append(path) or True)
    def overflow():
        raise AssertionError("overflow")

    with pytest.raises(AssertionError, match="overflow"):
        runtime.Browser.screenshot(standin, "refused.png", check=overflow)
    assert captured == []
    runtime.Browser.screenshot(standin, "ready.png", check=lambda: captured.append("checked"))
    assert captured == ["checked", str(ROOT / "ready.png")]
