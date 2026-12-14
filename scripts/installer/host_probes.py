"""Read-only host probes, Docker capabilities, installed package and DNS proofs."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Sequence
from installer import bridges
from installer import PROJECT, commands, node_paths


def _probe(command: Sequence[str], *, timeout: int = 20) -> subprocess.CompletedProcess[str]:
    # Diagnostic commands never print arbitrary runtime output (which may contain
    # operator topology) and cannot hang an unattended first-run check forever.
    return subprocess.run(command, env=commands._compose_environment(command), capture_output=True, text=True, timeout=timeout, check=False)


def _docker_engine_meets_floor() -> bool:
    """Conservative Engine floor; live DNS acceptance remains independently required."""
    try:
        result = _probe(["docker", "info", "--format", "{{.ServerVersion}}"])
        match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:\+[0-9A-Za-z.-]+)?", result.stdout.strip())
        if result.returncode or not match:
            return False
        version = tuple(map(int, match.groups()))
        return version >= (28, 0, 0)
    except (OSError, subprocess.TimeoutExpired):
        return False


def _compose_version_meets_floor(raw: str) -> bool:
    """Require Docker Compose v2.20.2+ for optional depends_on.required: false."""
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:[+-][0-9A-Za-z.-]+)?", raw.strip())
    if not match:
        return False
    return tuple(map(int, match.groups())) >= (2, 20, 2)


def _compose_meets_floor() -> bool:
    try:
        result = _probe(["docker", "compose", "version", "--short"])
        return result.returncode == 0 and _compose_version_meets_floor(result.stdout)
    except (OSError, subprocess.TimeoutExpired):
        return False


def _verify_installed_dns(root: Path) -> None:
    """Inspect only network fields, then probe synthetic DNS as the normal app UID."""
    if not _docker_engine_meets_floor():
        raise RuntimeError("Docker Engine 28.0.0 or newer is required; older, prerelease, unknown or unavailable versions fail closed. Live DNS success cannot replace this floor.")
    remedy = "DNS isolation is unverified: recreate restricted services with container-local upstream DNS and isolated addressless internal bridges, ensure the app can bind its ephemeral loopback DNS challenge, and rerun doctor. Engine version alone cannot satisfy this check. See docs/NETWORK_EGRESS.md."
    try:
        installation, _ = node_paths._installed_release(root)
        compose = commands._compose(root, list(installation.get("profiles", [])))
        identifiers = _probe([*compose, "ps", "--format", "json"])
        if identifiers.returncode:
            raise ValueError("service inventory unavailable")
        # Compose emits JSON Lines in current versions, an array in older ones.
        raw = identifiers.stdout.strip()
        rows = json.loads(raw) if raw.startswith("[") else [json.loads(line) for line in raw.splitlines()]
        present = [(row["Service"], row["ID"]) for row in rows if row["Service"] in bridges.MEMBERSHIP]
        if not {"app", "postgres", "clamav"} <= {name for name, _ in present}:
            raise ValueError("required services missing")

        def inspect_bridge(network):
            inspected = _probe(["docker", "network", "inspect", "--format", bridges.INSPECT, network])
            if inspected.returncode:
                raise ValueError("bridge inspection failed")
            return inspected.stdout

        for service, identifier in present:
            result = _probe(["docker", "inspect", "--format",
                '{"dns":{{json .HostConfig.Dns}},"search":{{json .HostConfig.DnsSearch}},"networks":{{json .NetworkSettings.Networks}}}', identifier])
            config = json.loads(result.stdout)
            if result.returncode or config["dns"] != ["127.0.0.1"] or config["search"] != ["."] or not config["networks"]:
                raise ValueError("unexpected DNS configuration")
            bridges.verify_membership(service, config["networks"], inspect_bridge)
        command = [*compose, "exec", "-T", "app", "python", "-I", "-", "postgres", "clamav", "egress-proxy"]
        result = subprocess.run(command, input=(PROJECT / "scripts/dns_boundary_probe.py").read_text(),
            env=commands._compose_environment(command), text=True, capture_output=True, timeout=50, check=False)
        proof = json.loads(result.stdout)
        if (result.returncode or proof != {"internal_dns_udp_tcp": True,
                "container_loopback_challenges": 6, "dns_behavior_verified": True}):
            raise ValueError("DNS probe failed")
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(remedy) from exc


def _verify_installed_package(root: Path) -> None:
    """Check the running container and installed metadata as its normal app user."""
    reasons = {
        "app-user-root": "the application runs as root",
        "app-user-unverified": "the diagnostic user does not match the running app user",
        "app-root-writable": "the app container root is writable",
        "package-writable": "the installed case_intelligence package or its ancestor is writable by the app user",
        "package-mode-writable": "the installed package or its ancestor has group/world write permission bits",
        "package-not-root-owned": "the installed package or its ancestor is not root-owned",
        "package-mount-writable": "the installed package is on a writable mount",
    }
    detail = "effective installed package protection could not be verified"
    try:
        installation, _ = node_paths._installed_release(root)
        compose = commands._compose(root, list(installation.get("profiles", [])))
        inventory = _probe([*compose, "ps", "-q", "app"])
        identifier = inventory.stdout.strip()
        if inventory.returncode == 0 and not identifier:
            raise RuntimeError(
                "App is not running: no running app container was found. "
                "Package protection was not checked. Start or resume the configured node, then rerun doctor."
            )
        if inventory.returncode or not re.fullmatch(r"[0-9a-f]{12,64}", identifier):
            raise ValueError("app inventory unavailable")
        result = _probe(["docker", "inspect", "--type", "container", "--format",
            '{"running":{{json .State.Running}},"read_only":{{json .HostConfig.ReadonlyRootfs}}}', identifier])
        state = json.loads(result.stdout)
        if (result.returncode or not isinstance(state, dict) or set(state) != {"running", "read_only"}
                or not all(value is True for value in state.values())):
            detail = "the running app container is unavailable or does not declare a read-only root"
            raise ValueError("container protection unavailable")
        command = ["docker", "exec", "-i", identifier, "python", "-I", "-S", "-B", "-"]
        result = subprocess.run(command, input=(PROJECT / "scripts/installed_package_probe.py").read_text(),
            env=commands._compose_environment(command), text=True, capture_output=True, timeout=30, check=False)
        proof = json.loads(result.stdout)
        expected = {"app_user_non_root": True, "app_root_read_only": True,
                    "installed_package_root_owned": True, "installed_package_not_writable": True}
        if (result.returncode or not isinstance(proof, dict) or set(proof) != set(expected)
                or not all(value is True for value in proof.values())):
            if isinstance(proof, dict):
                detail = reasons.get(proof.get("reason"), detail)
            raise ValueError("installed package probe failed")
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(
            "Installed package trust is unverified: " + detail + ". Rebuild and recreate from a trusted image "
            "with a root-owned, read-only package and a non-root app user; then rerun doctor. "
            "Doctor changes no permissions or ownership. See docs/NETWORK_EGRESS.md."
        ) from exc
