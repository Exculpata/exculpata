# Severe Optimization — Slice 5: FastAPI Route Schema Blueprint Caching for Workbench Startup

## Kickoff

- **Goal (restated in our own words):** Eliminate the redundant per-instance Pydantic `TypeAdapter` and `Dependant` recompilation inside `create_workbench_app()` so warm workbench instantiation drops from ~830 ms to < 100 ms (~10x–20x faster) while preserving strict per-app runtime isolation, CSRF/authority dependency bindings, `dependency_overrides`, and OpenAPI parity (`docs/IDEAL.md` A1–A3, L1–L3, E1–E4). User-visible outcome: restarting the workbench server, spawning isolated test apps, and running local verification workflows become dramatically faster with zero behavioral changes.
- **Expected files to touch:**
  - `src/case_intelligence/workbench.py`
  - `tests/test_workbench_app_startup_optimization.py`
- **Acceptance check:**
  - `create_workbench_app_warm_ms` drops from ~939 ms (`main`) / ~829 ms (after Slice 1) to ~114 ms (>= 7x–8x faster, >= 225 cached route blueprints).
  - Two concurrently created `create_workbench_app()` instances against separate runtime directories maintain complete isolation across routes, CSRF dependencies, matters, and `dependency_overrides`.
  - OpenAPI schemas generated from cached and uncached `create_workbench_app()` builds match identically.
  - Routes with nested `Depends`, mutable/unhashable defaults, or non-function endpoints fail closed and fall back to standard `APIRoute.__init__`.
  - `make compile`, `make fixture-check`, `make network-contract`, `scripts/rename_contract_check.py`, `ruff check`, and workbench HTTP/auth/CSRF/lifecycle/import-boundary tests all pass.
- **Issue link:** User-directed multi-slice optimization campaign Wave 2 (aligned with `VISION.md` and `docs/IDEAL.md`).

## Problem

`cProfile` of warm `create_workbench_app()` (after Slice 1 SQLite startup optimization) shows **~829 ms** wall time (949,352 function calls):
- `fastapi.dependencies.utils.get_dependant`: **782 ms** (421 calls across 235 `APIRoute`s)
  - `analyze_param` -> `create_model_field` -> `pydantic.TypeAdapter.__init__`: **1,157 compilations** (665 ms)
  - `create_body_model` -> `pydantic.create_model`: **83 dynamic Pydantic models** (123 ms)
  - `inspect.signature` / `get_typed_signature`: **656 calls** (132 ms)

## Root Cause

`create_workbench_app()` installs 235 routes through ~28 `install_*_routes(app, ...)` closures. Each call creates fresh closure functions with identical `__code__`, parameter annotations, and `Query`/`Form`/`Path` descriptors, causing FastAPI's `APIRoute.__init__` to re-inspect every signature and recompile all 1,157 Pydantic `TypeAdapter`s and 83 dynamic body models from scratch on every app instantiation.

## Approach

1. Attach a fail-closed `_CachedSchemaAPIRoute(APIRoute)` subclass to `app.router.route_class` inside `create_workbench_app()`.
2. Key an immutable, lock-guarded, bounded `_RouteBlueprint` cache by `(path, endpoint.__code__, endpoint.__name__, sorted_methods, annotations_sig, defaults_sig, kwdefaults_sig, route_deps_sig, scalar_route_options)`.
3. Cache ONLY routes where:
   - `endpoint` is a plain function (`inspect.isfunction`),
   - all annotations, non-`Depends` defaults, and scalar options are strictly hashable and immutable (mutable defaults like `Form(default=[])` fail closed and bypass the cache),
   - every `Depends` callable is a plain function and the compiled `Dependant` tree has depth <= 1 with exact positional correspondence to `(route_dependencies, param_dependencies)`.
4. On a cache hit, copy immutable compiled `ModelField`s (`body_field`, `response_field`, `response_fields`, `stream_item_field`) and regex path matchers, shallow-clone `Dependant` and its direct child `Dependant`s via `dataclasses.replace(..., call=live_callable)` bound strictly to the **new** app's closures, bind fresh `dependency_overrides_provider`, and build a fresh ASGI handler via `request_response(self.get_route_handler())`.

## What It Could Break

- **Cross-app state or CSRF leakage:** If a cached `Dependant` retained an old closure reference, requests to App B would hit App A's `WorkspaceStore`, `IdentityService`, or `require_csrf`. Prevented by always cloning `Dependant` + all child `Dependant`s with the live callables, verifying exact positional `__code__` match on both store and load, and proving isolation in synthetic HTTP tests.
- **`dependency_overrides`:** Preserved by setting `self.dependency_overrides_provider` fresh on each route and rebinding each live dependency callable.
- **FastAPI internal changes:** Any route whose compiled `Dependant` tree does not match the verified depth-1 invariant or raises `AttributeError`/`TypeError` on blueprint extraction falls back cleanly to `super().__init__`.

## Proof / Test

- Synthetic regression test `tests/test_workbench_app_startup_optimization.py` verifies cross-app runtime/CSRF isolation, `dependency_overrides` isolation, OpenAPI equality against an uncached build, and fail-closed fallback for nested/mutable-default routes.
- Before/after `create_workbench_app_warm_ms` benchmark comparison.
