"""Synthetic Docker and syntax controls for the reference egress contract."""
from __future__ import annotations

import ast
from hashlib import sha256
import json
from pathlib import Path
import socket
import tomllib
from unittest.mock import Mock

import pytest
import yaml

from tests.test_local_login_lanes import GATEWAY_PEER, _gateway_request, trust_environment as trust_environment
from tests.test_reference_network_boundary import (
    contract_tree as contract_tree, network_checker as network_checker, write_compose_policy,
)


ROOT = Path(__file__).resolve().parents[1]
OPTION = "com.docker.network.bridge.gateway_mode_ipv4"


@pytest.mark.parametrize("source,expected", [
    ("'.'.join(('notes','example','test'))", "notes.example.test"),
    ("'.'.join(['notes','example','test'])", "notes.example.test"),
    ("''.join(('https://reports', '.example', '.test/'))", "reports.example.test"),
    ("'.'.join(('192','0','2','2'))", "192.0.2.2"),
    ("':'.join(('2001','db8','','2'))", "2001:db8::2"),
])
def test_literal_join_requires_a_review_even_in_an_unknown_wrapper(network_checker, tmp_path, source, expected):
    folder = tmp_path / "src"
    folder.mkdir()
    path = folder / "synthetic.py"
    path.write_text(f"result = unreadable_wrapper({source})\n")
    assert any(kind == "host" and detail == expected
               for _, _, kind, _, detail in network_checker.source_inventory(tmp_path))


def test_join_inventory_never_executes_computed_source(network_checker, tmp_path):
    (tmp_path / "src").mkdir()
    path = tmp_path / "src/synthetic.py"
    marker = tmp_path / "must-not-exist"
    path.write_text(f"""from pathlib import Path
dynamic = '.'.join((Path({str(marker)!r}).touch(), 'test'))
other = dummy.join(('x','test'))
""")
    assert not network_checker.source_inventory(tmp_path)
    assert not marker.exists()


@pytest.mark.parametrize("file,name,value", [
    ("workbench", "_AUDIT_DEVICE_REPLAY", "auth.device.replay"),
    ("local_login_devices", "_DEVICE_KEY_FILENAME", "identity-device.key"),
])
def test_definitions_are_literals_with_one_reviewed_inert_occurrence(file, name, value):
    relative = f"src/case_intelligence/{file}.py"
    tree = ast.parse((ROOT / relative).read_text())
    definition, = [item.value for item in tree.body if isinstance(item, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == name for target in item.targets)]
    assert isinstance(definition, ast.Constant) and definition.value == value
    records = tomllib.loads((ROOT / "config/egress-allowlist.toml").read_text())["source"]
    assert [item for item in records if item["detail"] == value] == [
        dict(path=relative, kind="host", digest=sha256(value.encode()).hexdigest(), detail=value)
    ]


@pytest.mark.parametrize("network", ["models", "services", "app-egress"])
@pytest.mark.parametrize("mutation", ["default", "routed", "ipv6", "external"])
def test_even_a_matching_inventory_cannot_authorize_a_host_gateway(
        network_checker, contract_tree, network, mutation):
    config = contract_tree / "compose.yaml"
    compose = yaml.safe_load(config.read_text())
    row = compose["networks"][network]
    if mutation == "default":
        row.pop("driver_opts", None)
    elif mutation == "routed":
        row["driver_opts"] = {OPTION: "routed"}
    elif mutation == "ipv6":
        row["enable_ipv6"] = True
    else:
        row["internal"] = False
    config.write_text(yaml.safe_dump(compose))
    path = contract_tree / "config/egress-allowlist.toml"
    policy = tomllib.loads(path.read_text())["compose"]
    graph = json.loads(policy["compose.yaml"])
    graph["networks"] = compose["networks"]
    policy["compose.yaml"] = json.dumps(graph)
    write_compose_policy(path, policy)
    problems = network_checker.check(contract_tree)
    assert any("host gateway" in issue and network in issue for issue in problems)


def test_gateway_peer_resolution_requires_opt_in_even_outside_compose(monkeypatch, trust_environment):
    from case_intelligence import workbench

    resolver = Mock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", GATEWAY_PEER)])
    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    assert workbench._local_login_client_key(_gateway_request()) == GATEWAY_PEER[0]
    resolver.assert_not_called()
    monkeypatch.setenv("EXCULPATA_LOCAL_LOGIN_TRUST_GATEWAY", "1")
    assert workbench._local_login_client_key(_gateway_request()) == "203.0.113.66"
    resolver.assert_called_once_with("gateway", None, type=socket.SOCK_STREAM)
    resolver.reset_mock()
    assert workbench._local_login_client_key(_gateway_request(), ()) == GATEWAY_PEER[0]
    assert workbench._local_login_client_key(_gateway_request(), (GATEWAY_PEER[0],)) == "203.0.113.66"
    resolver.assert_not_called()
    resolver.side_effect = socket.gaierror("synthetic resolver failure")
    assert workbench._local_login_client_key(_gateway_request()) == GATEWAY_PEER[0]


@pytest.mark.parametrize("changed", [
    {"internal": False}, {"internal": 1}, {"mode": "nat"}, {"mode": "routed"},
    {"ipv6": True}, {"driver": "other"}, {"name": "unexpected"}, {"ipam": []},
    {"ipam": [{"Gateway": "192.0.2.1", "Subnet": "192.0.2.0/24"}]},
    {"ipam": [{"Subnet": "2001:db8::/64"}]},
])
def test_doctor_denies_ordinary_or_unverified_bridges(changed):
    from scripts.installer.bridges import verify_membership
    from tests.bridge_support import inspect_bridge, networks

    verify_membership("app", networks("app"), inspect_bridge)
    with pytest.raises(ValueError):
        verify_membership("app", networks("app"),
                          lambda name: inspect_bridge(name, **changed) if name == "services" else inspect_bridge(name))


@pytest.mark.parametrize("field", ["Gateway", "IPv6Gateway", "GlobalIPv6Address"])
def test_doctor_denies_endpoint_gateway_even_with_reviewed_options(field):
    from scripts.installer.bridges import verify_membership
    from tests.bridge_support import inspect_bridge, networks

    attached = networks("app")
    attached["models"][field] = "192.0.2.1" if field == "Gateway" else "2001:db8::1"
    with pytest.raises(ValueError, match="gateway"):
        verify_membership("app", attached, inspect_bridge)


@pytest.mark.parametrize("mutation", ["add", "omit", "duplicate"])
def test_doctor_requires_exact_live_app_memberships(mutation):
    from scripts.installer.bridges import verify_membership
    from tests.bridge_support import inspect_bridge, networks

    attached = networks("app")
    if mutation == "omit":
        del attached["models"]
    elif mutation == "add":
        attached["unlisted"] = {}
    with pytest.raises(ValueError):
        verify_membership("app", attached, lambda name: inspect_bridge(
            "services" if mutation == "duplicate" else name))


def test_large_literal_join_fails_the_review_instead_of_disappearing(network_checker, tmp_path):
    directory = tmp_path / "src"
    directory.mkdir()
    (directory / "example.py").write_text("d = '.'.join(" + repr(["label"] * 257) + ")")
    with pytest.raises(ValueError, match="review budget"):
        network_checker.source_inventory(tmp_path)


@pytest.mark.parametrize("mutation", ["moved", "changed", "duplicated"])
def test_inert_review_cannot_be_reused_elsewhere(contract_tree, network_checker, mutation):
    path = contract_tree / "src/synthetic.py"
    line = "example = '.'.join(('auth', 'device', 'replay'))\n"
    path.write_text(line)
    policy = contract_tree / "config/egress-allowlist.toml"
    with policy.open("a") as stream:
        stream.write('\n[[source]]\npath = "src/synthetic.py"\nkind = "host"\n'
                     f'digest = "{sha256(b"auth.device.replay").hexdigest()}"\n'
                     'detail = "auth.device.replay"\n')
    assert network_checker.check(contract_tree) == []
    if mutation == "moved":
        path.rename(path.with_name("other.py"))
    elif mutation == "changed":
        path.write_text(line.replace("replay", "unreviewed"))
    else:
        path.write_text(line * 2)
    failures = network_checker.check(contract_tree)
    assert any("unreviewed outbound host" in issue for issue in failures)


def test_overlay_cannot_override_isolated_gateway_even_with_policy(contract_tree, network_checker):
    path = contract_tree / "config/egress-allowlist.toml"
    policy = tomllib.loads(path.read_text())["compose"]
    name = next(name for name in policy if name != "compose.yaml")
    compose = yaml.safe_load((contract_tree / name).read_text())
    compose["networks"] = {"models": {"internal": False}}
    (contract_tree / name).write_text(yaml.safe_dump(compose))
    graph = json.loads(policy[name])
    policy[name] = json.dumps(graph | {"networks": compose["networks"]})
    write_compose_policy(path, policy)
    assert any("overridden" in reason for reason in network_checker.check(contract_tree))


def test_route_check_rejects_a_real_local_route_without_sending_data():
    from tests.network_smoke.host_gateway import assert_no_host_route

    with pytest.raises(RuntimeError, match="route to the host gateway"):
        assert_no_host_route("127.0.0.1", "127.0.0.1")


def test_route_control_requires_positive_peer_and_network_unreachable(monkeypatch):
    import errno
    from unittest.mock import MagicMock
    from tests.network_smoke.host_gateway import assert_no_host_route

    check = MagicMock()
    check.getsockname.return_value = ("192.0.2.3", 55000)
    check.__enter__.return_value = check
    monkeypatch.setattr(socket, "socket", Mock(return_value=check))
    check.connect.side_effect = [None, OSError(errno.ENETUNREACH, "no route")]
    assert_no_host_route("192.0.2.8", "192.0.2.1")
    check.send.assert_not_called()
    check.sendto.assert_not_called()
    for failures in ([None, ConnectionRefusedError()], [OSError(errno.ENETUNREACH, "no control")]):
        check.connect.side_effect = failures
        with pytest.raises(OSError):
            assert_no_host_route("192.0.2.8", "192.0.2.1")


@pytest.mark.parametrize("source,expected", [
    ('output_file = "notes.md:1234"', "notes.md"),
    ('unknown("[2001:db8::1]:443")', "2001:db8::1"),
    ('address="192.0.2.7:123"', "192.0.2.7"),
    ('p = "old"\np = "fresh"\nsuffix = "test"\nf"{p!s}.example.{suffix}:80"', "fresh.example.test"),
    ('def f():\n    p = "team"\n    return f"{p}.example.test"', "team.example.test"),
])
def test_port_or_reconstructed_host_is_reported(network_checker, tmp_path, source, expected):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/sample.py").write_text(source)
    assert [record[-1] for record in network_checker.source_inventory(tmp_path)] == [expected]


def test_build_trust_never_adds_an_application_secret_or_disables_verification(tmp_path):
    import runpy
    from tests.test_byom_deployment_regressions import _synthetic_ca_and_server_certs

    smoke = runpy.run_path(str(ROOT / "scripts/test-egress-smoke.py"))
    config = smoke["production_graph"]("synthetic", tmp_path)
    bundle = tmp_path / "build_ca"
    source = tmp_path / "trust"
    cert, leaf, key = _synthetic_ca_and_server_certs(tmp_path, "issuer.example.test")
    source.write_bytes(cert.read_bytes() + key.read_bytes() + leaf.read_bytes())
    smoke["build_trust"](config, source, bundle)
    assert bundle.read_bytes() == cert.read_bytes()
    assert config["services"]["app"]["build"]["secrets"] == ["build_ca"]
    assert not any("secrets" in service for service in config["services"].values())
    assert not any("PIP_CERT" in service.get("environment", {}) for service in config["services"].values())
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "--mount=type=secret,id=build_ca" in dockerfile and "--trusted-host" not in dockerfile
    assert dockerfile.count("--require-hashes") >= 3

@pytest.mark.parametrize("folder", ["tests", "tests/shared"])
def test_reusable_scenarios_stay_inside_source_inventory(tmp_path, network_checker, folder):
    path = tmp_path / folder / "generated_scenarios.py"
    path.parent.mkdir(parents=True)
    path.write_text('import socket\nsocket.create_connection(("synthetic.example.test", 443))\n')
    inventory = network_checker.source_inventory(tmp_path)
    assert any(kind == "client" for _, _, kind, _, _ in inventory)
    assert any(kind == "host" and detail == "synthetic.example.test" for _, _, kind, _, detail in inventory)
