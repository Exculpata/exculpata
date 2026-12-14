"""Negative controls for the zero-debt import boundary."""
from __future__ import annotations

import pytest

from tests.test_import_boundaries import _check, _graph, _synthetic_baseline, _write_module


@pytest.mark.parametrize("case", ["self", "deferred", "typing", "absolute"])
def test_a_cycle_fails_even_if_recopied_to_the_snapshot(tmp_path, case):
    sample = tmp_path / "sample"
    _write_module(sample, "left", {
        "self": "from . import left\n",
        "deferred": "def run():\n    from .right import value\n",
        "typing": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from . import right\n",
        "absolute": "import sample.right as connected\n",
    }[case])
    _write_module(sample, "right", "from .left import value\n")
    layers = {"sample.left": "core.storage", "sample.right": "core.access"}
    with pytest.raises(AssertionError, match="import cycle"):
        _check(sample, layers, _synthetic_baseline(sample, layers))


@pytest.mark.parametrize("source,target", [
    ("core.storage", "app_shell"), ("core.access", "modules.insight"),
    ("modules.insight", "modules.retrieval"), ("modules.answers", "evals"),
    ("modules.retrieval", "app_shell"),
])
def test_a_rebaselined_forbidden_edge_cannot_pass(tmp_path, source, target):
    sample = tmp_path / "sample"
    _write_module(sample, "left", "from .right import value\n")
    _write_module(sample, "right", "value=0\n")
    layers = {"sample.left": source, "sample.right": target}
    with pytest.raises(AssertionError, match="forbidden import"):
        _check(sample, layers, _synthetic_baseline(sample, layers))


def test_mixed_package_members_keep_the_references_to_the_initializer(tmp_path):
    sample = tmp_path / "sample"
    _write_module(sample, "__init__", "value=1\n")
    _write_module(sample, "left", "from . import right, value\n")
    _write_module(sample, "right")
    assert _graph(sample)["sample.left"] == {"sample", "sample.right"}


@pytest.mark.parametrize("source", [
    'from importlib import import_module as load\nload("sample.right")',
    'import importlib as modules\nmodules.import_module(".right", __package__)',
    'def run(name):\n    return __import__(name)',
])
def test_runtime_imports_cannot_hide_package_members(tmp_path, source):
    sample = tmp_path / "sample"
    _write_module(sample, "left", source)
    _write_module(sample, "right")
    with pytest.raises(AssertionError, match="explicit import"):
        _graph(sample)
