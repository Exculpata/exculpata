"""A replacement with an old timestamp cannot retain an old browser digest."""
from hashlib import sha256
from html.parser import HTMLParser
import os
from pathlib import Path
import shutil
import subprocess
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
import pytest

from case_intelligence import static_assets
from tests.test_browser_local_accounts import configured_app, login
from tests.workbench_assets import WORKBENCH_SCRIPTS


@pytest.mark.parametrize("replacement", ["write-in-place", "rename"])
def test_same_length_restored_timestamp_cannot_hide_a_replacement(tmp_path, monkeypatch, replacement):
    monkeypatch.setattr(static_assets, "STATIC_ROOT", tmp_path)
    monkeypatch.setattr(static_assets, "_digests", {})
    script = tmp_path / "synthetic.js"
    script.write_text("const version = 1\n")
    stamp = script.stat().st_mtime_ns
    old = static_assets.asset_version(script.name)
    next_path = script if replacement == "write-in-place" else tmp_path / "pending"
    next_path.write_text("const version = 2\n")
    os.utime(next_path, ns=(stamp, stamp))
    if script != next_path:
        os.replace(next_path, script)
    new = static_assets.asset_version(script.name)
    assert new == sha256(script.read_bytes()).hexdigest()[:static_assets.VERSION_LENGTH]
    assert old != new
    assert static_assets.static_cache_control("/static/synthetic.js", old) == "no-cache"


class Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.loaded = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and "src" in (fields := dict(attrs)):
            self.loaded.append((fields["src"], "defer" in fields))


def test_the_rendered_application_loads_each_dependency_once_in_order(tmp_path):
    app, _ = configured_app(tmp_path)
    with TestClient(app, base_url="https://localhost") as client:
        assert login(client).status_code == 303
        page = client.get("/admin/setup")
        assert page.status_code == 200
        scripts = Scripts()
        scripts.feed(page.text)
        actual = [Path(urlsplit(url).path).name for url, _ in scripts.loaded]
        expected = WORKBENCH_SCRIPTS
        assert len(set(expected)) == len(expected)
        assert [name for name in actual if name in expected] == list(expected)
        for dependency, consumer in [
            ("upload-plan.js", "upload-session.js"),
            ("assistant-actions.js", "assistant-dock.js"),
            ("source-review.js", "assistant-dock.js"),
            ("case-intelligence.js", "assistant-dock.js"),
        ]:
            assert actual.index(dependency) < actual.index(consumer)
        for url, deferred in scripts.loaded:
            name = Path(urlsplit(url).path).name
            assert deferred
            response = client.get(url)
            assert response.status_code == 200
            assert response.headers["cache-control"] == static_assets.VERSIONED_CACHE_CONTROL
            digest = sha256(response.content).hexdigest()[:static_assets.VERSION_LENGTH]
            assert url == f"/static/{name}?v={digest}"


def test_all_zero_build_scripts_have_bounded_files_and_parse_in_node():
    node = shutil.which("node")
    assert node is not None
    paths = sorted(static_assets.STATIC_ROOT.rglob("*.js"))
    assert paths
    for path in paths:
        assert 0 < len(path.read_text().splitlines()) < 1000, path.name
        subprocess.run([node, "--check", str(path)], check=True, timeout=15)


@pytest.mark.parametrize("legacy", [True, False])
def test_browser_historical_replay_owns_every_workbench_handler(monkeypatch, legacy):
    from fastapi import FastAPI
    from scripts.browser_acceptance import frontend

    assert frontend.SCRIPTS == WORKBENCH_SCRIPTS
    revision, commit = "--synthetic-argument", "e" * 40
    scripts = WORKBENCH_SCRIPTS[:1] if legacy else WORKBENCH_SCRIPTS
    bodies = {name: ("// synthetic committed " + name).encode() for name in scripts}

    def read(command, *, cwd, timeout):
        assert cwd == frontend.ROOT and 0 < timeout <= 15
        assert command[0] == "git"
        if command[1] == "rev-parse":
            assert command[2:] == ["--verify", "--end-of-options", revision + "^{commit}"]
            return (commit + "\n").encode()
        if command[1] == "ls-tree":
            assert command[2:] == ["--name-only", commit + ":src/case_intelligence/static"]
            return "\n".join(scripts).encode()
        assert command[1] == "show" and len(command) == 3
        assert command[2].startswith(commit + ":src/case_intelligence/static/")
        return bodies[command[2].rsplit("/", 1)[1]]

    monkeypatch.setattr(frontend.subprocess, "check_output", read)
    app = FastAPI()

    @app.get("/static/{name}")
    def other(name: str):
        return {"current": name}

    assert frontend.committed_frontend(app, None) is app
    with TestClient(frontend.committed_frontend(app, revision)) as client:
        for name in WORKBENCH_SCRIPTS:
            response = client.get("/static/" + name + "?v=ab12")
            assert response.status_code == 200
            assert response.content == bodies.get(name, b"")
            assert response.headers["cache-control"] == "no-store"
        assert client.get("/static/other.js").json() == {"current": "other.js"}
    scripts = WORKBENCH_SCRIPTS[1:]
    with pytest.raises(ValueError, match="Incomplete"):
        frontend.committed_frontend(app, revision)
