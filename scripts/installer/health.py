"""Verify running authentication, required services and access before handoff."""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import shlex
import ssl
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Mapping
from installer_terminal import C, Console
from case_intelligence.compat_env import env as _env
from case_intelligence.legacy_names import (
    LEGACY_ENV_PREFIX, LEGACY_HEADER_PREFIX, LEGACY_PRODUCT, LEGACY_STEM, accepts_product,
)
from case_intelligence.legacy_names import LEGACY_CONTAINER_DATA as CONTAINER_DATA
from installer import bootstrap, commands, host_probes, node_paths, private_files
from installer.bootstrap import INSTALL_PHASES


def _handoff(console: Console, root: Path, *, dry_run: bool = False) -> None:
    if dry_run:
        console.note("PLAN COMPLETE: no node was prepared, launched or signed in")
        return
    installation, _ = node_paths._installed_release(root)
    progress = bootstrap._install_progress(root)["phases"]
    env = private_files._dotenv(root / "compose.env")
    host = private_files._valid_host(str(installation["server_name"]))
    port = int(_env(f"{LEGACY_ENV_PREFIX}HTTPS_PORT", "8443", environ=env))
    console.line("\n  INSTALLATION HANDOFF")
    console.ok(f"Open in your browser: https://{host}:{port}/auth/login")
    console.note(f"Sign-in mode: {installation['auth']}")
    username = installation.get("initial_administrator")
    if installation.get("auth") == "local" and isinstance(username, str) and re.fullmatch(r"[a-z0-9][a-z0-9._@-]{2,127}", username):
        console.note(f"Initial administrator username: {username}")
    elif installation.get("auth") == "local":
        console.note("Initial administrator username: not recorded by this older installer; use your issued local account")
    for phase in ("prepared", "running", "login_reachable", "basic_review", "selected_capabilities"):
        console.note(f"{phase.replace('_', ' ')}: {progress.get(phase, 'not verified')}")
    console.note("Browser sign-in: not verified by the installer; sign in and follow Team setup")
    if installation.get("tls_source") == "loopback-smoke":
        console.warn("Loopback smoke certificate: arrange a trusted certificate and matching hostname before team access; do not bypass browser certificate protection")
    else:
        console.note("Use the configured hostname and confirm its certificate is trusted on each team device")
    incomplete = next((name for name in INSTALL_PHASES if progress.get(name) not in {"complete", "not-selected"}), None)
    if incomplete:
        console.warn(f"Next unverified step: {incomplete.replace('_', ' ')}")
        console.note(f"Continue with: ./install install --root {shlex.quote(str(root))} --resume")
    else:
        shown_username = username if (
            installation.get("auth") == "local" and isinstance(username, str)
            and re.fullmatch(r"[a-z0-9][a-z0-9._@-]{2,127}", username)
        ) else None
        _node_online(console, root, host, port, installation.get("auth"), shown_username)
    console.note("No password or token is included in this handoff")


def _node_online(console: Console, root: Path, host: str, port: int, auth: object, username: str | None) -> None:
    """Final screen for a node whose recorded phases are complete or not selected."""
    console.line()
    console.line(console.paint("  NODE ONLINE", C.green + C.bold))
    console.ok(f"URL: https://{host}:{port}/auth/login")
    if auth == "local" and isinstance(username, str):
        console.note(f"Administrator username: {username}")
    elif auth == "local":
        console.note("Administrator username: not recorded")
    else:
        console.note(f"Sign-in mode: {auth}")
    console.note(
        "Next: sign in, create a practice matter, then run ./install doctor --root "
        + shlex.quote(str(root))
    )
    console.note("The administrator password is not shown")


def _gateway_probe_address(environment: Mapping[str, str]) -> str:
    address = ipaddress.ip_address(_env(f"{LEGACY_ENV_PREFIX}BIND_ADDRESS", "127.0.0.1", environ=environment))
    if address.is_unspecified:
        return "127.0.0.1" if address.version == 4 else "::1"
    return str(address)


def _login_reachable(root: Path) -> bool:
    installation, _ = node_paths._installed_release(root)
    environment = private_files._dotenv(root / "compose.env")
    port = int(_env(f"{LEGACY_ENV_PREFIX}HTTPS_PORT", "8443", environ=environment))
    address = _gateway_probe_address(environment)
    host = private_files._valid_host(str(installation["server_name"]))
    # Bounded probes of the configured bind never follow redirects. They do not
    # establish browser certificate trust, sign-in, or remote reachability.
    def probe(route: str):
        connection = http.client.HTTPSConnection(address, port, timeout=5, context=ssl._create_unverified_context())
        try:
            connection.request("GET", route, headers={"Host": host})
            response = connection.getresponse()
            return response.status, response.getheader("WWW-Authenticate", ""), response.read(262_144)
        finally:
            connection.close()
    try:
        status, challenge, body = probe("/auth/login")
        if installation.get("auth") == "kerberos":
            health_status, health_challenge, _ = probe("/health")
            return status == health_status == 401 and "Negotiate" in challenge and "Negotiate" in health_challenge
        return status == 200 and (b"Exculpata" in body or (f"{LEGACY_PRODUCT}").encode() in body)
    except (OSError, ValueError, http.client.HTTPException):
        return False


def _selected_capabilities_ready(payload: Mapping[str, object], models: str) -> bool:
    capabilities = payload.get("capabilities")
    if not isinstance(capabilities, dict):
        return False
    if models in {"review", "all"} and not (
        capabilities.get("answering") == "ready"
        and capabilities.get("search") == "word + meaning"
    ):
        return False
    if models in {"transcription", "all"} and not str(
        capabilities.get("transcription", "")
    ).startswith("local WhisperX"):
        return False
    return True


_STARTUP_REMEDY = (
    "Inspect clamav-updater logs and fresh daily.* signatures, current free space on node/matter "
    "filesystems (builds can erode the 100 GiB reserve), and Docker bridge connectivity. "
    "See docs/INSTALL.md#startup-troubleshooting; correct the cause before resume or doctor."
)


def _startup_remedy(root: Path) -> str:
    try:
        record = json.loads((root / "installation.json").read_text(encoding="utf-8"))
        reserve = record.get("storage_reserve_gib") if isinstance(record, dict) else None
        if (isinstance(record, dict) and record.get("storage_profile") == "evaluation"
                and isinstance(reserve, int) and not isinstance(reserve, bool)):
            return _STARTUP_REMEDY.replace("the 100 GiB reserve", f"the {reserve} GiB evaluation reserve")
    except (OSError, UnicodeError, json.JSONDecodeError):
        pass
    return _STARTUP_REMEDY


def _installed_auth_mode(root: Path, installation: Mapping[str, object]) -> str:
    """Compare installation intent with saved configuration without echoing values."""
    expected = installation.get("auth")
    path = node_paths._app_env(root)
    if not path.is_file() or path.is_symlink():
        raise RuntimeError("saved authentication mode is unavailable")
    saved = private_files._dotenv(path).get("CASE_INTELLIGENCE_AUTH_MODE")
    if not isinstance(expected, str) or expected not in {"local", "oidc", "kerberos"} or saved != expected:
        raise RuntimeError("saved authentication mode disagrees with application configuration")
    return str(expected)


# The proof never leaves the app container, enters argv, or appears in output.
# A direct HTTP connection avoids proxy environment variables and redirects.
_AUTH_MODE_PROBE = f"""import hashlib, hmac, http.client, json
try:
    with open('{CONTAINER_DATA}/runtime/identity-session.key', 'rb') as stream:
        key = stream.read(33)
    if len(key) != 32:
        raise ValueError()
    proof = hmac.new(key, b'{LEGACY_STEM}/auth-mode-diagnostic/v1', hashlib.sha256).hexdigest()
    connection = http.client.HTTPConnection('127.0.0.1', 8786, timeout=5)
    try:
        connection.request('GET', '/internal/auth-mode', headers={{'{LEGACY_HEADER_PREFIX}Auth-Diagnostic': proof}})
        response = connection.getresponse()
        content = response.read(4097)
        if response.status != 200 or len(content) > 4096:
            raise ValueError()
        payload = json.loads(content)
        if not isinstance(payload, dict) or set(payload) != {{'auth_mode'}}:
            raise ValueError()
        if payload['auth_mode'] not in ('local', 'oidc', 'kerberos', 'preview', 'test'):
            raise ValueError()
    finally:
        connection.close()
    print(json.dumps(payload))
except Exception:
    raise SystemExit(1)
"""


def _running_auth_mode(root: Path, installation: Mapping[str, object]) -> str | None:
    """Read the live IdentityService; process environment is not effective state."""
    command = [*commands._compose(root, installation.get("profiles", [])),
               "exec", "-T", "app", "python", "-c", _AUTH_MODE_PROBE]
    try:
        result = host_probes._probe(command)
        if result.returncode != 0 or len(result.stdout) > 4096:
            return None
        payload = json.loads(result.stdout)
        if not isinstance(payload, dict) or set(payload) != {"auth_mode"}:
            return None
        mode = payload["auth_mode"]
        return mode if mode in ("local", "oidc", "kerberos", "preview", "test") else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _release_requires_dns_proof(release: Path) -> bool:
    """Recognize legacy rollback capsules without downgrading egress releases."""
    manifest = release / "RELEASE_MANIFEST.json"
    if manifest.exists() or manifest.is_symlink():
        try:
            if manifest.is_symlink():
                raise ValueError("symlinked manifest")
            metadata = json.loads(manifest.read_text(encoding="utf-8"))
            if not isinstance(metadata, dict):
                raise ValueError("invalid manifest")
            if "network_contract_version" in metadata:
                version = metadata["network_contract_version"]
                if type(version) is not int or version != 1:
                    raise ValueError("unsupported contract")
                return True
        except (OSError, ValueError) as exc:
            raise RuntimeError("restored release network contract is invalid or unsupported") from exc
    # Earlier egress capsules predate the explicit manifest field. Missing one
    # artifact must not turn a partial/damaged egress release into a legacy pass.
    artifacts = ("scripts/dns_boundary_probe.py", "config/egress-allowlist.toml", "deploy/egress-proxy")
    if any((release / name).exists() or (release / name).is_symlink() for name in artifacts):
        return True
    compose = (release / "compose.yaml").read_text(encoding="utf-8")
    return any(marker in compose for marker in ("egress-proxy", "app-egress", "CASE_INTELLIGENCE_OIDC_PROXY"))


def _wait_health(console: Console, root: Path, *, rollback: bool = False) -> None:
    settings, release = node_paths._installed_release(root)
    require_dns_proof = not rollback or _release_requires_dns_proof(release)
    expected_auth = _installed_auth_mode(root, settings)
    env = private_files._dotenv(root / "compose.env")
    host = private_files._valid_host(str(settings["server_name"]))
    port = int(_env(f"{LEGACY_ENV_PREFIX}HTTPS_PORT", "8443", environ=env))
    address = _gateway_probe_address(env)
    authority = f"[{address}]" if ":" in address else address
    url = f"https://{authority}:{port}/health"
    started = time.monotonic()
    deadline = started + 900
    next_report = started + 30
    last = "services are starting"
    console.note("Waiting for application health and sign-in readiness; elapsed 0s")
    for phase in ("running", "login_reachable", "basic_review", "selected_capabilities"):
        bootstrap._install_phase(root, phase, "checking")
    while time.monotonic() < deadline:
        payload = None
        try:
            if settings.get("auth") == "kerberos":
                compose = commands._compose(root, settings.get("profiles", []))
                probe = "import urllib.request; print(urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:8786/health',timeout=5).read(262144).decode())"
                result = commands._run(console, [*compose, "exec", "-T", "app", "python", "-c", probe], capture=True)
                payload = json.loads(result.stdout)
            else:
                request = urllib.request.Request(url, headers={"Host": host})
                with urllib.request.urlopen(request, timeout=5, context=ssl._create_unverified_context()) as response:
                    payload = json.loads(response.read(262_144))
        except (OSError, ValueError, subprocess.CalledProcessError, http.client.HTTPException) as exc:
            last = exc.__class__.__name__
        if isinstance(payload, dict) and accepts_product(payload.get("product")):
            effective_auth = _running_auth_mode(root, settings)
            if effective_auth is not None and effective_auth != expected_auth:
                raise RuntimeError(
                    f"running authentication mode {effective_auth} disagrees with installed mode {expected_auth}; "
                    "restore the intended authentication configuration and recreate the app before retrying doctor"
                )
            storage, capabilities = payload.get("storage", {}), payload.get("capabilities", {})
            base_ready = (payload.get("status") in {"ok", "degraded"} and isinstance(storage, dict)
                          and storage.get("status") == "ready" and isinstance(capabilities, dict)
                          and capabilities.get("source_review") == "ready"
                          and capabilities.get("malware_scan") in {"ready", "not required"})
            login_reachable = _login_reachable(root)
            login_ready = login_reachable and effective_auth == expected_auth
            selected_ready = base_ready and _selected_capabilities_ready(payload, str(settings.get("models", "none")))
            bootstrap._install_phase(root, "running", "complete")
            bootstrap._install_phase(root, "basic_review", "complete" if base_ready else "incomplete")
            bootstrap._install_phase(root, "login_reachable", "complete" if login_ready else "incomplete")
            bootstrap._install_phase(root, "selected_capabilities", "incomplete")
            if selected_ready and login_ready:
                if require_dns_proof:
                    host_probes._verify_installed_dns(root)
                    console.ok("DNS boundary :: internal memberships and container-local UDP/TCP A/AAAA/TXT challenges passed")
                else:
                    if not host_probes._docker_engine_meets_floor():
                        raise RuntimeError("Docker Engine 28.0.0 or newer is required even for legacy rollback; only the live DNS proof may be skipped.")
                    console.warn("Legacy rollback restored pre-egress health; DNS egress isolation is not verified")
                bootstrap._install_phase(root, "selected_capabilities", "complete")
                console.ok(f"Application health, selected capabilities and sign-in endpoint passed; authentication mode :: {expected_auth}")
                if payload.get("status") == "degraded":
                    console.warn("Basic review is available; an unselected optional capability remains unavailable")
                return
            last = "selected capabilities are incomplete" if base_ready else "basic review needs attention"
            if isinstance(storage, dict) and storage.get("reserve_satisfied") is False:
                last += "; storage reserve is unsatisfied: restore free space above the configured reserve; image builds may have consumed it"
            if isinstance(capabilities, dict) and capabilities.get("malware_scan") not in {"ready", "not required"}:
                last += "; malware scanning is unavailable: inspect clamav-updater logs and fresh daily.* signatures"
            if effective_auth is None:
                last += "; running authentication mode is unavailable: verify the app supports protected authentication diagnostics and recreate it with the intended configuration"
            if not login_reachable:
                last += "; sign-in endpoint is not reachable"
        observed = time.monotonic()
        if observed >= next_report:
            console.note(f"Waiting for application health and sign-in readiness; elapsed {int(observed - started)}s")
            next_report = observed + 30
        time.sleep(3)
    raise RuntimeError(f"node did not reach health before timeout ({last}). {_startup_remedy(root)}")
