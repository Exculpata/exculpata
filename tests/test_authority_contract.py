"""Every installed route must meet its authority and mutation requirements."""
import pytest

from tests.architecture_contract import authority_diagnostics, live_handlers


@pytest.mark.parametrize("diagnostics", [False, True])
def test_every_installed_route_reaches_authority(tmp_path, monkeypatch, diagnostics):
    monkeypatch.setenv("CASE_INTELLIGENCE_ACCEPTANCE_DIAGNOSTICS", "1" if diagnostics else "0")
    failures = []
    inspected = set()
    for name, source, helpers in live_handlers(tmp_path, check_sessions=True):
        inspected.add(name)
        failures.extend(authority_diagnostics(source, name, helpers))
    assert len(inspected) >= 240 + diagnostics
    assert not failures, failures


@pytest.mark.parametrize("body", [
    "return workspace.get_active_matter(slug)",
    "return workspace.get_matter_by_id(slug)",
    "return AuthorizedMatterScope(slug, request.user)",
    "return authorized_matter(request, 'another')",
    "return authorized_matter(request, slug) if False else workspace.get_active_matter(slug)",
    "return authorized_matter(fake, slug)",
    "return proxy.authorized_matter(request, slug)",
    "return authorized_matter(request, slug) if False else leak()",
    "def hidden(): return authorized_matter(request, slug)\n    return leak()",
    "authorized_matter = spoof\n    return authorized_matter(request, slug)",
    "authorized_matter(request, slug)\n    return workspace.get_matter_by_id(cross_matter)",
    "return leak()\n    authorized_matter(request, slug)",
    "return locals()['authorized_matter'](request, slug)",
])
def test_missing_or_untrusted_authority_is_rejected(body):
    text = f"def inspect(request, slug):\n    {body}"
    assert authority_diagnostics(text, "synthetic")


def test_helper_reachability_requires_a_real_call():
    source = "def route(request, slug):\n    return page(request, slug)"
    helper = "def page(request, slug):\n    return authorized_matter(request, slug)"
    assert authority_diagnostics(source, "synthetic", {"page": helper}) == []
    assert authority_diagnostics(source, "synthetic", {"page": source})


def test_every_installed_route_has_an_authority_class(tmp_path, monkeypatch):
    from collections import Counter

    monkeypatch.delenv("CASE_INTELLIGENCE_ACCEPTANCE_DIAGNOSTICS", raising=False)
    handlers = list(live_handlers(tmp_path))
    assert len(handlers) >= 240
    scopes = Counter(route.scope for route, _, _ in handlers)
    assert set(scopes) == {"matter", "admin", "authenticated", "public"}
    assert scopes["matter"] >= 206
    assert any(route.path == "/matters/restore-package" and route.scope == "authenticated"
               for route, _, _ in handlers)


def test_installed_authority_rejects_missing_guards(tmp_path):
    from dataclasses import replace

    by_name = {route.name: (route, source, helpers) for route, source, helpers in live_handlers(tmp_path)}
    for handler in ("reopen_package", "administrator_cleanup_uploads", "add_member_source"):
        route, source, helpers = by_name[handler]
        assert authority_diagnostics(source, route, helpers) == []
        assert authority_diagnostics(source, replace(route, csrf=False), helpers)
        assert authority_diagnostics("def unsafe(request, slug): return expose()", route, helpers)
    route, source, helpers = by_name["reopen_package"]
    for invalid in ("auth_context = spoof\n    return auth_context(request)", "return proxy.auth_context(request)",
                    "return expose()\n    auth_context(request)", "return auth_context(other)"):
        assert authority_diagnostics(f"def route(request):\n    {invalid}", route, helpers)
    route, source, helpers = by_name["administrator_console"]
    assert authority_diagnostics(source.replace("if not context.is_administrator:", "if False:"), route, helpers)
    route, source, helpers = by_name["administrator_set_matter_retention"]
    assert authority_diagnostics(source.replace("if not context.is_administrator:", "if False:"), route, helpers)
    assert authority_diagnostics(source.replace("authorized_matter(", "get_active_matter("), route, helpers)
    for handler in ("login", "local_login"):
        route, source, helpers = by_name[handler]
        assert authority_diagnostics(source.replace("valid_login_challenge", "accept"), route, helpers)
    route, source, helpers = by_name["login_page"]
    assert authority_diagnostics(source, replace(route, path="/auth/login/other"), helpers)
    assert authority_diagnostics(source, replace(route, methods=("DELETE",)), helpers)
