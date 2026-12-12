"""Shared rejection contract for checker interfaces present on main.

Rename and network source-policy adapters depend on #316 and #320; see
CODING_STANDARDS.md. This is a regression contract, not a soundness proof.
"""

import json
import importlib.util
from pathlib import Path
import subprocess
import tempfile
from textwrap import dedent

import pytest

from tests.fixture_write_policy import check_fixture_writes
from tests.test_publication_gate import publication


def _pr_body_module():
    path = Path(__file__).resolve().parents[1] / "scripts" / "check-pr-body.py"
    spec = importlib.util.spec_from_file_location("pr_body_checker", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pr_body(monkeypatch, unsupported):
    head = "not-a-sha" if unsupported else "a" * 40
    return _pr_body_module().check_body("Synthetic description", head, "main")


def _pr_body_allowance(monkeypatch, unsupported):
    allowed = "not-a-sha" if unsupported else "b1234567" * 5
    return _pr_body_module().check_body("Head: b123456", "a" * 40, "main", (allowed,))


def _fixture(monkeypatch, unsupported):
    handler = "except*" if unsupported else "except"
    source = dedent(f"""\
        from tests.fixture_write import fixture_write
        try:
            with fixture_write(bench.workspace) as connection:
                connection.execute('DELETE FROM workbench_matter')
        {handler} Exception:
            pass
    """)
    return [str(item) for item in check_fixture_writes(source, "synthetic.py")]


def _publication(monkeypatch, unsupported):
    # Only the external process is substituted; the content dispatcher, media
    # parser and byte scanner run unchanged on a synthetic response.
    payload = [] if unsupported else {"format": {"tags": {"title": "Synthetic"}}}
    monkeypatch.setattr(publication.shutil, "which", lambda name: "ffprobe")

    def probe(args, **kwargs):
        assert args[args.index("-show_entries") + 1] == "format_tags:stream_tags"
        assert args[args.index("-of") + 1] == "json"
        return subprocess.CompletedProcess(args, 0, json.dumps(payload).encode())

    monkeypatch.setattr(publication.subprocess, "run", probe)
    return [str(item) for item in publication._scan_content(
        b"synthetic-media", name="synthetic.wav", location="synthetic.wav", deny=(),
    )]


def _attribution(monkeypatch, unsupported):
    domain = b'synthetic' if unsupported else b'synthetic.invalid'
    trailer = b'Signed-off-by: Synthetic Person <person@' + domain + b'>'
    return [str(item) for item in publication._scan_bytes(
        trailer, location='git-metadata', deny=(),
        attribution_email_spans=publication._trailer_address_spans(trailer, trailer),
    )]


def _gateway_logging(monkeypatch, unsupported):
    from tests.test_gateway_nginx import ROOT, assert_gateway_logging

    template = (ROOT / "deploy/gateway/default.conf.template").read_text()
    if unsupported:
        template += "\ninclude /synthetic/unreviewed.conf;\n"
    try:
        assert_gateway_logging(template)
    except AssertionError as error:
        return [str(error)]
    return []


def _law_gate(monkeypatch, unsupported):
    from tests.test_law_gate import load_gate

    try:
        load_gate().sha("unknown" if unsupported else "a" * 40)
    except ValueError as error:
        return [str(error)]
    return []


def _canary_frame(monkeypatch, unsupported):
    from tests.test_model_canary_trap import _classify, _frame

    frame = _frame("127.0.0.1", "127.0.0.1", destination_port=29500)
    try:
        _classify(frame[:10] if unsupported else frame, "lo")
    except ValueError as error:
        return [str(error)]
    return []


def _migration_inventory(monkeypatch, unsupported):
    from tests.test_migration_inventory import MIRRORS, validate_inventory

    name = '0001_synthetic.sql'
    expression = "'migrations/sqlite/' + name" if unsupported else repr('migrations/sqlite/' + name)
    source = f"resources.files('case_intelligence').joinpath({expression}).read_text()"
    return validate_inventory(
        {directory: {name: b'SELECT 1;'} for directory in MIRRORS},
        {'synthetic.py': source},
        {'case_intelligence': ['migrations/sqlite/*.sql']},
    )


def _discovery_index_execution(monkeypatch, unsupported):
    from tests.test_discovery_review_boundaries import check_no_background_execution

    handler = "except*" if unsupported else "except"
    source = ("try:\n    pass\nexcept* Exception:\n    pass\n" if unsupported else
              f"from threading import Lock as L\nlock = L()\ntry:\n    with lock:\n        pass\n{handler} Exception:\n    pass\n")
    return check_no_background_execution(source, "synthetic.py")


def _spec_rule(monkeypatch, unsupported):
    from tools.check_spec import Report, Spec, check_import_boundary

    comparison = "!=" if unsupported else "=="
    with tempfile.TemporaryDirectory() as directory:
        repo = Path(directory)
        snapshots = repo / "tests/snapshots"
        snapshots.mkdir(parents=True)
        (snapshots / "import_layers.json").write_text('{}')
        (repo / "tests/test_boundary.py").write_text(
            '# import_layers.json\ndef _forbidden(source, target, layers):\n'
            f'    return source {comparison} target\n'
        )
        note = repo / "note.md"
        note.write_text('# Synthetic rule check\n')
        report = Report()
        check_import_boundary(Spec.load(note), repo, report)
        return [line for line in report.lines if line.startswith(("FLAG", "UNCHECKED"))]


def _matter_route(monkeypatch, unsupported):
    from tests.architecture_contract import authority_diagnostics

    receiver = "get_active_matter" if unsupported else "authorized_matter"
    return authority_diagnostics(f"def route(request, slug): return {receiver}(request, slug)", "synthetic")


def _route_registration(monkeypatch, unsupported):
    from tests.architecture_contract import InstalledRoute, authority_diagnostics

    path = "/auth/other" if unsupported else "/matters/restore-package"
    route = InstalledRoute(path, ("POST",), "synthetic", "restore", True)
    return authority_diagnostics("def restore(request): return auth_context(request)", route)


def _transaction_owner(monkeypatch, unsupported):
    from tests.architecture_contract import transaction_diagnostics

    connection = "sqlite3.connect(path)" if unsupported else "workspace.connection"
    return transaction_diagnostics(f"with workspace._lock:\n    db = {connection}", "synthetic")


def _shared_path(monkeypatch, unsupported):
    from tests.architecture_contract import path_diagnostics

    call = "parse_query(query)" if unsupported else "bench.exact_search(matter, query)"
    return path_diagnostics(f"def search(): return {call}", "synthetic")


def _architecture_syntax(monkeypatch, unsupported):
    from tests.architecture_contract import authority_diagnostics, path_diagnostics, transaction_diagnostics

    handler = "except*" if unsupported else "except"
    text = (f"def route(request, slug):\n    try:\n        return authorized_matter(request, slug)"
            f"\n    {handler} ValueError:\n        raise")
    results = [check(text, "synthetic") for check in
               (authority_diagnostics, path_diagnostics, transaction_diagnostics)]
    if unsupported:
        assert all(results)
    return [finding for row in results for finding in row]


def _archive_coverage(monkeypatch, unsupported):
    from case_intelligence.matter_archive_schema import coverage_manifest
    from tests.architecture_contract import provenance_diagnostics

    manifest = coverage_manifest()
    if unsupported:
        manifest["workbench_unreviewed_derivative"] = {}
    return provenance_diagnostics(manifest)


@pytest.mark.parametrize("check,helper", [
    pytest.param(_route_registration, "InstalledRoute", id="unknown-route"),
    pytest.param(_matter_route, "authorized_matter", id="unqualified-matter"),
    pytest.param(_transaction_owner, "matter_unit_of_work", id="split-transaction"),
    pytest.param(_shared_path, "registered workbench service", id="shadow-parser"),
    pytest.param(_architecture_syntax, "matter_unit_of_work", id="unknown-architecture-syntax"),
    pytest.param(_archive_coverage, "coverage_manifest", id="unknown-export"),
    pytest.param(_discovery_index_execution, "stored_index.rebuild.Service.advance", id="discovery-index-execution"),
    pytest.param(_migration_inventory, "validate_inventory", id="migration-computed-name"),
    pytest.param(_spec_rule, "load_forbidden", id="spec-rule-unsupported-comparison"),
    pytest.param(_attribution, "parse_attribution_address", id="publication-malformed-attribution-address"),
    pytest.param(_canary_frame, "classify_frame", id="canary-unsupported-frame"),
    pytest.param(_law_gate, "run", id="law-gate-invalid-sha"),
    pytest.param(_pr_body, "check_body", id="pr-body-invalid-head"),
    pytest.param(_pr_body_allowance, "check_body", id="pr-body-invalid-allowance"),
    pytest.param(_gateway_logging, "assert_gateway_logging", id="gateway-unreviewed-include"),
    pytest.param(_fixture, "fixture_write", id="fixture-python-exception-group"),
    pytest.param(_publication, "_scan_media", id="publication-non-object-metadata"),
])
def test_unmodeled_input_is_rejected_with_supported_helper(check, helper, monkeypatch):
    assert check(monkeypatch, False) == [], "supported control must remain accepted"
    findings = check(monkeypatch, True)
    assert findings, "checker silently accepted the selected unmodeled input"
    assert any("unsupported" in item and helper in item for item in findings), findings
