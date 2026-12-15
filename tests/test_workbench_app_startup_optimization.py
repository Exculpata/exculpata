"""Synthetic regressions for Slice 5 FastAPI route schema blueprint caching."""
from __future__ import annotations

import re

from fastapi import Depends, FastAPI, Form, Header, Query, Security
from fastapi.routing import APIRoute
from fastapi.security import SecurityScopes
from fastapi.testclient import TestClient

import case_intelligence.app_context as app_context_mod
from case_intelligence.app_context import _ROUTE_BLUEPRINT_CACHE, CachedSchemaAPIRoute
from case_intelligence.managed_storage import StoragePolicy
from case_intelligence.workbench import create_workbench_app


def _hidden_input(html: str, name: str) -> str:
    match = re.search(rf'name="{re.escape(name)}"[^>]*value="([^"]+)"', html)
    if match is None:
        match = re.search(rf'value="([^"]+)"[^>]*name="{re.escape(name)}"', html)
    assert match is not None, f"Expected hidden input {name!r} in HTML form"
    return match.group(1)


def _preview_login(client: TestClient) -> str:
    login_page = client.get("/auth/login")
    assert login_page.status_code == 200
    challenge = _hidden_input(login_page.text, "login_challenge")
    subject = _hidden_input(login_page.text, "identity_subject")
    signed_in = client.post(
        "/auth/login",
        data={"identity_subject": subject, "login_challenge": challenge, "next": "/"},
        follow_redirects=True,
    )
    assert signed_in.status_code == 200
    return _hidden_input(signed_in.text, "csrf_token")


def test_cached_workbench_apps_are_strictly_isolated(tmp_path):
    app_a = create_workbench_app(
        tmp_path / "app_a",
        auth_mode="preview",
        background_ingestion=False,
        learned_retrieval=False,
        storage_policy=StoragePolicy(reserve_bytes=0),
    )
    app_b = create_workbench_app(
        tmp_path / "app_b",
        auth_mode="preview",
        background_ingestion=False,
        learned_retrieval=False,
        storage_policy=StoragePolicy(reserve_bytes=0),
    )
    try:
        # Confirm blueprint cache is actively populated for workbench routes.
        assert len(_ROUTE_BLUEPRINT_CACHE) >= 225

        with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
            csrf_a = _preview_login(client_a)
            csrf_b = _preview_login(client_b)
            assert csrf_a != csrf_b

            # App A's CSRF token must be rejected by App B (proves require_csrf closure is rebound).
            bad_post = client_b.post(
                "/matters",
                data={"name": "Cross App Leak", "descriptor": "", "csrf_token": csrf_a},
                follow_redirects=False,
            )
            assert bad_post.status_code == 403

            # Creating a matter in App A must only appear in App A's WorkspaceStore, never App B's.
            created = client_a.post(
                "/matters",
                data={"name": "Alpha Isolated Matter", "descriptor": "synthetic", "csrf_token": csrf_a},
                follow_redirects=False,
            )
            assert created.status_code in (302, 303)
            assert "Alpha Isolated Matter" in client_a.get("/").text
            assert "Alpha Isolated Matter" not in client_b.get("/").text

            # Verify every cached route's endpoint closure is distinct between App A and App B.
            routes_a = {r.path: r for r in app_a.routes if isinstance(r, APIRoute)}
            routes_b = {r.path: r for r in app_b.routes if isinstance(r, APIRoute)}
            assert routes_a["/matters"].endpoint is not routes_b["/matters"].endpoint
            assert routes_a["/matters"].dependant.call is routes_a["/matters"].endpoint
            assert routes_b["/matters"].dependant.call is routes_b["/matters"].endpoint
    finally:
        app_a.state.workbench.close()
        app_b.state.workbench.close()


def test_cached_route_dependency_overrides_and_fail_closed_fallback():
    def build_mini_app(tag: str) -> tuple[FastAPI, object]:
        app = FastAPI()
        app.router.route_class = CachedSchemaAPIRoute

        def get_tag() -> str:
            return tag

        def inner_dep() -> str:
            return f"inner-{tag}"

        def nested_dep(val: str = Depends(inner_dep)) -> str:
            return f"nested-{val}"

        @app.post("/cached")
        def cached_endpoint(
            items: list[str] = Form(default=[]),
            resolved: str = Depends(get_tag),
        ):
            items.append(resolved)
            return {"items": items, "tag": resolved}

        @app.get("/nested")
        def nested_endpoint(resolved: str = Depends(nested_dep)):
            return {"resolved": resolved}

        @app.post("/nonempty-mutable")
        def mutable_endpoint(items: list[str] = Form(default=["seed"])):
            items.append(tag)
            return {"items": items}

        return app, get_tag

    app1, dep1 = build_mini_app("one")
    app2, _dep2 = build_mini_app("two")

    # Override dependency on app1 only; app2 must stay unaffected.
    app1.dependency_overrides[dep1] = lambda: "overridden"

    with TestClient(app1) as c1, TestClient(app2) as c2:
        assert c1.post("/cached", data={}).json() == {"items": ["overridden"], "tag": "overridden"}
        assert c2.post("/cached", data={}).json() == {"items": ["two"], "tag": "two"}
        # Empty-list default must remain unmutated across requests on cached routes.
        assert c2.post("/cached", data={}).json() == {"items": ["two"], "tag": "two"}
        # Nested Depends and non-empty mutable defaults fail closed and remain isolated.
        assert c1.get("/nested").json() == {"resolved": "nested-inner-one"}
        assert c2.get("/nested").json() == {"resolved": "nested-inner-two"}
        assert c1.post("/nonempty-mutable", data={}).json() == {"items": ["seed", "one"]}
        assert c2.post("/nonempty-mutable", data={}).json() == {"items": ["seed", "two"]}


def test_cached_route_soundness_for_security_scopes_headers_aliases_and_descriptions():
    def build_variant(
        *,
        dep_default: str,
        sec_scope: str,
        dep_scope: str,
        convert_underscores: bool,
        val_alias: str,
        explicit_desc: str | None,
        flag_default: object,
    ) -> FastAPI:
        app = FastAPI()
        app.router.route_class = CachedSchemaAPIRoute

        def param_dep(item: str = Query(default=dep_default)) -> str:
            return item

        def check_scopes(scopes: SecurityScopes) -> list[str]:
            return list(scopes.scopes)

        def scoped_dep():
            yield dep_scope

        @app.get("/dep-default")
        def dep_default_ep(val: str = Depends(param_dep)):
            return {"val": val}

        @app.get("/sec")
        def sec_ep(scopes: list[str] = Security(check_scopes, scopes=[sec_scope])):
            return {"scopes": scopes}

        @app.get("/dep-scope")
        def dep_scope_ep(val: str = Depends(scoped_dep, scope=dep_scope)):
            return {"val": val}

        @app.get("/hdr")
        def hdr_ep(x_custom: str = Header(default="missing", convert_underscores=convert_underscores)):
            return {"x_custom": x_custom}

        @app.get("/alias")
        def alias_ep(val: str = Query(default="none", validation_alias=val_alias)):
            return {"val": val}

        @app.get("/desc", description=explicit_desc)
        def desc_ep():
            """Docstring description."""
            return {"ok": True}

        @app.get("/bool-int")
        def bool_int_ep(flag: int | bool = Query(default=flag_default)):
            return {"flag": flag, "type": type(flag).__name__}

        return app

    app1 = build_variant(
        dep_default="from_app_1",
        sec_scope="read",
        dep_scope="function",
        convert_underscores=True,
        val_alias="alpha",
        explicit_desc="Custom App 1 description",
        flag_default=False,
    )
    app2 = build_variant(
        dep_default="from_app_2",
        sec_scope="admin",
        dep_scope="request",
        convert_underscores=False,
        val_alias="beta",
        explicit_desc=None,
        flag_default=0,
    )

    with TestClient(app1) as c1, TestClient(app2) as c2:
        assert c1.get("/dep-default").json() == {"val": "from_app_1"}
        assert c2.get("/dep-default").json() == {"val": "from_app_2"}
        assert c1.get("/sec").json() == {"scopes": ["read"]}
        assert c2.get("/sec").json() == {"scopes": ["admin"]}
        assert c1.get("/hdr", headers={"x-custom": "dash", "x_custom": "under"}).json() == {"x_custom": "dash"}
        assert c2.get("/hdr", headers={"x-custom": "dash", "x_custom": "under"}).json() == {"x_custom": "under"}
        assert c1.get("/alias?alpha=1&beta=2").json() == {"val": "1"}
        assert c2.get("/alias?alpha=1&beta=2").json() == {"val": "2"}
        assert c1.get("/bool-int").json() == {"flag": False, "type": "bool"}
        assert c2.get("/bool-int").json() == {"flag": 0, "type": "int"}

    route1_scope = next(r for r in app1.routes if isinstance(r, APIRoute) and r.path == "/dep-scope")
    route2_scope = next(r for r in app2.routes if isinstance(r, APIRoute) and r.path == "/dep-scope")
    assert route1_scope.dependant.dependencies[0].scope == "function"
    assert route2_scope.dependant.dependencies[0].scope == "request"

    route1_desc = next(r for r in app1.routes if isinstance(r, APIRoute) and r.path == "/desc")
    route2_desc = next(r for r in app2.routes if isinstance(r, APIRoute) and r.path == "/desc")
    assert route1_desc.description == "Custom App 1 description"
    assert route2_desc.description == "Docstring description."


def test_cached_workbench_openapi_matches_uncached_routes(tmp_path, monkeypatch):
    # First build with caching disabled to obtain a genuinely uncached OpenAPI baseline.
    with app_context_mod._ROUTE_BLUEPRINT_LOCK:
        _ROUTE_BLUEPRINT_CACHE.clear()
    monkeypatch.setattr(app_context_mod, "_MAX_ROUTE_BLUEPRINTS", 0)
    app_uncached = create_workbench_app(
        tmp_path / "uncached",
        auth_mode="preview",
        background_ingestion=False,
        learned_retrieval=False,
        storage_policy=StoragePolicy(reserve_bytes=0),
    )
    assert len(_ROUTE_BLUEPRINT_CACHE) == 0

    # Re-enable cache, populate on app_warm, and serve from cache on app_cached.
    monkeypatch.setattr(app_context_mod, "_MAX_ROUTE_BLUEPRINTS", 1024)
    app_warm = create_workbench_app(
        tmp_path / "warm",
        auth_mode="preview",
        background_ingestion=False,
        learned_retrieval=False,
        storage_policy=StoragePolicy(reserve_bytes=0),
    )
    assert len(_ROUTE_BLUEPRINT_CACHE) >= 225
    app_cached = create_workbench_app(
        tmp_path / "cached",
        auth_mode="preview",
        background_ingestion=False,
        learned_retrieval=False,
        storage_policy=StoragePolicy(reserve_bytes=0),
    )
    try:
        assert app_cached.openapi() == app_uncached.openapi()
    finally:
        app_uncached.state.workbench.close()
        app_warm.state.workbench.close()
        app_cached.state.workbench.close()
