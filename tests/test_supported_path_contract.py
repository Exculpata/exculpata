"""Reject unmediated storage and duplicate intake, search, proof and export engines."""
import pytest

from tests.architecture_contract import live_handlers, path_diagnostics


def test_workbench_uses_the_registered_implementations(tmp_path):
    failures = []
    inspected = set()
    for name, source, _ in live_handlers(tmp_path):
        inspected.add(name)
        failures.extend(path_diagnostics(source, name))
    assert len(inspected) >= 180
    assert not failures, failures


@pytest.mark.parametrize("call", [
    "db.execute(sql)", "PilotStore(path)", "WorkspaceStore(path)", "store.store_stream(raw)",
    "HybridRetriever(backend)", "parse_query(query)", "pack_proof(user_payload)",
    "export_matter_bundle(data)", "open_service_request(request)", "item.write_bytes(raw)",
    "getattr(store, 'store_stream')(raw)", "sqlite3.connect(path)",
])
def test_alternate_route_implementation_is_blocked(call):
    source = f"def route(request, slug):\n    authorized_matter(request, slug)\n    return {call}"
    assert path_diagnostics(source, "synthetic")



def test_imported_or_assigned_alias_is_not_an_escape():
    for alias in ("from search import parse_query as helper", "helper = db.execute", "helper = store.store_stream"):
        source = f"def route(request, slug):\n    {alias}\n    return helper(value)"
        assert path_diagnostics(source, "synthetic")
