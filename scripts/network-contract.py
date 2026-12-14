#!/usr/bin/env python3
"""Review inventory, not a Python sandbox. Runtime isolation is enforced by Compose."""
from __future__ import annotations

import argparse
import ast
from collections import Counter
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import sys
import tomllib

import yaml


ROOT = Path(__file__).resolve().parents[1]
NETWORK_MODULES = ("httpx", "httpx2", "requests", "aiohttp", "urllib.request",
                   "socket", "http.client", "authlib.integrations", "service_endpoints.open_service_request",
                   "huggingface_hub", "faster_whisper", "ctranslate2", "av")
URL = re.compile(r"https?://([A-Za-z0-9._\[\]:-]+)")
HOSTNAME = re.compile(r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}\.?")
FILE_EXTENSIONS = frozenset("json jsonl toml yaml yml txt csv tsv md py pdf log".split())
FILE_SAFE_CALLS = frozenset({
    ("pathlib", "Path"), ("pathlib", "PurePath"),
    ("builtins", "open"), ("os", "path", "join"),
})
FILE_SUFFIXES = ("path", "file", "filename", "fname", "dir")
HOST_WORDS = ("host", "server", "domain", "proxy", "proxies", "url")
MAX_LITERAL_CONTEXT_DEPTH = 32
CONTEXT_NODES = (
    ast.Call, ast.Attribute, ast.Subscript, ast.BinOp, ast.UnaryOp,
    ast.BoolOp, ast.Compare, ast.IfExp, ast.Starred, ast.keyword,
    ast.FormattedValue, ast.JoinedStr, ast.Tuple, ast.List, ast.Dict, ast.Set,
)


def file_call_resolver(tree, parents, nodes):
    """Resolve unambiguous lexical imports; other bindings cannot grant safety."""
    scope_types = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
                   ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)

    def scope_for(node):
        while node in parents:
            child = node
            node = parents[node]
            if isinstance(node, scope_types):
                if child in getattr(node, "decorator_list", ()):
                    continue
                if child is getattr(node, "returns", None):
                    continue
                if isinstance(node, ast.ClassDef) and child in (*node.bases, *node.keywords):
                    continue
                return node
        return tree

    bindings = {}

    def bind(scope, name, identity=()):
        bindings.setdefault((scope, name), set()).add(identity)

    binding_nodes = (ast.Import, ast.ImportFrom, ast.arg, ast.FunctionDef, ast.AsyncFunctionDef,
                     ast.ClassDef, ast.ExceptHandler, ast.Global, ast.Nonlocal, ast.MatchAs,
                     ast.MatchStar, ast.MatchMapping)
    for node in nodes:
        if isinstance(node, (ast.Name, ast.Attribute)):
            if not isinstance(node.ctx, (ast.Store, ast.Del)):
                continue
        elif not isinstance(node, binding_nodes):
            continue
        scope = scope_for(node)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for item in node.names:
                if isinstance(node, ast.Import):
                    identity = tuple(item.name.split(".")) if item.asname else (item.name.split(".")[0],)
                    name = item.asname or item.name.split(".")[0]
                else:
                    identity = tuple((node.module or "").split(".")) + (item.name,) if not node.level else ()
                    name = item.asname or item.name
                bind(scope, name, identity)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bind(scope, node.id)
        elif isinstance(node, ast.arg):
            bind(scope, node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bind(scope, node.name)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bind(scope, node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            for name in node.names:
                enclosing = scope
                while True:
                    bind(enclosing, name)
                    if enclosing is tree:
                        break
                    enclosing = scope_for(enclosing)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            bind(scope, node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            bind(scope, node.rest)
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
            root = node.value
            while isinstance(root, ast.Attribute):
                root = root.value
            if isinstance(root, ast.Name):
                bind(scope, root.id)

    def resolve(node):
        attrs = []
        while isinstance(node, ast.Attribute):
            attrs.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return ()
        scope = scope_for(node)
        while True:
            if (scope, "*") in bindings:
                return ()
            identities = bindings.get((scope, node.id))
            if identities is not None:
                if len(identities) != 1 or () in identities:
                    return ()
                return next(iter(identities)) + tuple(reversed(attrs))
            if scope is tree:
                return ("builtins", "open") if node.id == "open" and not attrs else ()
            scope = scope_for(scope)
            while isinstance(scope, ast.ClassDef):
                scope = scope_for(scope)

    return resolve


def target_identifier(target):
    """Name uses id, Attribute uses attr; Subscript and tuple targets have none."""
    if isinstance(target, ast.Name):
        return target.id.lower()
    if isinstance(target, ast.Attribute):
        return target.attr.lower()
    return ""


def context_identifiers(parent):
    if isinstance(parent, ast.keyword):
        return [(parent.arg or "").lower()]
    if isinstance(parent, (ast.Assign, ast.AnnAssign)):
        targets = parent.targets if isinstance(parent, ast.Assign) else [parent.target]
        return [target_identifier(target) for target in targets]
    return []


def host_literal_context(node, parents, resolve):
    """Unknown ancestors or calls retain the finding, including at the hop cap."""
    cursor = node
    for _ in range(MAX_LITERAL_CONTEXT_DEPTH):
        parent = parents.get(cursor)
        if any(word in identifier for identifier in context_identifiers(parent)
               for word in HOST_WORDS):
            return True
        if isinstance(parent, (ast.stmt, ast.withitem)):
            return False
        if not isinstance(parent, CONTEXT_NODES):
            return True
        if isinstance(parent, ast.Call) and parent.func is cursor and isinstance(cursor, ast.Attribute):
            cursor = parent
            continue
        if isinstance(parent, ast.Call) and resolve(parent.func) not in FILE_SAFE_CALLS:
            return True
        cursor = parent
    return True


def file_literal_context(node, parents, resolve):
    """Recognize direct file syntax only after checking bounded host ancestry."""
    if node.value.rsplit(".", 1)[-1].lower() not in FILE_EXTENSIONS:
        return None
    if host_literal_context(node, parents, resolve):
        return None
    parent = parents.get(node)
    if isinstance(parent, ast.BinOp) and isinstance(parent.op, ast.Div):
        return "division"
    call = parents.get(parent) if isinstance(parent, ast.keyword) else parent
    if isinstance(call, ast.Call) and resolve(call.func) in FILE_SAFE_CALLS:
        return "call"
    if isinstance(parent, (ast.Assign, ast.AnnAssign)) and parent.value is not node:
        return None
    if any(identifier.endswith(FILE_SUFFIXES) for identifier in context_identifiers(parent)):
        return "identifier"
    return None


class UniqueLoader(yaml.SafeLoader):
    """Ambiguous YAML keys must not hide a policy change."""


def mapping(loader, node, deep=False):
    loader.flatten_mapping(node)
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in result:
            raise ValueError(f"duplicate YAML key at line {key_node.start_mark.line + 1}")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)


def load_compose(path):
    if path.is_symlink():
        raise ValueError("symlinked Compose file")
    value = yaml.load(path.read_text(), Loader=UniqueLoader)
    if not isinstance(value, dict):
        raise ValueError("Compose document must be a mapping")
    return value


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


def literal_text(node):
    """Recognize fixed string joins. Never resolve a callable or run input."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "join" and isinstance(node.func.value, ast.Constant)
            and isinstance(node.func.value.value, str) and not node.keywords
            and len(node.args) == 1 and isinstance(node.args[0], (ast.Tuple, ast.List))):
        return None
    parts = node.args[0].elts
    if not all(isinstance(part, ast.Constant) and isinstance(part.value, str) for part in parts):
        return None
    separator = node.func.value.value
    size = len(separator) * max(0, len(parts) - 1) + sum(len(part.value) for part in parts)
    if len(parts) > 256 or size > 16_384:
        raise ValueError(f"literal join exceeds review budget at line {node.lineno}")
    return separator.join(part.value for part in parts)


def formatted_literal(node, parents):
    """Resolve straight-line string interpolation only. Never call formatters."""
    if not isinstance(node, ast.JoinedStr):
        return None
    statement = node
    while statement in parents and not isinstance(statement, ast.stmt):
        statement = parents[statement]
    parent = parents.get(statement)
    if parent is None:
        return None
    bindings = {}
    for _, suite in ast.iter_fields(parent):
        if not isinstance(suite, list) or statement not in suite:
            continue
        for previous in reversed(suite[max(0, suite.index(statement) - 32):suite.index(statement)]):
            if not (isinstance(previous, ast.Assign) and len(previous.targets) == 1
                    and isinstance(previous.targets[0], ast.Name)):
                break
            text = literal_text(previous.value)
            if text is None:
                break
            bindings.setdefault(previous.targets[0].id, text)
        break
    pieces = []
    for part in node.values:
        if isinstance(part, ast.FormattedValue):
            if part.format_spec is not None or part.conversion not in (-1, 115):
                return None
            part = part.value
        text = bindings.get(part.id) if isinstance(part, ast.Name) else literal_text(part)
        if text is None:
            return None
        pieces.append(text)
    if len(pieces) > 256 or sum(map(len, pieces)) > 16384:
        raise ValueError(f"formatted literal exceeds review budget at line {node.lineno}")
    return "".join(pieces)


def host_port(text):
    host, separator, port = text.rpartition(":")
    if not separator or not re.fullmatch("[0-9]{1,5}", port):
        return None
    if HOSTNAME.fullmatch(host):
        return host
    try:
        if host.startswith("[") and host.endswith("]"):
            return str(ipaddress.IPv6Address(host[1:-1]))
        return str(ipaddress.IPv4Address(host))
    except ValueError:
        return None


def source_inventory(root):
    """Resolve ordinary imports, aliases, assignments and sync/async clients.

    This conservative inventory cannot resolve arbitrary reflection, generated
    code, third-party internals or every language. New networking imports and
    references are reviewed too, including an aliased function not yet called.
    """
    found = []
    # Reusable synthetic fixtures also run in standalone acceptance programs.
    paths = sorted(set((root / "src").rglob("*.py")) |
                   set((root / "tests").rglob("*_scenarios.py")) |
                   set(root.glob("tests/cedar_sources.py")) |
                   set(root.glob("tests/source_echo.py")) |
                   set(root.glob("services/*/src/**/*.py")) |
                   set(root.glob("deploy/**/*.py")) |
                   set(root.glob("scripts/**/*.py")))
    for path in paths:
        found.extend(_source_entries(root, path))
    return found


def _source_entries(root, path):
    found = []
    relative = path.relative_to(root).as_posix()
    if path.is_symlink():
        raise ValueError(f"{relative}:1: symlinked source")
    tree = ast.parse(path.read_text(), filename=relative)
    # Keep the breadth-first order of ast.walk. Share the traversal across
    # alias, lexical binding and host checks, discarding it after each file.
    nodes = [tree]
    parents = {}
    for node in nodes:
        for child in ast.iter_child_nodes(node):
            parents[child] = node
            nodes.append(child)
    aliases = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            for item in node.names:
                aliases[item.asname or item.name.split('.')[0]] = item.name if item.asname else item.name.split('.')[0]
        elif isinstance(node, ast.ImportFrom):
            for item in node.names:
                aliases[item.asname or item.name] = f"{node.module}.{item.name}"

    resolve_file_call = file_call_resolver(tree, parents, nodes)
    def scope_for(node):
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return node
        return tree

    local_aliases = {}
    instance_aliases = {}

    def class_for(node):
        while node in parents:
            node = parents[node]
            if isinstance(node, ast.ClassDef):
                return node
        return None

    def resolve(node, scope=None):
        scope = scope or scope_for(node)
        if isinstance(node, ast.Name):
            search = scope
            while True:
                if (search, node.id) in local_aliases:
                    return local_aliases[search, node.id]
                if search is tree:
                    break
                search = scope_for(search)
            return aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            instance = instance_aliases and instance_aliases.get((class_for(scope), ast.unparse(node)))
            if instance:
                return instance
            return resolve(node.value, scope) + "." + node.attr
        if isinstance(node, ast.Call):
            name = resolve(node.func, scope)
            if name.rsplit('.', 1)[-1] in {"Client", "AsyncClient", "Session", "ClientSession", "OAuth", "build_opener", "OpenerDirector", "create_connection"}:
                return name
            return ""
        if isinstance(node, ast.Await):
            return resolve(node.value, scope)
        if isinstance(node, ast.IfExp):
            for option in (node.body, node.orelse):
                name = resolve(option, scope)
                if networking(name):
                    return name
        return ""

    network_prefixes = tuple(module + "." for module in NETWORK_MODULES)

    def networking(name):
        return name in NETWORK_MODULES or name.startswith(network_prefixes)

    # A bounded fixed point also follows aliases assigned after their use.
    assignments = [node for node in nodes if isinstance(node, (
        ast.FunctionDef, ast.AsyncFunctionDef, ast.Assign, ast.AnnAssign, ast.With, ast.AsyncWith,
    ))]
    for _ in range(12):
        before = dict(local_aliases), dict(instance_aliases)
        for node in assignments:
            pairs = []
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
                    if arg.annotation is not None:
                        name = resolve(arg.annotation, node)
                        if networking(name):
                            local_aliases[node, arg.arg] = name
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                pairs = [(target, node.value) for target in targets]
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                pairs = [(item.optional_vars, item.context_expr) for item in node.items]
            for target, value in pairs:
                name = resolve(value, scope_for(node)) if value is not None else ""
                if isinstance(target, ast.Name) and networking(name):
                    local_aliases[scope_for(node), target.id] = name
                elif isinstance(target, ast.Attribute) and networking(name):
                    instance_aliases[class_for(node), ast.unparse(target)] = name
        if (local_aliases, instance_aliases) == before:
            break
    for node in nodes:
        if not isinstance(node, (ast.Import, ast.ImportFrom, ast.Call, ast.Attribute,
                                 ast.Name, ast.Constant, ast.JoinedStr)):
            continue
        kind = None
        detail = ""
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = ([item.name for item in node.names] if isinstance(node, ast.Import)
                     else [str(node.module)])
            if any(networking(name) for name in names):
                kind, detail = "client", "network import"
        elif isinstance(node, ast.Call) and networking(resolve(node.func)):
            kind, detail = "client", resolve(node.func)
        elif isinstance(node, (ast.Attribute, ast.Name)) and isinstance(node.ctx, ast.Load):
            # Outermost reference only; calls have their own full argument fingerprint.
            parent = parents.get(node)
            if not isinstance(parent, (ast.Attribute, ast.Call)) and networking(name := resolve(node)):
                kind, detail = "client", name
        if kind:
            scope = []
            parent = node
            while parent in parents:
                parent = parents[parent]
                if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    scope.append(parent.name)
            # Python 3.13 changed dump's default to omit empty lists. Keep
            # the reviewed 3.12 representation, including argument lists.
            dump_options = {"show_empty": True} if sys.version_info >= (3, 13) else {}
            signature = ".".join(reversed(scope)) + ":" + ast.dump(node, include_attributes=False, **dump_options)
            found.append((relative, node.lineno, kind, fingerprint(signature), detail))
        text = literal_text(node)
        if isinstance(node, ast.JoinedStr):
            text = formatted_literal(node, parents)
        if text is not None:
            hosts = set(URL.findall(text))
            if (host := host_port(text)) is not None:
                hosts.add(host)
            if HOSTNAME.fullmatch(text) and (not isinstance(node, ast.Constant)
                    or not file_literal_context(node, parents, resolve_file_call)):
                hosts.add(text)
            if len(text) <= 45 and ("." in text or ":" in text):
                try:
                    hosts.add(str(ipaddress.ip_address(text)))
                except ValueError:
                    pass
            for host in sorted(hosts):
                found.append((relative, node.lineno, "host", fingerprint(text), host.lower()))
    return found


def check(root):
    policy = tomllib.loads((root / "config/egress-allowlist.toml").read_text())
    errors = []

    def reject(path, reason, token=None):
        line = 1
        if token:
            line = next((n for n, value in enumerate(path.read_text().splitlines(), 1)
                         if token in value), 1)
        errors.append(f"{path.relative_to(root)}:{line}: {reason}")

    files = sorted(set(root.rglob("compose*.yaml")) | set(root.rglob("compose*.yml")))
    files = [p for p in files if not set(p.relative_to(root).parts) & {".git", ".venv", "node_modules"}]
    expected_files = set(policy["compose"])
    if {p.relative_to(root).as_posix() for p in files} != expected_files:
        errors.append("config/egress-allowlist.toml:1: Compose file inventory changed; review every new/removed graph")
    base = load_compose(base_path := root / "compose.yaml")
    # An inventory edit alone cannot turn a host-facing bridge into a
    # supported restricted network. Even an internal bridge normally has a
    # host address. Require addressless bridges with IPv6 disabled.
    for name in ("app-egress", "services", "models"):
        network = base.get("networks", {}).get(name) or {}
        if not (network.get("internal") is True and network.get("driver") == "bridge"
                and network.get("enable_ipv6") is False and not network.get("external")
                and not network.get("ipam")
                and network.get("driver_opts") == {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}):
            reject(base_path, f"{name}: host gateway isolation is required", f"  {name}:")
    for path in files:
        relative = path.relative_to(root).as_posix()
        data = load_compose(path)
        if relative not in expected_files:
            reject(path, "unreviewed Compose file")
            continue
        approved = json.loads(policy["compose"][relative])
        networks = data.get("networks", {})
        if path != base_path and {"app-egress", "models", "services"} & networks.keys():
            reject(path, "restricted networks cannot be overridden by an overlay", "networks:")
        if networks != approved["networks"]:
            reject(path, "network definitions changed (internal, external, driver or options)", "networks:")
        # A named volume can conceal a host bind through driver_opts. Compare
        # definitions as well as mounts; a socket need not be named docker.sock.
        if data.get("volumes", {}) != approved["volumes"]:
            reject(path, "volume definitions changed (external, driver or host bind options)", "volumes:")
        if any(key in data for key in ("include", "extends")):
            reject(path, "unreviewed Compose include/extends")
        for service, definition in data.get("services", {}).items():
            if not isinstance(definition, dict):
                reject(path, f"invalid service {service}", service + ":")
                continue
            network_fields = {key: definition[key] for key in (
                "networks", "network_mode", "ports", "privileged", "cap_add", "devices",
                "sysctls", "extra_hosts", "dns", "dns_search", "dns_opt", "extends", "cap_drop",
                "security_opt", "volumes", "volumes_from", "use_api_socket", "env_file",
                "pid", "ipc", "userns_mode", "uts", "cgroup", "isolation") if key in definition}
            environment = definition.get("environment", {})
            if not isinstance(environment, dict):
                raise ValueError("transport environment must be a mapping")
            routing = {key: value for key, value in environment.items()
                       if key.lower() in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
                       or key in {"CASE_INTELLIGENCE_OIDC_PROXY", "OIDC_ISSUER", "OIDC_ISSUER_PINS",
                                  "CASE_INTELLIGENCE_OIDC_ISSUER", "CASE_INTELLIGENCE_OIDC_EGRESS_PINS"}}
            if routing:
                network_fields["proxy_environment"] = routing
            expected = approved["services"].get(service)
            if expected is None or network_fields != expected:
                reject(path, f"{service}: network membership, published ports, mounts or escape capability changed", service + ":")
            effective = dict(base.get("services", {}).get(service, {}))
            effective.update(definition)
            if "networks" not in effective and effective.get("network_mode") != "none":
                reject(path, f"{service}: implicit/default or escaped network", service + ":")
        if set(approved["services"]) - set(data.get("services", {})):
            reject(path, "reviewed service removed")
    observed = source_inventory(root)
    remaining = Counter((r["path"], r["kind"], r["digest"], r["detail"])
                        for r in policy.get("source", []))
    for path, line, kind, digest, detail in observed:
        key = path, kind, digest, detail
        if remaining[key]:
            remaining[key] -= 1
        else:
            errors.append(f"{path}:{line}: unreviewed outbound {kind}: {detail}")
    for (path, kind, _, detail), count in remaining.items():
        if count:
            errors.append(f"{path}:1: stale {kind} allowance: {detail}; remove or review changed call")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    try:
        errors = check(args.root.resolve())
    except SyntaxError as exc:
        print(f"{exc.filename}:{exc.lineno}: invalid Python source", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        print(f"network-contract: invalid or unreadable policy/source: {type(exc).__name__}", file=sys.stderr)
        return 1
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("Network contract passed (static repository inventory).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
