"""Probe installed capabilities against the saved node configuration."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path
from typing import Mapping, Sequence
from installer_terminal import Console
from case_intelligence.legacy_names import LEGACY_STEM, name_value
from case_intelligence.embedding_index import (
    DEFAULT_EMBEDDING_MODEL, DEFAULT_EMBEDDING_REVISION, embedding_change_warning, load_embedding_index,
)
from case_intelligence.generator_schema import SchemaProbe
from case_intelligence.generator_config import validate_generator_url
from installer import bootstrap, capacity, commands, health, host_probes, node_paths, private_files


def _app_diagnostic_status(
    compose: Sequence[str], module: str, key: str, messages: frozenset[str], *, timeout: int, arguments: Sequence[str] = (),
) -> str | None:
    command = [*compose, "exec", "-T", "app", "python", "-m", module, *arguments]
    try:
        result = host_probes._probe(command, timeout=timeout)
        if result.returncode or len(result.stdout) > 4096:
            return None
        payload = json.loads(result.stdout)
        if not isinstance(payload, dict) or set(payload) != {key}:
            return None
        status = payload[key]
        return status if isinstance(status, str) and status in messages else None
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return None


def _doctor_speech_in_app(console: Console, root: Path) -> None:
    from case_intelligence.speech_endpoint import DIAGNOSTIC_MESSAGES

    status = _app_diagnostic_status(commands._compose(root, ()), "case_intelligence.speech_endpoint",
                                    "transcription", DIAGNOSTIC_MESSAGES, timeout=40)
    if status is None:
        console.warn("Transcription endpoint diagnostic unavailable. Check saved settings and the running app.")
        return
    console.note(f"transcription endpoint :: {status}")


def _doctor_media_enrichment(console: Console, root: Path, app_env: Mapping[str, str], *, dry_run: bool) -> None:
    from case_intelligence.media_endpoint_doctor import CHECKS, STATUS_MESSAGES
    from case_intelligence.retrieval_endpoint_config import configured_endpoint

    for capability, (role, label, inputs) in CHECKS.items():
        if not app_env.get(f"CASE_INTELLIGENCE_{role}_URL", "").strip():
            continue
        try:
            endpoint = configured_endpoint(role, app_env)
        except ValueError:
            console.warn(f"Invalid saved {label} settings. Check CASE_INTELLIGENCE_{role}_ configuration.")
            continue
        console.note(f"{label} destination :: {endpoint.model} at {endpoint.url} receives {inputs} with matter approval.")
        console.note(f"If {label} fails, review continues with the source transcript.")
        if dry_run:
            console.note(f"{label} endpoint not checked (dry run).")
            continue
        status = _app_diagnostic_status(commands._compose(root, ()), "case_intelligence.media_endpoint_doctor",
                                        capability, frozenset(STATUS_MESSAGES), timeout=40, arguments=(capability,))
        if status is None:
            console.warn(f"{label} endpoint diagnostic unavailable. Check the running app.")
        else:
            console.note(f"{label} endpoint :: {STATUS_MESSAGES[status]}")


def _doctor_ocr_in_app(console: Console, compose: Sequence[str]) -> None:
    from case_intelligence.ocr_diagnostic import DIAGNOSTIC_MESSAGES, FAILED

    status = _app_diagnostic_status(compose, "case_intelligence.ocr_diagnostic",
                                    "ocr", DIAGNOSTIC_MESSAGES, timeout=120)
    if status is None:
        console.warn("Local PDF OCR diagnostic unavailable. Check the installed app version and running service.")
    elif status == FAILED:
        console.warn(f"local PDF OCR :: {status}")
    else:
        console.note(f"local PDF OCR :: {status}")


def _doctor_shared_media_limits(console: Console, app_env: Mapping[str, str]) -> None:
    from case_intelligence.oidc_network_policy import MEDIA_ROLES, RELAY_LIMITS, issuer_authority, shared_relay_limits

    groups = {}
    for role in RELAY_LIMITS:
        if role == "OIDC":
            continue
        try:
            authority = issuer_authority(app_env.get(f"CASE_INTELLIGENCE_{role}_URL", ""))
        except ValueError:
            continue
        if authority:
            groups.setdefault(authority, []).append(role)
    for roles in groups.values():
        if len(roles) > 1 and any(role in MEDIA_ROLES for role in roles):
            limit = shared_relay_limits(roles)
            console.note(f"{', '.join(roles)} share a relay budget of {limit.bytes // 1024**2} MiB, "
                         f"{limit.seconds} seconds and {limit.connections} concurrent tunnel. "
                         "Use separate HTTPS authorities for independent budgets.")


def _doctor_generator(console: Console, root: Path, *, dry_run: bool) -> None:
    app_env = private_files._dotenv(node_paths._app_env(root))
    compose_env = private_files._dotenv(root / "compose.env")
    _doctor_shared_media_limits(console, app_env)
    if app_env.get("CASE_INTELLIGENCE_ASR_URL", "").strip():
        if dry_run:
            console.note("Transcription endpoint not checked (dry run).")
        else:
            _doctor_speech_in_app(console, root)
    _doctor_media_enrichment(console, root, app_env, dry_run=dry_run)
    if any(app_env.get(f"CASE_INTELLIGENCE_{role}_URL") for role in ("EMBEDDING", "RERANK")):
        if dry_run:
            console.note("Retrieval endpoints not checked (dry run).")
        else:
            command = [*commands._compose(root, ()), "exec", "-T", "app", "python", "-m", "case_intelligence.retrieval_endpoints"]
            try:
                result = host_probes._probe(command, timeout=65)
                if result.returncode or len(result.stdout) > 4096:
                    raise ValueError
                console.note("retrieval endpoints :: " + json.dumps(json.loads(result.stdout)))
            except (OSError, ValueError, subprocess.SubprocessError):
                console.warn("Retrieval endpoints not checked; app namespace diagnostic unavailable.")
    backend = app_env.get("CASE_INTELLIGENCE_GENERATOR_BACKEND", "").strip()
    if not backend:
        console.note("saved answer server :: not configured")
        return
    server = app_env.get("CASE_INTELLIGENCE_GENERATOR_SERVER", "").strip() or (
        "ollama" if backend == "ollama" else "vllm"
    )
    url = app_env.get("CASE_INTELLIGENCE_GENERATOR_URL", "").strip()
    model = app_env.get("CASE_INTELLIGENCE_GENERATOR_MODEL", "").strip()
    if url:
        try:
            validate_generator_url(url)
        except ValueError:
            console.warn("schema enforcement :: not checked; the saved generator URL is invalid")
            return
    console.note(f"saved answer server :: {server} {model} at {url}")
    embedding = compose_env.get(name_value("environment", suffix="EMBEDDING_MODEL")) or compose_env.get(name_value("environment", LEGACY_STEM, suffix="EMBEDDING_MODEL")) or DEFAULT_EMBEDDING_MODEL
    revision = compose_env.get(name_value("environment", suffix="EMBEDDING_REVISION")) or compose_env.get(name_value("environment", LEGACY_STEM, suffix="EMBEDDING_REVISION")) or DEFAULT_EMBEDDING_REVISION
    index_warning = embedding_change_warning(
        load_embedding_index(root / "state" / ("embedding-index" + ".json")),
        model=embedding,
        revision=revision,
    )
    if index_warning and not app_env.get("CASE_INTELLIGENCE_EMBEDDING_URL"):
        console.warn(index_warning)
    if dry_run:
        console.note("Dry run: the schema check was not sent")
        return
    hosts = (
        compose_env.get(name_value("environment", suffix="GENERATOR_ALLOWED_HOSTS"))
        or compose_env.get(name_value("environment", LEGACY_STEM, suffix="GENERATOR_ALLOWED_HOSTS"))
        or app_env.get("CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS")
        or "generator"
    )
    previous = os.environ.get("CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS")
    os.environ["CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS"] = hosts
    try:
        from case_intelligence.service_endpoints import validate_service_endpoint

        validate_service_endpoint(
            url,
            environment_name="CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS",
            label="generator endpoint",
        )
    except ValueError as exc:
        console.warn(f"schema enforcement :: not checked; {exc}")
        return
    finally:
        if previous is None:
            os.environ.pop("CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS", None)
        else:
            os.environ["CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS"] = previous
    _doctor_generator_in_app(console, root)


def _doctor_generator_in_app(console: Console, root: Path) -> None:
    command = [*commands._compose(root, ()), "exec", "-T", "app", "python", "-m", "case_intelligence.generator_doctor"]
    try:
        response = host_probes._probe(command, timeout=55)
        if response.returncode not in (0, 1) or len(response.stdout) > 4096:
            raise ValueError("schema probe unavailable")
        result = SchemaProbe(**json.loads(response.stdout))
        timeout_drift = (
            response.returncode == 1 and result.status == "unreachable"
            and isinstance(result.detail, str)
            and result.detail.startswith("CASE_INTELLIGENCE_GENERATOR_TIMEOUT ")
        )
        if response.returncode and not timeout_drift:
            raise ValueError("schema probe unavailable")
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        console.warn("schema enforcement :: not checked; the application network probe is unavailable")
        return
    console.note(f"running app schema enforcement :: {result.label}")
    console.note(result.detail)
    if result.fix:
        console.warn(result.fix)
    if timeout_drift:
        raise RuntimeError(result.detail)


def _doctor(console: Console, args: argparse.Namespace, root: Path) -> None:
    console.phase(1, "NODE DIAGNOSTIC", "Checking configuration, permissions, Compose graph, and live health")
    console.ok(f"naming generation :: {node_paths._node_names(root)}")
    required = (root / "compose.env", root / "installation.json", node_paths._app_env(root))
    for path in required:
        if not path.is_file() or path.is_symlink():
            raise RuntimeError(f"required node file is unavailable: {path}")
        console.ok(f"control file :: {path.name}")
    config, _ = node_paths._installed_release(root)
    expected_auth = health._installed_auth_mode(root, config)
    console.ok(f"saved authentication mode :: {expected_auth}")
    storage_profile, storage_reserve = capacity._assert_saved_storage_consistent(root, config)
    if storage_profile == "evaluation":
        console.ok(
            f"storage profile :: evaluation; {storage_reserve} GiB reserve; evaluation node, not for real case data"
        )
    else:
        console.ok(f"storage profile :: production; {storage_reserve} GiB reserve")
    profiles = list(config.get("profiles", []))
    compose = commands._compose(root, profiles)
    commands._run(console, [*compose, "config", "--quiet"], dry_run=args.dry_run)
    commands._run(console, [*compose, "ps"], dry_run=args.dry_run)
    if not args.dry_run:
        host_probes._verify_installed_package(root)
        console.ok("Installed package trust :: non-root app user, read-only container root and protected root-owned package verified")
        health._wait_health(console, root)
        _doctor_ocr_in_app(console, compose)
    else:
        console.note("Dry run: installed package protection, running authentication mode, DNS boundary and live health are not verified")
        console.note("Local PDF OCR not checked (dry run).")
    _doctor_generator(console, root, dry_run=args.dry_run)
    if not args.dry_run:
        installation, _ = node_paths._installed_release(root)
        bootstrap._record_prepared_phases(root, installation)
    console.ok("Node diagnostic complete")
