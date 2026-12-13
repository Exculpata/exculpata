"""Opt-in Linux Docker smoke; never silently use an operator's default runtime."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


pytestmark = pytest.mark.skipif(os.environ.get("RUN_NETWORK_SMOKE") != "1", reason="requires explicitly approved disposable Docker runtime")


@pytest.fixture(scope="module")
def network_smoke_summary(tmp_path_factory):
    context = os.environ.get("NETWORK_SMOKE_DOCKER_CONTEXT")
    assert context, "select the approved disposable Docker context explicitly"
    output = Path(os.environ.get("NETWORK_SMOKE_OUTPUT") or tmp_path_factory.mktemp("network-smoke"))
    command = [sys.executable, str(Path(__file__).parents[1] / "scripts/test-egress-smoke.py"),
               "--docker-context", context, "--output", str(output)]
    if bundle := os.environ.get("NETWORK_SMOKE_BUILD_CA"):
        command.extend(["--build-ca", bundle])
    result = subprocess.run(command, capture_output=True, text=True, timeout=1100)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads((output / "summary.json").read_text())


def test_egress_proxy_denies_non_issuer(network_smoke_summary):
    assert network_smoke_summary['passed'] is True


def test_app_has_no_host_gateway_network_route(network_smoke_summary):
    assert network_smoke_summary["addressless_bridges"] == 3
    assert network_smoke_summary["build_ca_absent_at_runtime"] is True
    assert network_smoke_summary["peer_route_control"] is True
    assert network_smoke_summary["host_gateway_unroutable"] is True


def test_generator_lockdown_live(network_smoke_summary):
    result = network_smoke_summary['generator_lockdown']
    assert result['peer_control'] is True
    assert result['default_route'] is False
    assert result['status'] == 'passed'
    assert result['targets'] == {name: 'blocked' for name in (
        'link_local_metadata', 'shared_metadata', 'ipv6_metadata',
        'public_https', 'public_dns', 'udp_dns', 'getaddrinfo')}


def test_egress_proxy_generator_slot_live(network_smoke_summary):
    generator = network_smoke_summary['generator']
    for name in ('configured_tunnel', 'other_host_denied', 'wrong_port_denied',
                 'pin_mismatch_denied', 'unconfigured_denied'):
        assert generator[name] is True, name
