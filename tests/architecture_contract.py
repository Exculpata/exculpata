"""Bounded structural review of installed handlers and protected control operations.

This checks recognizable calls. It cannot establish runtime control-flow dominance
or the behavior of downstream implementations. Isolation and race tests are separate.
"""
from __future__ import annotations

import ast
import inspect
from functools import cache
from textwrap import dedent

from tests.fixture_write_policy import _AST_FIELDS


def _name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _reviewed_tree(source):
    # Use the existing reviewed Python grammar. A new node, field or type
    # parameter needs review even when it contains no recognized call name.
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    for part in ast.walk(tree):
        if _AST_FIELDS.get(type(part)) != tuple(part._fields) or getattr(part, "type_params", ()):
            return None
    return tree


def _function(source):
    tree = _reviewed_tree(dedent(source))
    if tree is None:
        return None
    return tree.body[0] if len(tree.body) == 1 and isinstance(
        tree.body[0], (ast.FunctionDef, ast.AsyncFunctionDef)
    ) else None


def _calls(node):
    return [part for part in ast.walk(node) if isinstance(part, ast.Call)]


def _closure_sources(function, source):
    """Resolve only functions actually bound in the route's lexical closure."""
    result = {}
    pending = [function]
    seen = set()
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        bound = inspect.getclosurevars(current).nonlocals
        for name, value in bound.items():
            if not inspect.isfunction(value) or not value.__module__.startswith("case_intelligence."):
                continue
            if value.__name__ == "<lambda>" or name in result or name in {"authorized_matter", "response_lease_matter"}:
                continue
            result[name] = source(value)
            pending.append(value)
    return result


def live_handlers(tmp_path):
    from fastapi.testclient import TestClient
    from case_intelligence.generation import UnavailableGenerator
    from case_intelligence.workbench import create_workbench_app

    # Keep the source cache local to this one app traversal. Do not retain its services.
    source = cache(inspect.getsource)
    app = create_workbench_app(tmp_path / "runtime", auth_mode="test", generator=UnavailableGenerator())
    with TestClient(app):
        for route in app.routes:
            if "/matters/{" not in route.path:
                continue
            handler = route.endpoint
            helpers = _closure_sources(handler, source)
            pending = list(route.dependant.dependencies)
            while pending:
                dependency = pending.pop()
                pending.extend(dependency.dependencies)
                target = dependency.call
                if inspect.isfunction(target):
                    helpers[target.__name__] = source(target)
                    helpers.update(_closure_sources(target, source))
            report_helper = app.state.app_context.add_report_material
            helpers["add_report_material"] = source(report_helper)
            yield f"{route.path} {handler.__name__}", source(handler), helpers


def _possible_calls(node):
    """Ignore uncalled inner scopes and obvious unreachable decoy checks."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
        return
    if isinstance(node, (ast.IfExp, ast.If)) and isinstance(node.test, ast.Constant):
        branch = node.body if node.test.value else node.orelse
        for child in branch if isinstance(branch, list) else [branch]:
            yield from _possible_calls(child)
        return
    if isinstance(node, ast.Call):
        yield node
    for child in ast.iter_child_nodes(node):
        yield from _possible_calls(child)


def _admission_calls(node):
    for part in node.decorator_list + node.args.defaults:
        yield from _possible_calls(part)
    for statement in node.body:
        yield from _possible_calls(statement)
        if isinstance(statement, (ast.Return, ast.Raise)):
            break


def authority_diagnostics(source, name, helpers=None):
    """Trace route and dependency calls to a supported matter admission."""
    functions = {"<route>": source, **(helpers or {})}
    pending, visited = ["<route>"], set()
    error = [f"{name}: unsupported matter access. Use authorized_matter(request, slug)."]
    authorized = False
    while pending:
        fn = pending.pop()
        if fn in visited or fn not in functions:
            continue
        visited.add(fn)
        node = _function(functions[fn])
        if node is None:
            return error
        guards = {"authorized_matter", "response_lease_matter", "response_matter", "matter_for_closure"}
        for part in ast.walk(node):
            if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store) and part.id in guards:
                return error
            if isinstance(part, (ast.AsyncFunctionDef, ast.FunctionDef)) and part.name in guards:
                return error
            if isinstance(part, ast.arg) and part.arg in guards:
                return error
        for call in _admission_calls(node):
            target = _name(call.func)
            if target in {"get_active_matter", "get_matter", "get_matter_by_id", "AuthorizedMatterScope"}:
                return error
            if target in guards:
                if len(call.args) < 2:
                    return error
                first, second = call.args[:2]
                if target == "matter_for_closure":
                    if not (isinstance(call.func, ast.Attribute) and _name(call.func.value) == "bench"
                            and isinstance(first, ast.Name) and first.id == "slug"
                            and isinstance(second, ast.Attribute) and second.attr == "principal_id"):
                        return error
                elif not (isinstance(first, ast.Name) and first.id == "request"
                          and isinstance(second, ast.Name) and second.id == "slug"):
                    return error
                elif isinstance(call.func, ast.Attribute) and _name(call.func.value) not in {"app_context", "ctx"}:
                    return error
                authorized = True
            elif target == "Depends" and call.args:
                pending.append(_name(call.args[0]))
            elif target in functions and (isinstance(call.func, ast.Name) or target == "add_report_material"):
                pending.append(target)
    return [] if authorized else error


_DIRECT = {
    "execute", "executemany", "executescript", "PilotStore", "WorkspaceStore", "connect",
    "HybridRetriever", "InMemoryHybridBackend", "PostgresHybridBackend", "parse_query",
    "pack_proof", "proof_root", "export_matter_bundle", "open_service_request", "write_bytes",
}


def path_diagnostics(source, name):
    """Keep application handlers on shared repository and service paths."""
    node = _function(source)
    error = [f"{name}: unsupported alternate implementation. Use the registered workbench service."]
    if node is None:
        return error
    calls = _calls(node)
    names = {_name(call.func) for call in calls}
    if names & _DIRECT:
        return error
    for part in ast.walk(node):
        if isinstance(part, ast.alias) and part.name in _DIRECT | {"store_stream"}:
            return error
        if isinstance(part, (ast.Assign, ast.NamedExpr, ast.AnnAssign)):
            if _name(part.value) in _DIRECT | {"store_stream"}:
                return error
    if any(isinstance(call.func, ast.Call) and _name(call.func.func) == "getattr" for call in calls):
        return error
    if "store_stream" in names and not {
        "ensure_direct_upload_capacity", "source_store", "register_source_organizations",
        "queue_upload", "queue_media_job", "index_document", "audit",
    } <= names:
        return error
    return []


def transaction_diagnostics(source, name):
    """Reject SQLite factories under a control lock, including direct aliases."""
    tree = _reviewed_tree(source)
    if tree is None:
        return [f"{name}: unsupported syntax. Use matter_unit_of_work and reviewed Python syntax."]
    if not any(marker in source for marker in ("connect", "Connection", "WorkspaceStore", "getattr")):
        return []
    factories = {"connect", "WorkspaceStore", "Connection"}
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            factories.update(a.asname or a.name for a in node.names if a.name in factories)
    candidates = [n for n in ast.walk(tree) if isinstance(n, (*functions, ast.Assign, ast.AnnAssign))]
    previous = -1
    while previous != len(factories):
        previous = len(factories)
        for node in candidates:
            if isinstance(node, functions):
                if node.name not in factories and any(_name(c.func) in factories for c in _calls(node)):
                    factories.add(node.name)
            elif _name(node.value) in factories:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                factories.update(_name(t) for t in targets if _name(t))
    failures = []
    for block in ast.walk(tree):
        if not isinstance(block, (ast.With, ast.AsyncWith)):
            continue
        protected = False
        expressions = []
        for item in block.items:
            expr = item.context_expr
            if protected:
                expressions.append(expr)
            target = _name(expr.func if isinstance(expr, ast.Call) else expr)
            # A lock on an independent registry with no workspace connection
            # is not a protected workspace transaction.
            if (target == "_lock" and isinstance(expr, ast.Attribute)
                    and _name(expr.value) == "self" and "self.connection" not in source
                    and "workspace" not in source):
                continue
            protected |= target in {"_lock", "lock", "matter_unit_of_work", "transaction"}
        if not protected:
            continue
        for part in expressions + block.body:
            for call in _calls(part):
                if _name(call.func) in factories or (
                    isinstance(call.func, ast.Call) and _name(call.func.func) == "getattr"
                ):
                    failures.append(f"{name}:{call.lineno}: unsupported second transaction owner. "
                                    "Use matter_unit_of_work and its connection.")
    return failures


def provenance_diagnostics(manifest):
    """Require exhaustive archive disposition and original bindings for cited results."""
    from case_intelligence import matter_archive_schema as archive

    error = "unsupported archive coverage. Use coverage_manifest and update the preservation contract."
    if type(manifest) is not dict or set(manifest) != set(archive.SCHEMA):
        return [error]
    failures = []
    for table, fields in archive.SCHEMA.items():
        entry = manifest[table]
        if (type(entry) is not dict or type(entry.get("columns")) is not dict
                or set(entry["columns"]) != set(fields)
                or entry.get("disposition") != archive.EXCLUDED_TABLES.get(table, "included")):
            failures.append(f"{table}: {error}")
            continue
        if table in archive.EXCLUDED_TABLES:
            if not entry["disposition"]:
                failures.append(f"{table}: {error}")
            continue
        preserved = set()
        for field, status in entry["columns"].items():
            if type(status) is not str or not status:
                failures.append(f"{table}.{field}: {error}")
            elif status in {"preserved", "matter-local attribution", "matter-local reference"}:
                preserved.add(field)
            elif not status.startswith("excluded: "):
                failures.append(f"{table}.{field}: {error}")
        if preserved != set(archive.exported_columns(table)):
            failures.append(f"{table}: {error}")
        if "excerpt" in fields and not {"document_id", "source_version_id", "location", "support_token"} <= preserved:
            failures.append(f"{table}: {error}")
        if "source_version_id" in fields and not (
            "document_id" in preserved or {"upload_item_id", "receipt_id"} <= preserved
        ):
            failures.append(f"{table}: {error}")
        if "matter_id" not in fields and table not in archive.CHILD_SCOPES:
            failures.append(f"{table}: {error}")
    return failures
