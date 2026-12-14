"""Named composition roots stay below their ratchets even after decomposition."""
import pytest

from tests.test_source_size_ratchet import _source_size_failures

LIMITS = {
    "src/case_intelligence/workbench.py": 1200,
    "src/case_intelligence/workspace_store.py": 900,
    "src/case_intelligence/pilot_uploads.py": 900,
    "src/case_intelligence/work_product_exports.py": 900,
    "scripts/exculpata_install.py": 1200,
    "src/case_intelligence/static/case-intelligence.js": 1000,
}


@pytest.mark.parametrize("path,cap", LIMITS.items())
@pytest.mark.parametrize("scenario", ["one-line-growth", "omitted", "raised-ceiling"])
def test_composition_limit_does_not_revert_to_package_limit(path, cap, scenario):
    if scenario == "one-line-growth":
        current, baseline = {path: 701}, {path: 700}
    elif scenario == "omitted":
        current, baseline = {path: 700}, {}
    else:
        current, baseline = {path: cap}, {path: cap}
    failures = _source_size_failures(current, baseline)
    assert any(path in failure for failure in failures)


@pytest.mark.parametrize("path", [
    "src/case_intelligence/static/assistant.js",
    "src/case_intelligence/static/parts/source.js",
    "scripts/installer/commands.py",
    "scripts/browser_acceptance/common.py",
])
def test_new_child_does_not_become_the_next_monolith(path):
    cap = 1000 if path.endswith(".js") else 1200
    assert not _source_size_failures({path: cap - 1}, {})
    assert _source_size_failures({path: cap}, {})
