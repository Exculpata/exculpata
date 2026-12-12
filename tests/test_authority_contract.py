"""Every live matter route must reach the application authority."""
import pytest

from tests.architecture_contract import authority_diagnostics, live_handlers


def test_every_installed_matter_route_reaches_authority(tmp_path):
    failures = []
    inspected = set()
    for name, source, helpers in live_handlers(tmp_path):
        inspected.add(name)
        failures.extend(authority_diagnostics(source, name, helpers))
    assert len(inspected) >= 180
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
