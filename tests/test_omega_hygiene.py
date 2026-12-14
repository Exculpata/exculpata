"""Run the configured toolchain and test the actual multipart consumer."""
from contextlib import ExitStack
from io import BytesIO
import json
from pathlib import Path
import subprocess
import tomllib

import pytest
import pytest_timeout
from python_multipart import parse_form
from ruff import find_ruff_bin
from xdist import plugin as xdist_plugin

from case_intelligence.speech_endpoint import _multipart_parts, _transcription_fields

ROOT = Path(__file__).parents[1]


def test_parallel_test_deadline_and_distribution_plugins_are_live(pytestconfig):
    assert pytestconfig.pluginmanager.get_plugin("timeout") is pytest_timeout
    assert pytestconfig.pluginmanager.get_plugin("xdist") is xdist_plugin
    assert int(pytestconfig.getini("timeout")) == 360
    assert int(pytestconfig.getini("faulthandler_timeout")) == 420


@pytest.mark.parametrize(("example", "code"), [
    ("results = []\nfor k in range(3):\n    results.append(lambda: k)\n", "B023"),
    ("def pairs(keys, values):\n    return zip(keys, values)\n", "B905"),
    ("app = missing_factory()\n", "F821"),
    ("import statistics\n", "F401"),
    ("def sample():\n    ignored = 1\n", "F841"),
])
def test_installed_ruff_rejects_new_findings_using_project_config(example, code):
    run = subprocess.run([find_ruff_bin(), "check", "--no-cache", "--output-format=json",
                          "--stdin-filename=src/synthetic.py", "-"], cwd=ROOT,
                         text=True, input=example, capture_output=True, timeout=15)
    assert run.returncode == 1, run.stderr
    assert [error["code"] for error in json.loads(run.stdout)] == [code]


def test_dependency_mappings_resolve_to_real_source_trees():
    policy = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["deptry"]
    assert not {"ignore", "per_rule_ignores", "extend_exclude"} & set(policy)
    assert "tests" not in policy["exclude"]
    roots = [ROOT, ROOT / "src", ROOT / "scripts", ROOT / "services/transcription/src",
             ROOT / "tests/network_smoke"]
    for module in policy["known_first_party"]:
        assert any((root / f"{module}.py").is_file() or
                   ((root / module).is_dir() and any((root / module).rglob("*.py")))
                   for root in roots), module


def test_recording_upload_can_be_parsed_across_small_chunk_boundaries():
    fields = _transcription_fields("synthetic")
    content_type, prefix, ending = _multipart_parts(fields, "synthetic.wav", "audio/wav")
    sample = b"RIFF\x00\xff\r\n" * 40
    body = prefix + sample + ending
    observed, files = {}, []

    def upload(file):
        opened.callback(file.close)
        file.file_object.seek(0)
        files.append((file.field_name, file.file_name, file.file_object.read()))

    def field(value):
        observed[value.field_name.decode()] = value.value.decode()

    with ExitStack() as opened:
        parse_form({"Content-Type": content_type.encode(), "Content-Length": str(len(body)).encode()},
                   BytesIO(body), field, upload, chunk_size=7)
    assert observed == fields
    assert files == [(b"file", b"synthetic.wav", sample)]


def test_dependency_audit_is_blocking(tmp_path, monkeypatch):
    from deptry.cli import cli

    results = tmp_path / "imports.json"
    monkeypatch.chdir(ROOT)
    with pytest.raises(SystemExit) as status:
        cli([".", "--json-output", str(results)])
    assert status.value.code == 0
    assert json.loads(results.read_text()) == []
