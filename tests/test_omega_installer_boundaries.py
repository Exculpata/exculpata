"""Keep helper packages visible to the same name and dependency reviews."""
import ast
from graphlib import TopologicalSorter
from pathlib import Path

import pytest

from case_intelligence.legacy_names import NAME_CONTRACTS
from tests.test_rename_contract_gate import checker
from tests.test_oss_installer import ready_host as ready_host


ROOT = Path(__file__).resolve().parents[1]
ARGUMENT = "explicit legacy arguments to local callable"


@pytest.mark.parametrize("package", ["installer", "browser_acceptance"])
@pytest.mark.parametrize("statement,call", [
    ("from {package}.commands import run", "run"),
    ("from {package}.commands import run as execute", "execute"),
    ("import {package}.commands as actions", "actions.run"),
    ("import {package}.commands", "{package}.commands.run"),
    ("from {package} import commands", "commands.run"),
    ("from {package} import commands as actions", "actions.run"),
    ("from .commands import run", "run"),
    ("from . import commands", "commands.run"),
])
def test_helper_extraction_keeps_explicit_legacy_arguments_in_review(package, statement, call):
    source = (
        "from case_intelligence.legacy_names import LEGACY_STEM\n"
        f"{statement.format(package=package)}\n"
        f"{call.format(package=package)}(LEGACY_STEM)\n"
    )
    path = f"scripts/{package}/synthetic.py"
    findings = checker.scan_python(path, source, NAME_CONTRACTS)
    assert any(f.location == f"{path}:3" and ARGUMENT in f.identifier for f in findings)
    assert not checker.scan_python(path, source.replace("(LEGACY_STEM)", "('synthetic',)"), NAME_CONTRACTS)


def test_installer_modules_do_not_depend_on_entrypoint_or_form_cycles():
    modules = {p.stem: p for p in (ROOT / "scripts/installer").glob("*.py")}
    assert {"commands", "preflight", "health", "provision", "recovery", "node_paths"} <= modules.keys()
    graph = TopologicalSorter()
    for name, path in modules.items():
        dependencies = set()
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                names = [module] if module else []
                if module == "installer" or (node.level and not module):
                    names.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            for target in names:
                part = target.split(".")[-1]
                assert part != "exculpata_install" and not part.endswith("_install")
                if part in modules:
                    dependencies.add(part)
        graph.add(name, *dependencies)
    assert len(tuple(graph.static_order())) == len(modules)


def test_simulated_upgrade_rejects_unmocked_processes(tmp_path, monkeypatch, request):
    import subprocess
    import sys
    from tests.test_oss_installer import synthetic_live_update

    synthetic_live_update(tmp_path, monkeypatch, request)
    with pytest.raises(AssertionError, match="unmocked process in simulated upgrade"):
        subprocess.run([sys.executable, "-I", "-S", "-c", "pass"], check=True, timeout=5)
