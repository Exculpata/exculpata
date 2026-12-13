"""Structural acceptance and live isolation controls for the synthetic case."""
from __future__ import annotations

import ast
import importlib.util
import json
import os
from contextlib import closing
from pathlib import Path
import subprocess
import tomllib

import pytest
import yaml

from case_intelligence.matter_authority import authorize_matter, require_scope
from case_intelligence.workspace_store import WorkspaceStore
from tests import test_import_boundaries as boundaries
from tests.fixture_inventory import inventory_paths
from tests.fixture_write_policy import check_fixture_writes
from tests.omega_crucible_case import productions

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src/case_intelligence"
SNAPSHOTS = ROOT / "tests/snapshots"


@pytest.fixture(scope="module")
def graph():
    return boundaries._graph(SRC)


def test_package_is_acyclic_including_deferred_imports(graph):
    assert not [group for group in boundaries._components(graph) if len(group) > 1]
    assert json.loads((SNAPSHOTS / "import_graph.json").read_text())["cycles"] == []


def test_every_module_has_a_layer_and_no_outward_dependency(graph):
    layers = json.loads((SNAPSHOTS / "import_layers.json").read_text())
    assert set(graph) == set(layers)
    assert not boundaries._violations(graph, layers)
    assert json.loads((SNAPSHOTS / "import_graph.json").read_text())["forbidden_edges"] == []


@pytest.mark.parametrize("path,ceiling", [
    ("src/case_intelligence/workbench.py", 1200),
    ("src/case_intelligence/workspace_store.py", 900),
    ("src/case_intelligence/pilot_uploads.py", 900),
    ("src/case_intelligence/work_product_exports.py", 900),
    ("scripts/exculpata_install.py", 1200),
    ("src/case_intelligence/static/case-intelligence.js", 1000),
])
def test_contributors_cannot_regrow_composition_roots(path, ceiling):
    lines = len((ROOT / path).read_text().splitlines())
    snapshot = json.loads((SNAPSHOTS / "source_line_counts.json").read_text())
    assert 0 < lines <= snapshot[path] < ceiling


def test_browser_setup_is_shared_and_journeys_still_exist():
    scripts = ROOT / "scripts"
    journeys = list(scripts.glob("browser-accept-*.py"))
    shared = list((scripts / "browser_acceptance").rglob("*.py"))
    assert shared and len(journeys) >= 30
    assert sum(len(p.read_text().splitlines()) for p in journeys + shared) <= 14731 * 0.60


@pytest.mark.parametrize("base", ["src", "services/transcription/src"])
def test_reads_use_repository_boundaries(base):
    calls = []
    for path in (ROOT / base).rglob("*.py"):
        calls.extend((path.name, node.lineno) for node in ast.walk(ast.parse(path.read_text()))
                     if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                     and node.func.attr == "fetchall")
    assert not calls
    assert json.loads((SNAPSHOTS / "db_fetchall_counts.json").read_text()) == {}


@pytest.mark.parametrize("code", ["B023", "B905"])
def test_bug_checks_are_permanent(code):
    lint = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["ruff"]["lint"]
    assert code in {*lint["select"], *lint.get("extend-select", [])}
    assert code not in lint.get("ignore", ())


def test_crypto_used_by_transport_is_a_direct_runtime_dependency():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert any(item.startswith("cryptography") for item in project["dependencies"])


def test_default_reranker_revision_and_license():
    models = json.loads((ROOT / "config/models.json").read_text())["models"]
    row, = [model for model in models if model["role"] == "reranker"]
    assert (row["model_id"], row["revision"], row["license"]) == (
        "ibm-granite/granite-embedding-reranker-english-r2",
        "d09d3d6971b689bf9c23839e45a470874d46e13a", "Apache-2.0")


def test_old_mode_environment_switch_cannot_reactivate_a_second_ui():
    assert not [p.name for p in SRC.rglob("*.py") if "CASE_INTELLIGENCE_DEEPER_INVESTIGATION" in p.read_text()]
    assert not [p.name for p in (SRC / "templates").glob("*.html") if "review-modes" in p.read_text()]


@pytest.mark.parametrize("statement", [
    "bench.workspace.connection.execute('UPDATE workbench_fixture SET n=4')",
    "bench.workspace.connection.commit()",
    "bench.workspace.queue_media_job('synthetic')",
])
def test_prose_is_not_transaction_authority(statement):
    source = "# fixture-write: Seed ordinary synthetic rows for this test.\n" + statement
    assert check_fixture_writes(source, "tests/synthetic.py")


def test_corpus_application_bridge_is_checked():
    assert Path("scripts/corpus_product.py") in inventory_paths(ROOT)


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree", "ignored"])
def test_hidden_corpus_edits_fail_the_real_guard(tmp_path, flag):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True, timeout=10).strip()

    git("init", "-q")
    directory = tmp_path / "benchmarks/corpus"
    directory.mkdir(parents=True)
    item = directory / "source.txt"
    item.write_text("Gate")
    (tmp_path / ".gitignore").write_text("*.cache\n")
    git("add", ".")
    git("-c", "user.name=Example", "-c", "user.email=review@example.test", "commit", "-qm", "Synthetic corpus")
    if flag == "ignored":
        (directory / "extra.cache").write_text("Unexpected")
    else:
        git("update-index", flag, "benchmarks/corpus/source.txt")
        item.write_text("Altered")
    run = subprocess.run(["bash", ROOT / "scripts/corpus-write-guard.sh", "check"], cwd=tmp_path,
                         env={**os.environ, "GITHUB_SHA": git("rev-parse", "HEAD")}, timeout=12)
    assert run.returncode != 0


@pytest.mark.parametrize("network", ["services", "models", "app-egress"])
def test_internal_bridges_have_no_host_gateway(network):
    row = yaml.safe_load((ROOT / "compose.yaml").read_text())["networks"][network]
    assert row["internal"] is True
    assert row["driver_opts"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"


def test_inventory_resolves_literal_host_joins(tmp_path):
    spec = importlib.util.spec_from_file_location("network_contract", ROOT / "scripts/network-contract.py")
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)
    directory = tmp_path / "src"
    directory.mkdir()
    (directory / "service.py").write_text("host = '.'.join(('notes', 'example', 'test'))\n")
    assert any(row[2] == "host" and row[4] == "notes.example.test" for row in policy.source_inventory(tmp_path))


def test_replacement_is_a_new_revision_and_not_a_new_case():
    charge, first, second, final = productions()
    assert b"Count 2" in charge["charge.txt"]
    assert final["JG0009.pdf"].startswith(first["JG0009.pdf"])
    assert final["JG0009.pdf"].count(b"%%EOF") == 2
    assert "camera.mkv" in second and "JG0010.txt" not in first
    assert productions() == (charge, first, second, final)


@pytest.mark.parametrize("attack", ["foreign", "revoke", "reopen"])
def test_issued_authority_never_moves_between_principals_or_connections(tmp_path, attack):
    with closing(WorkspaceStore(tmp_path / "team.db")) as ws:
        a = ws.upsert_principal("preview", "elm", "Elm", "elm").principal_id
        b = ws.upsert_principal("preview", "fern", "Fern", "fern").principal_id
        mid = ws.create_matter("Juniper", "Gate logs", a).matter_id
        ws.add_member(mid, b, a)
        token = authorize_matter(ws, mid, b)
        assert require_scope(token, ws, mid, b).matter_id == mid
        with closing(WorkspaceStore(ws.path)) as other:
            if attack == "revoke":
                other.revoke_member(mid, b, a)
            with pytest.raises(PermissionError):
                require_scope(token, other if attack == "reopen" else ws, mid, a if attack == "foreign" else b)
