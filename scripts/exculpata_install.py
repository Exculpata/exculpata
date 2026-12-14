#!/usr/bin/env python3
"""Compose the Exculpata installer and its release transaction."""
from __future__ import annotations

import sys

from installer import PROJECT

sys.path[:0] = [str(PROJECT / "src"), str(PROJECT / "services" / "transcription" / "src")]
import argparse
import fnmatch
import getpass
import hashlib
import json
import os
import platform as platform
import secrets
import shutil
import subprocess
import time as time
from pathlib import Path
from typing import Mapping
from installer_terminal import C, Console
import model_bundle_migration as bundle_migration
from case_intelligence.compat_env import env as _env
from case_intelligence.legacy_names import LEGACY_ENV_PREFIX, LEGACY_PRODUCT, LEGACY_STEM, name_value
from case_intelligence.legacy_names import (
    LEGACY_CONTAINER_SECRETS as CONTAINER_SECRETS,
    LEGACY_CONTAINER_ACCOUNTS as CONTAINER_ACCOUNTS,
)
from installer import (
    bootstrap, capacity, choices, commands, diagnostics, hardware, health, host_probes, node_paths,
    preflight, private_files, provision, recovery, uninstall,
)
from installer.node_paths import (
    NamingError, hashlib_short, STORAGE_MARKERS as STORAGE_MARKERS, _legacy_account as _legacy_account,
    _detected_names as _detected_names, _node_names as _node_names, _active_names as _active_names,
    _default_server_name as _default_server_name, _server_name_prompt as _server_name_prompt,
    _select_names as _select_names, _default_root as _default_root, _selected_app_env as _selected_app_env,
    _app_env as _app_env, _installed_release as _installed_release,
    _storage_ancestors_safe as _storage_ancestors_safe, _storage_path_status as _storage_path_status,
    _existing_storage_path as _existing_storage_path,
    _matter_storage_layout_valid as _matter_storage_layout_valid,
    _storage_path_text_valid as _storage_path_text_valid, _absolute_tls_path as _absolute_tls_path,
    _storage_roots_compatible as _storage_roots_compatible, _service_home_ready as _service_home_ready,
    _paths as _paths, _mkdir_private as _mkdir_private,
    _create_private_directory as _create_private_directory, _prepare_directories as _prepare_directories,
)
from installer.private_files import (
    _write_env_values as _write_env_values, _private_write as _private_write,
    _credential_source_available as _credential_source_available,
    _credential_source_content as _credential_source_content,
    _oidc_secret_source_valid as _oidc_secret_source_valid,
    _kerberos_proxy_source_valid as _kerberos_proxy_source_valid, _read_identity as _read_identity,
    _account_format as _account_format, _saved_account_status as _saved_account_status,
    _private_copy as _private_copy, _secret as _secret, _generator_literal as _generator_literal,
    _env_text as _env_text, _dotenv as _dotenv, _valid_host as _valid_host, _replace_env as _replace_env,
    _atomic_private_write as _atomic_private_write,
)
from installer.commands import (
    _media_relay_environment as _media_relay_environment, _compose_environment as _compose_environment,
    _compose_action as _compose_action, _compose_output_action as _compose_output_action,
    _build_log as _build_log, _compose_build_targets as _compose_build_targets,
    _progress_counts as _progress_counts, _follow_docker_log as _follow_docker_log,
    _run_logged as _run_logged, _run as _run, _require as _require, _compose as _compose,
)
from installer.hardware import (
    GpuDevice, GpuInventoryError as GpuInventoryError, GpuPlan as GpuPlan,
    ReviewModelPlan as ReviewModelPlan, _required_gpu_count as _required_gpu_count,
    _parse_gpu_inventory as _parse_gpu_inventory, _gpu_selection as _gpu_selection, _gpu_plan as _gpu_plan,
    _review_model_plan as _review_model_plan, _resolve_gpu_plans as _resolve_gpu_plans,
    _transcription_languages as _transcription_languages, _model_stage_groups as _model_stage_groups,
)
from installer.choices import (
    IDENTITY_FIELDS, _parser as _parser, _external_from_args as _external_from_args,
    _collect_external_generator as _collect_external_generator,
    _apply_external_generator as _apply_external_generator, _ask as _ask, _choose as _choose,
    EXCULPATA_IDENTITY_FIELDS as EXCULPATA_IDENTITY_FIELDS, _identity_fields as _identity_fields,
    _collect_identity_choices as _collect_identity_choices,
    _identity_options_valid as _identity_options_valid, _saved_oidc_ca_valid as _saved_oidc_ca_valid,
    _saved_provider_options_valid as _saved_provider_options_valid,
    _endpoint_only_arguments as _endpoint_only_arguments, _add_solo_arguments as _add_solo_arguments,
)
from installer.host_probes import (
    _probe as _probe, _docker_engine_meets_floor as _docker_engine_meets_floor,
    _compose_version_meets_floor as _compose_version_meets_floor,
    _compose_meets_floor as _compose_meets_floor, _verify_installed_dns as _verify_installed_dns,
    _verify_installed_package as _verify_installed_package,
)
from installer.capacity import (
    _PRODUCTION_RESERVE_GIB as _PRODUCTION_RESERVE_GIB,
    _PRODUCTION_MIN_FREE_DISK_BYTES as _PRODUCTION_MIN_FREE_DISK_BYTES,
    _EVALUATION_DEFAULT_RESERVE_GIB as _EVALUATION_DEFAULT_RESERVE_GIB,
    _PRODUCTION_CAPACITY_TARGET_GIB as _PRODUCTION_CAPACITY_TARGET_GIB,
    _EVALUATION_MODEL_BYTES as _EVALUATION_MODEL_BYTES, _EVALUATION_IMAGE_BYTES as _EVALUATION_IMAGE_BYTES,
    StoragePlan as StoragePlan, _ceil_gib as _ceil_gib,
    _evaluation_payload_bytes as _evaluation_payload_bytes,
    _evaluation_capacity_target_gib as _evaluation_capacity_target_gib,
    _parse_evaluation_reserve as _parse_evaluation_reserve, _read_saved_storage as _read_saved_storage,
    _production_storage_plan as _production_storage_plan,
    _evaluation_storage_plan as _evaluation_storage_plan, _storage_plan as _storage_plan,
    _reserve_messages as _reserve_messages, _capacity_messages as _capacity_messages, _free_gib as _free_gib,
    _require_free_above as _require_free_above, _remove_env_keys as _remove_env_keys,
    _apply_storage_profile as _apply_storage_profile,
    _assert_saved_storage_consistent as _assert_saved_storage_consistent,
)
from installer.preflight import (
    PreflightCheck, PreflightResult, _collect_preflight as _collect_preflight,
    _render_preflight as _render_preflight, _preflight as _preflight,
)
from installer.bootstrap import (
    _PASSWORD_ATTEMPTS as _PASSWORD_ATTEMPTS, _PASSWORD_RULE as _PASSWORD_RULE,
    _password_problem as _password_problem, _dev_tty_openable as _dev_tty_openable,
    _password_interactive as _password_interactive, _prompt_line as _prompt_line,
    _answered_choices as _answered_choices, _password as _password,
    _assert_unfinished_account_bootstrap as _assert_unfinished_account_bootstrap,
    _bootstrap_password_input as _bootstrap_password_input, _hf_token as _hf_token,
    _provision_marker as _provision_marker, INSTALL_PHASES as INSTALL_PHASES,
    _install_progress as _install_progress, _install_phase as _install_phase,
    _record_prepared_phases as _record_prepared_phases, _provisioning_complete as _provisioning_complete,
    _seal_provisioning as _seal_provisioning,
)
from installer.health import (
    _handoff as _handoff, _node_online as _node_online, _gateway_probe_address as _gateway_probe_address,
    _login_reachable as _login_reachable, _selected_capabilities_ready as _selected_capabilities_ready,
    _STARTUP_REMEDY as _STARTUP_REMEDY, _startup_remedy as _startup_remedy,
    _installed_auth_mode as _installed_auth_mode, _AUTH_MODE_PROBE as _AUTH_MODE_PROBE,
    _running_auth_mode as _running_auth_mode, _release_requires_dns_proof as _release_requires_dns_proof,
    _wait_health as _wait_health,
)
from installer.provision import (
    _required_env as _required_env, _provision as _provision, _restore_model_options as _restore_model_options,
    _saved_node_arguments as _saved_node_arguments, _saved_models_verified as _saved_models_verified,
    _resume_node as _resume_node, _build_targets as _build_targets,
    _retire_bundle_settings as _retire_bundle_settings,
)
from installer.diagnostics import (
    _app_diagnostic_status as _app_diagnostic_status, _doctor_speech_in_app as _doctor_speech_in_app,
    _doctor_media_enrichment as _doctor_media_enrichment, _doctor_ocr_in_app as _doctor_ocr_in_app,
    _doctor_shared_media_limits as _doctor_shared_media_limits, _doctor_generator as _doctor_generator,
    _doctor_generator_in_app as _doctor_generator_in_app, _doctor as _doctor,
)
from installer.recovery import (
    _backup_tool as _backup_tool, _systemd_quote as _systemd_quote, _schedule_backup as _schedule_backup,
    _backup as _backup, _restore as _restore,
)
from installer.uninstall import (
    _PROJECT_NAME as _PROJECT_NAME, _DOCKER_ID as _DOCKER_ID, _docker_capture as _docker_capture,
    _owned_image as _owned_image, _image_tags_owned as _image_tags_owned,
    _remove_node_tree as _remove_node_tree, _refuse_broad_deletion as _refuse_broad_deletion,
    _uninstall_rows as _uninstall_rows, _docker_label as _docker_label,
    _checked_docker_ids as _checked_docker_ids, _classified_volumes as _classified_volumes,
    _classified_images as _classified_images, _docker_remove as _docker_remove, _uninstall as _uninstall,
)
del sys.path[:2]


VERSION = "0.1.0-beta.1"
RELEASE_IGNORED_PATTERNS = ("__pycache__", "*.pyc", ".pytest_cache", "*.egg-info", "build")
RELEASE_DIRECTORIES = (
    "benchmarks",
    "config",
    "deploy",
    "docs",
    "migrations",
    "requirements",
    "schemas",
    "scripts",
    "services",
    "src",
)
RELEASE_FILES = (
    ".dockerignore",
    ".env.example",
    "AGENTS.md",
    "CHANGELOG.md",
    "CODE_OF_CONDUCT.md",
    "CODING_STANDARDS.md",
    "CONTRIBUTING.md",
    "Dockerfile",
    "LICENSE",
    "NOTICE",
    "README.md",
    "SECURITY.md",
    "THIRD_PARTY_NOTICES.md",
    "compose.kerberos.yaml",
    "compose.local-accounts.yaml",
    "compose.yaml",
    "install",
    "pyproject.toml",
)


def _release_sources() -> tuple[Path, ...]:
    sources: list[Path] = []
    for name in (*RELEASE_DIRECTORIES, *RELEASE_FILES):
        source = PROJECT / name
        if not source.exists() or source.is_symlink():
            raise RuntimeError(f"release source is missing or unsafe: {name}")
        sources.append(source)
    return tuple(sources)


def _release_digest() -> str:
    digest = hashlib.sha256()
    for source in _release_sources():
        paths = [source] if source.is_file() else sorted(source.rglob("*"))
        for path in paths:
            relative_path = path.relative_to(PROJECT)
            if any(fnmatch.fnmatchcase(part, pattern)
                   for part in relative_path.parts
                   for pattern in RELEASE_IGNORED_PATTERNS):
                continue
            if path.is_symlink():
                raise RuntimeError(f"release source contains a symbolic link: {path}")
            if not path.is_file():
                continue
            relative = relative_path.as_posix()
            digest.update(relative.encode("utf-8") + b"\0")
            with path.open("rb") as handle:
                for block in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(block)
            digest.update(b"\0")
    return digest.hexdigest()


def _copy_release_entry(source: Path, destination: Path) -> None:
    if source.is_dir():
        shutil.copytree(
            source,
            destination,
            symlinks=False,
            ignore=shutil.ignore_patterns(*RELEASE_IGNORED_PATTERNS),
        )
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def _stage_release(console: Console, root: Path, *, dry_run: bool) -> tuple[str, Path]:
    digest = _release_digest()
    release_id = f"{VERSION}-{digest[:12]}"
    destination = root / "releases" / release_id
    if dry_run:
        console.ok(f"release capsule :: {release_id}")
        return release_id, destination
    releases = root / "releases"
    releases.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(releases, 0o700)
    if destination.exists():
        manifest = destination / "RELEASE_MANIFEST.json"
        if destination.is_symlink() or not manifest.is_file():
            raise RuntimeError("existing release capsule is unsafe")
        payload = json.loads(manifest.read_text(encoding="utf-8"))
        if payload.get("release_id") != release_id or payload.get("source_sha256") != digest:
            raise RuntimeError("existing release capsule failed integrity validation")
        console.ok(f"release capsule :: {release_id} (already staged)")
        return release_id, destination
    staging = Path(tempfile_name(releases, ".staging-release-"))
    staging.mkdir(mode=0o700)
    try:
        for source in _release_sources():
            _copy_release_entry(source, staging / source.name)
        manifest = {
            "format_version": 1,
            "network_contract_version": 1,
            "version": VERSION,
            "release_id": release_id,
            "source_sha256": digest,
        }
        (staging / "RELEASE_MANIFEST.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
        os.replace(staging, destination)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    console.ok(f"release capsule :: {release_id}")
    return release_id, destination


def tempfile_name(parent: Path, prefix: str) -> str:
    for _ in range(100):
        candidate = parent / f"{prefix}{secrets.token_hex(8)}"
        if not candidate.exists():
            return str(candidate)
    raise RuntimeError("could not allocate a release staging directory")


def _configure(
    console: Console,
    args: argparse.Namespace,
    root: Path,
    paths: Mapping[str, Path],
    release_id: str,
    release_path: Path,
    gpu_devices: tuple[GpuDevice, ...],
) -> tuple[str, str, str, str | None, str | None]:
    console.phase(4, "IDENTITY + FRONT DOOR", "Sealing sessions, service credentials, and HTTPS coordinates")
    names = node_paths._select_names(args, root)
    product = "Exculpata" if names == "exculpata" else f"{LEGACY_PRODUCT}"
    auth = args.auth
    if auth not in IDENTITY_FIELDS:
        raise RuntimeError("identity choices must be collected and checked before configuration")
    models = args.models or "none"
    storage_plan = capacity._storage_plan(models, args)
    if storage_plan.refusal:
        raise RuntimeError(storage_plan.refusal)
    transcription_languages = hardware._transcription_languages(
        args.transcription_languages
    )
    hardware._model_stage_groups(
        models,
        transcription_languages=transcription_languages,
        diarization=bool(args.enable_diarization),
    )
    gpu_plan, review_model = hardware._resolve_gpu_plans(args, models, gpu_devices)
    args.review_model_profile = review_model.profile
    server_name = private_files._valid_host(
        args.server_name
        or choices._ask(node_paths._server_name_prompt(names), node_paths._default_server_name(names), non_interactive=args.non_interactive)
    )
    bind = args.bind_address or choices._ask(
        "HTTPS bind address", "127.0.0.1", non_interactive=args.non_interactive
    )
    if not 1 <= args.https_port <= 65535:
        raise RuntimeError("HTTPS port is invalid")
    profile_values = []
    if models in {"all", "review"}:
        profile_values.append("ai")
    if models in {"all", "transcription"}:
        profile_values.append("transcription")

    postgres_password = "dry-run-secret" if args.dry_run else private_files._secret(paths["secrets"] / "postgres-password")
    if not args.dry_run:
        private_files._secret(paths["secrets"] / "transcription-token")
        dsn = f"host=postgres port=5432 dbname={LEGACY_STEM} user={LEGACY_STEM} password={postgres_password}\n"
        dsn_path = paths["secrets"] / "postgres-dsn"
        if not dsn_path.exists():
            private_files._private_write(dsn_path, dsn)

    tls_cert = node_paths._absolute_tls_path(args.tls_cert)
    tls_key = node_paths._absolute_tls_path(args.tls_key)
    if bool(tls_cert) != bool(tls_key):
        raise RuntimeError("--tls-cert and --tls-key must be supplied together")
    if tls_cert is None:
        if bind not in {"127.0.0.1", "::1"}:
            raise RuntimeError("a LAN bind requires an organization-trusted --tls-cert and --tls-key")
        tls_cert, tls_key = paths["tls"] / "tls.crt", paths["tls"] / "tls.key"
        if not tls_cert.exists() and not args.dry_run:
            commands._run(
                console,
                [
                    "openssl", "req", "-x509", "-newkey", "rsa:3072", "-sha256", "-nodes",
                    "-days", "825", "-subj", f"/CN={server_name}",
                    "-addext", f"subjectAltName=DNS:{server_name},IP:127.0.0.1",
                    "-keyout", str(tls_key), "-out", str(tls_cert),
                ],
            )
            os.chmod(tls_key, 0o600)
        console.warn("Generated a loopback smoke certificate; replace it before staff access")
    for value in (tls_cert, tls_key):
        if not args.dry_run and (value is None or not value.is_file() or value.is_symlink()):
            raise RuntimeError("TLS material is unavailable or unsafe")

    compose_values = {
        f"{LEGACY_ENV_PREFIX}COMPOSE_PROJECT": f"{names}-{hashlib_short(root)}",
        f"{LEGACY_ENV_PREFIX}IMAGE_NAMESPACE": f"{names}-{hashlib_short(root)}",
        f"{LEGACY_ENV_PREFIX}RELEASE_ID": release_id,
        f"{LEGACY_ENV_PREFIX}UID": os.getuid(),
        f"{LEGACY_ENV_PREFIX}GID": os.getgid(),
        f"{LEGACY_ENV_PREFIX}CONFIG_ROOT": paths["config"],
        f"{LEGACY_ENV_PREFIX}SECRETS_ROOT": paths["secrets"],
        f"{LEGACY_ENV_PREFIX}RUNTIME_ROOT": paths["runtime"],
        f"{LEGACY_ENV_PREFIX}STORAGE_ROOT": paths["storage"],
        f"{LEGACY_ENV_PREFIX}TRANSCRIPTION_ROOT": paths["transcription"],
        f"{LEGACY_ENV_PREFIX}STATE_ROOT": paths["state"],
        f"{LEGACY_ENV_PREFIX}MODEL_ROOT": paths["models"],
        f"{LEGACY_ENV_PREFIX}BIND_ADDRESS": bind,
        f"{LEGACY_ENV_PREFIX}HTTPS_PORT": args.https_port,
        f"{LEGACY_ENV_PREFIX}SERVER_NAME": server_name,
        f"{LEGACY_ENV_PREFIX}TLS_CERT": tls_cert,
        f"{LEGACY_ENV_PREFIX}TLS_KEY": tls_key,
        f"{LEGACY_ENV_PREFIX}GATEWAY_UPSTREAM": "app:8786",
        "COMPOSE_PROFILES": ",".join(profile_values),
        "CASE_INTELLIGENCE_RETRIEVAL_WORKER_URL": "http://retrieval:8787" if "ai" in profile_values else "",
        **(gpu_plan.environment() if models != "none" else {}),
        **(review_model.environment() if models != "none" else {}),
    }
    if names == "exculpata":
        compose_values = dict(compose_values, **{name_value("environment", suffix="APP_ENV_FILE"): name_value("app_env")})
        compose_values = dict(compose_values, EXCULPATA_STORAGE_NAMES="exculpata")
    if (root / "compose.env").is_file():
        saved = private_files._dotenv(root / "compose.env")
        for key in (f"{LEGACY_ENV_PREFIX}COMPOSE_PROJECT", f"{LEGACY_ENV_PREFIX}IMAGE_NAMESPACE"):
            compose_values = dict(compose_values, **{key: _env(key, f"{LEGACY_STEM}", environ=saved)})
        if "EXCULPATA_APP_ENV_FILE" in compose_values:
            compose_values = dict(compose_values, EXCULPATA_APP_ENV_FILE=node_paths._selected_app_env(paths["config"], saved, names=names).name)
    app_values: dict[str, object] = {
        "CASE_INTELLIGENCE_AUTH_MODE": auth,
        "CASE_INTELLIGENCE_SECURE_COOKIE": 1,
        "CASE_INTELLIGENCE_GENERATOR_BACKEND": "openai" if models in {"all", "review"} else "",
        "CASE_INTELLIGENCE_GENERATOR_URL": "http://generator:8000" if "ai" in profile_values else "",
        "CASE_INTELLIGENCE_GENERATOR_MODEL": review_model.served_name if "ai" in profile_values else "",
        "CASE_INTELLIGENCE_GENERATOR_TIMEOUT": 180,
        "CASE_INTELLIGENCE_GENERATION_CONCURRENCY": (
            review_model.generation_concurrency
        ),
        "CASE_INTELLIGENCE_TRANSCRIPTION_URL": "http://transcription-api:8510" if models in {"all", "transcription"} else "",
        "CASE_INTELLIGENCE_BACKGROUND_INGESTION": 1,
        "CASE_INTELLIGENCE_INGESTION_WORKERS": 2,
        "CASE_INTELLIGENCE_ANSWER_WORKERS": 2,
        "CASE_INTELLIGENCE_RESEARCH_WORKERS": 1,
        "CASE_INTELLIGENCE_FULL_REVIEW_WORKERS": 1,
        "CASE_INTELLIGENCE_FULL_REVIEW_SOURCE_CONCURRENCY": 2,
        "CASE_INTELLIGENCE_OCR_MODE": "expanded",
        "CASE_INTELLIGENCE_OCR_LANGUAGE": "eng",
        "CASE_INTELLIGENCE_MAX_OCR_PAGES": 500,
        "CASE_INTELLIGENCE_MALWARE_SCAN_MODE": "extended",
        "CASE_INTELLIGENCE_MAINTENANCE_ENABLED": 1,
        "CASE_INTELLIGENCE_MAINTENANCE_INTERVAL_SECONDS": 900,
        "CASE_INTELLIGENCE_AUTOMATIC_DISCOVERY": 1,
        "CASE_INTELLIGENCE_MATTER_QUOTA_GIB": 250,
        "CASE_INTELLIGENCE_UPLOAD_COLLECTION_GIB": 100,
        "CASE_INTELLIGENCE_MEDIA_FILE_GIB": 100,
        "CASE_INTELLIGENCE_DOCUMENT_FILE_MIB": 512,
        "CASE_INTELLIGENCE_STORAGE_RESERVE_GIB": 100 if storage_plan.profile == "production" else storage_plan.reserve_gib,
    }
    if (root / "compose.env").is_file():
        saved_served = _env(
            f"{LEGACY_ENV_PREFIX}GENERATOR_SERVED_NAME",
            "",
            environ=private_files._dotenv(root / "compose.env"),
        )
        if saved_served and "ai" in profile_values:
            compose_values = dict(compose_values, **{f"{LEGACY_ENV_PREFIX}GENERATOR_SERVED_NAME": saved_served})
            app_values = dict(app_values, CASE_INTELLIGENCE_GENERATOR_MODEL=saved_served)
    if storage_plan.profile == "evaluation":
        app_values = dict(app_values, CASE_INTELLIGENCE_STORAGE_PROFILE="evaluation")
    admin_username = admin_display = None
    if auth == "local":
        if args.enable_account_management:
            compose_values = dict(compose_values, **{f"{LEGACY_ENV_PREFIX}LOCAL_ACCOUNT_ROOT": paths["accounts"]})
            app_values = dict(app_values, CASE_INTELLIGENCE_LOCAL_ACCOUNTS_FILE=f"{CONTAINER_ACCOUNTS}/local-accounts.json")
            app_values = dict(app_values, CASE_INTELLIGENCE_LOCAL_ACCOUNT_MANAGEMENT_ROOT=f"{CONTAINER_ACCOUNTS}")
        else:
            app_values = dict(app_values, CASE_INTELLIGENCE_LOCAL_ACCOUNTS_FILE=f"{CONTAINER_SECRETS}/local-accounts.json")
        admin_username, admin_display = private_files._account_format()["normalized_account"](
            args.admin_username, args.admin_display_name)
    elif auth == "oidc":
        app_values = dict(app_values, **{
                "CASE_INTELLIGENCE_EXTERNAL_ORIGIN": f"https://{server_name}" + (f":{args.https_port}" if args.https_port != 443 else ""),
                "CASE_INTELLIGENCE_OIDC_ISSUER": args.oidc_issuer,
                "CASE_INTELLIGENCE_OIDC_EGRESS_PINS": args.oidc_egress_pins,
                "CASE_INTELLIGENCE_OIDC_CLIENT_ID": args.oidc_client_id,
                "CASE_INTELLIGENCE_OIDC_CLIENT_SECRET_FILE": f"{CONTAINER_SECRETS}/oidc-client-secret",
                "CASE_INTELLIGENCE_OIDC_ALLOWED_GROUPS": args.oidc_allowed_groups,
                "CASE_INTELLIGENCE_OIDC_ADMIN_GROUPS": args.oidc_admin_groups,
                "CASE_INTELLIGENCE_OIDC_SCOPES": "openid profile email",
            })
        if not args.dry_run and not (paths["secrets"] / "oidc-client-secret").exists():
            if args.oidc_client_secret_file is not None:
                private_files._private_copy(
                    args.oidc_client_secret_file.expanduser(),
                    paths["secrets"] / "oidc-client-secret",
                )
            elif args.non_interactive:
                raise RuntimeError(
                    "non-interactive OIDC installation requires "
                    "--oidc-client-secret-file"
                )
            else:
                private_files._private_write(
                    paths["secrets"] / "oidc-client-secret",
                    getpass.getpass("OIDC client secret: ") + "\n",
                )
    else:
        realm = args.kerberos_realm.strip().upper()
        compose_values = dict(compose_values, **{f"{LEGACY_ENV_PREFIX}KERBEROS_PRINCIPAL": f"HTTP/{server_name}@{realm}"})
        app_values = dict(app_values, **{
                "CASE_INTELLIGENCE_KERBEROS_REALM": realm,
                "CASE_INTELLIGENCE_KERBEROS_ALLOWED_GROUPS": args.kerberos_allowed_groups,
                "CASE_INTELLIGENCE_KERBEROS_ADMIN_GROUPS": args.kerberos_admin_groups,
                "CASE_INTELLIGENCE_KERBEROS_PROXY_SECRET_FILE": f"{CONTAINER_SECRETS}/kerberos-proxy-secret",
            })
        if not args.dry_run:
            private_files._secret(paths["secrets"] / "kerberos-proxy-secret")
            target_keytab = paths["secrets"] / f"{LEGACY_STEM}.keytab"
            if not target_keytab.exists():
                source_keytab = args.kerberos_keytab
                if source_keytab is None:
                    raise RuntimeError("Kerberos installation requires --kerberos-keytab")
                private_files._private_copy(source_keytab.expanduser(), target_keytab)
            if not Path("/var/lib/sss/pipes").is_dir() or not Path("/etc/krb5.conf").is_file():
                raise RuntimeError("Kerberos mode requires a working host SSSD/NSS join and /etc/krb5.conf")
        console.ok("Kerberos keytab and host NSS bridge selected")

    transcription_values = {
        "TRANSCRIPTION_V2_PIPELINE": "mock",
        "TRANSCRIPTION_V2_WORKER_ID": f"{LEGACY_STEM}-transcription-worker-1",
        "TRANSCRIPTION_V2_WORKER_POLL_SECONDS": 1,
        "TRANSCRIPTION_V2_LANGUAGE_CODES": (
            "auto," + ",".join(transcription_languages)
        ),
        "TRANSCRIPTION_V2_MODEL_MANIFEST": "/models/huggingface/hub/approved-model-manifest.json",
        "TRANSCRIPTION_V2_DIARIZATION_BACKEND": args.diarization_backend,
        "TRANSCRIPTION_V2_DIARIZATION_MODEL_PATH": (
            ("/models/huggingface/hub/models--nvidia--Nemotron-3-Diarization/"
             "snapshots/0f087031414a6616bda8228f447d915a70a25720"
             if args.diarization_backend == "nemotron" else
            "/models/huggingface/hub/models--pyannote--speaker-diarization-community-1/"
            "snapshots/3533c8cf8e369892e6b79ff1bf80f7b0286a54ee/config.yaml")
            if args.enable_diarization
            else ""
        ),
        "TRANSCRIPTION_V2_ALLOW_DEGRADED_DIARIZATION": (
            0 if args.enable_diarization else 1
        ),
        "TRANSCRIPTION_V2_MIN_FREE_VRAM_MB": (
            review_model.transcription_min_free_vram_mib
        ),
        "TRANSCRIPTION_V2_GPU_LOCK_PATH": f"/tmp/{LEGACY_STEM}-transcription-gpu.lock",
        "TRANSCRIPTION_V2_RETENTION_HOURS": 24,
        "TRANSCRIPTION_V2_MAX_RETENTION_HOURS": 24,
        "TRANSCRIPTION_V2_MAX_ACTIVE_JOB_HOURS": 48,
        "TRANSCRIPTION_V2_MAX_UPLOAD_BYTES": 5368709120,
        "TRANSCRIPTION_V2_MAX_BATCH_UPLOAD_BYTES": 21474836480,
        "TRANSCRIPTION_V2_MAX_FILES": 100,
        "TRANSCRIPTION_V2_MAX_RETAINED_JOBS_PER_OWNER": 100,
        "TRANSCRIPTION_V2_MAX_RETAINED_BYTES_PER_OWNER": 214748364800,
        "TRANSCRIPTION_V2_MAX_RETAINED_JOBS_GLOBAL": 400,
        "TRANSCRIPTION_V2_MAX_RETAINED_BYTES_GLOBAL": 858993459200,
        "TRANSCRIPTION_V2_MIN_FREE_DISK_BYTES": (
            107374182400 if storage_plan.profile == "production" else storage_plan.min_free_disk_bytes
        ),
        "TRANSCRIPTION_V2_MAX_MEDIA_DURATION_SECONDS": 43200,
        "TRANSCRIPTION_V2_DELIVERY_TOKEN_SECONDS": 600,
        "HF_HUB_OFFLINE": 1,
        "TRANSFORMERS_OFFLINE": 1,
        "HF_DATASETS_OFFLINE": 1,
        "PYANNOTE_METRICS_ENABLED": 0,
    }
    external = choices._apply_external_generator(args, app_values, compose_values, paths)
    if external is not None:
        console.ok(f"external generator :: {external.server} {external.model} at {external.url}")
        if not external.local_network:
            console.warn("Matter text will be sent to a host outside the local network")
    if not args.dry_run:
        compose_path = root / "compose.env"
        if compose_path.exists():
            for key, value in compose_values.items():
                private_files._replace_env(compose_path, key, str(value), add_missing_aliases=True)
        else:
            private_files._private_write(compose_path, private_files._env_text(compose_values, f"{product} Compose node", aliases=names == "exculpata"))
        private_files._write_env_values(node_paths._app_env(root, names=names), app_values, f"{product} application")
        private_files._write_env_values(paths["config"] / "transcription.env", transcription_values, f"{product} transcription")
        private_files._private_write(
            root / "installation.json",
            json.dumps(
                {
                    "format_version": 1,
                    **({"names": names} if names == "exculpata" else {}),
                    "version": VERSION,
                    "release_id": release_id,
                    "release_path": str(release_path),
                    "node_id": hashlib_short(root),
                    "storage_root": str(paths["storage"]),
                    **(
                        {"storage_profile": "evaluation", "storage_reserve_gib": storage_plan.reserve_gib}
                        if storage_plan.profile == "evaluation" else {}
                    ),
                    "auth": auth,
                    "local_account_management": bool(args.enable_account_management),
                    "initial_administrator": admin_username if auth == "local" else None,
                    "initial_administrator_display_name": admin_display if auth == "local" else None,
                    "tls_source": "operator" if args.tls_cert is not None else "loopback-smoke",
                    "models": models,
                    **({"model_tier": args.model_tier} if args.model_tier is not None else {}),
                    "transcription_languages": list(transcription_languages),
                    "transcription_diarization": bool(args.enable_diarization),
                    "diarization_backend": args.diarization_backend,
                    **({
                        "gpu_layout": gpu_plan.layout,
                        "gpu_topology": {
                            "visible_devices": len(gpu_devices),
                            "generator": list(gpu_plan.generator_gpus),
                            "transcription": gpu_plan.transcription_gpu,
                            "retrieval_device": gpu_plan.retrieval_device,
                            "retrieval_gpu": (
                                gpu_plan.retrieval_gpu
                                if gpu_plan.retrieval_device == "cuda"
                                else None
                            ),
                        },
                        "review_model_profile": review_model.profile,
                    } if models != "none" else {}),
                    **(
                        {"external_generator": {
                            "server": external.server,
                            "url": external.url,
                            "model": external.model,
                            "host": external.host,
                            "remote_confirmed": external.remote_confirmed,
                        }} if external is not None else {}
                    ),
                    "server_name": server_name,
                    "profiles": profile_values,
                },
                indent=2,
            )
            + "\n",
            replace=(root / "installation.json").exists(),
        )
    console.ok(f"Admin account :: {auth}")
    console.ok(f"model payload   :: {models}")
    if models != "none":
        console.ok(
            "GPU topology    :: "
            f"{gpu_plan.layout}; generator={','.join(gpu_plan.generator_gpus)}; "
            f"transcription={gpu_plan.transcription_gpu}; "
            f"retrieval={gpu_plan.retrieval_device}"
            + (
                f":{gpu_plan.retrieval_gpu}"
                if gpu_plan.retrieval_device == "cuda"
                else ""
            )
            + f"; visible={len(gpu_devices)}"
        )
    assigned = set(gpu_plan.generator_gpus)
    if models in {"transcription", "all"}:
        assigned.add(gpu_plan.transcription_gpu)
    if models in {"review", "all"} and gpu_plan.retrieval_device == "cuda":
        assigned.add(gpu_plan.retrieval_gpu)
    if len(gpu_devices) > len(assigned):
        console.note(
            f"GPU reserve     :: {len(gpu_devices) - len(assigned)} visible "
            "device(s) intentionally unassigned"
        )
    if models in {"review", "all"}:
        console.ok(
            f"review model    :: {review_model.profile} ({review_model.model_id})"
        )
    if not args.dry_run:
        bootstrap._install_phase(root, "configuration", "complete")
    console.ok(f"front door      :: https://{server_name}:{args.https_port}")
    return auth, models, server_name, admin_username, admin_display


def _update(console: Console, args: argparse.Namespace, root: Path) -> None:
    if bundle_migration.journal_exists(root) and not args.retire_bundled_models:
        raise RuntimeError("Complete interrupted migration using update --retire-bundled-models.")
    recovering = args.retire_bundled_models and bundle_migration.journal_exists(root)
    if recovering:
        if node_paths._existing_storage_path(args.root) != root:
            raise RuntimeError("Bundle recovery requires the canonical saved node root.")
        if args.dry_run:
            raise RuntimeError("Complete interrupted bundle migration using update --retire-bundled-models.")
        bundle_migration.restore_journal(root, private_files._atomic_private_write)
    installation, old_release = provision._saved_node_arguments(args, root)
    auth, models, old_profiles = args.auth, args.models, installation["profiles"]
    retire = args.retire_bundled_models and models != "none"
    profiles = old_profiles
    if retire:
        profiles = ["transcription-history"] if "transcription" in old_profiles else []
        choices._endpoint_only_arguments(args)
        models = args.models
    preflight._preflight(console, models=models, dry_run=args.dry_run, args=args,
               needs_model_staging=False, defer_gpu_free_check=True)
    old_compose = commands._compose(root, old_profiles, release=old_release, auth=auth)
    console.phase(2, "SNAPSHOT BEFORE MUTATION", "Requiring a recoverable checkpoint before swapping release capsules")
    backup_configured = (root / "config" / "backup.json").is_file()
    if backup_configured:
        commands._run(
            console,
            [sys.executable, str(recovery._backup_tool(root)), "backup", "--node-root", str(root)],
            dry_run=args.dry_run,
        )
        console.ok("Pre-update encrypted snapshot completed or safely deferred")
        status_path = root / "state" / "backup-status.json"
        if not args.dry_run:
            status = json.loads(status_path.read_text(encoding="utf-8"))
            if status.get("state") != "succeeded":
                raise RuntimeError("update requires a newly succeeded backup, not a deferred snapshot")
    elif not args.no_backup:
        raise RuntimeError(
            "backup is not configured; initialize it first or explicitly accept risk with --no-backup"
        )
    else:
        console.warn("Operator explicitly accepted an update without a recovery snapshot")

    console.phase(3, "LOAD NEW RELEASE CAPSULE", "Hashing an allowlisted source tree and preserving the prior runtime intact")
    release_id, release = _stage_release(console, root, dry_run=args.dry_run)
    if release_id == installation.get("release_id") and not retire:
        capacity._apply_storage_profile(args, root, dry_run=args.dry_run)
        console.ok("Node already runs this exact release capsule")
        if not args.dry_run:
            diagnostics._doctor(console, args, root)
        return
    old_installation_text = (root / "installation.json").read_bytes().decode("utf-8")
    old_compose_text = (root / "compose.env").read_bytes().decode("utf-8")
    app_path = node_paths._app_env(root)
    old_app_text = app_path.read_bytes().decode("utf-8")
    old_transcription_text = (root / "config" / "transcription.env").read_bytes().decode("utf-8")
    updated = dict(installation)
    updated.update(
        {
            "version": VERSION,
            "release_id": release_id,
            "release_path": str(release),
            "previous_release_id": installation.get("release_id", ""),
            "previous_release_path": str(old_release),
        }
    )
    if retire:
        if release_id == installation.get("release_id"):
            updated = dict(installation)
        updated.update(models="none", profiles=profiles, bundled_models_retired=True)
        for key in ("gpu_layout", "gpu_topology", "model_tier", "review_model_profile"):
            updated.pop(key, None)
        updated["transcription_diarization"] = False
    compose = commands._compose(root, profiles, release=release, auth=auth)
    console.phase(4, "FORGE REPLACEMENT RUNTIME", "Building versioned images without overwriting the rollback image set")
    try:
        if retire:
            if not args.dry_run and not recovering:
                bundle_migration.write_journal(root, bundle_migration.configuration(root, app_path), private_files._atomic_private_write)
            commands._run(console, [*old_compose, "stop", "--timeout", "120"], dry_run=args.dry_run)
            if not args.dry_run:
                if "transcription" in old_profiles:
                    bundle_migration.require_idle_media(root)
                provision._retire_bundle_settings(root, app_path, profiles)
        if not args.dry_run:
            private_files._replace_env(root / "compose.env", f"{LEGACY_ENV_PREFIX}RELEASE_ID", release_id)
            private_files._atomic_private_write(root / "installation.json", json.dumps(updated, indent=2) + "\n")
        capacity._apply_storage_profile(args, root, dry_run=args.dry_run)
        if retire and release_id == installation.get("release_id"):
            console.note("Reusing the running capsule’s images for this profile change")
        else:
            commands._run(console, [*compose, "build", *provision._build_targets(auth, models, profiles)], dry_run=args.dry_run)
        commands._run(console, [*compose, "config", "--quiet"], dry_run=args.dry_run)
        console.phase(5, "ATOMIC NODE SWAP", "Starting the new capsule and waiting for application and storage consensus")
        if hardware._required_gpu_count(models):
            console.note("Stopping this node to release its model allocation before checking actual free GPU memory")
            commands._run(console, [*old_compose, "stop", "--timeout", "120"], dry_run=args.dry_run)
            if args.dry_run:
                console.note("Dry run: actual free-memory admission is deferred until the node is stopped during update")
            else:
                # Never assume that all used VRAM belongs to this node: after
                # its scoped stop, competing allocations remain in this probe.
                preflight._preflight(console, models=models, dry_run=False, model_args=args,
                           needs_model_staging=False)
        commands._run(console, [*compose, "up", "-d", "--remove-orphans"], dry_run=args.dry_run)
        if not args.dry_run:
            host_probes._verify_installed_package(root)
            health._wait_health(console, root)
            bootstrap._seal_provisioning(root, updated)
            bootstrap._record_prepared_phases(root, updated)
            if (root / "state" / "backup-unit.json").is_file():
                recovery._schedule_backup(console, root, dry_run=False)
        if retire and not args.dry_run:
            (root / bundle_migration.JOURNAL).unlink()
        console.ok(f"Update committed :: {release_id}")
    except Exception as update_error:
        console.warn("New capsule failed acceptance; rolling back configuration and versioned images")
        rollback_error: Exception | None = None
        if not args.dry_run:
            try:
                if retire and bundle_migration.journal_exists(root):
                    bundle_migration.restore_journal(root, private_files._atomic_private_write)
                else:
                    private_files._atomic_private_write(root / ("compose" + ".env"), old_compose_text)
                    private_files._atomic_private_write(root / "installation.json", old_installation_text)
                    private_files._atomic_private_write(app_path, old_app_text)
                    private_files._atomic_private_write(root / "config" / "transcription.env", old_transcription_text)
                rollback = commands._compose(root, old_profiles, release=old_release, auth=auth)
                commands._run(console, [*rollback, "up", "-d", "--remove-orphans"])
                health._wait_health(console, root, rollback=True)
                if retire and bundle_migration.journal_exists(root):
                    (root / bundle_migration.JOURNAL).unlink()
                console.ok("Prior release restored and healthy")
            except Exception as exc:
                rollback_error = exc
                console.warn("Prior capsule did not recover; operator intervention is required")
        if rollback_error is not None:
            raise RuntimeError(
                f"update failed ({update_error}); rollback also failed ({rollback_error})"
            ) from update_error
        raise RuntimeError(f"update failed and rollback was attempted: {update_error}") from update_error


def _retired_bundle(profile: str) -> PreflightResult:
    return PreflightResult((PreflightCheck(
        "model-profile", "fail", f"The {profile} bundle is retired for new installations.",
        "Install the workspace with operator-managed model APIs", True,
        "Omit --models or choose --models none. Configure each API using docs/MODEL_CONFIGURATION.md. "
        "For an existing installation use --resume with its saved root.",
    ),))


def _cli_preflight(args: argparse.Namespace) -> PreflightResult:
    node_paths._select_names(args, args.root)
    if args.resume and (args.root / "installation.json").is_file():
        root = args.root.resolve(strict=False)
        installation, release = provision._saved_node_arguments(args, root)
        args.admin_username = args.admin_username or installation.get("initial_administrator")
        args.admin_display_name = args.admin_display_name or installation.get("initial_administrator_display_name")
        return preflight._collect_preflight(args.models, args, needs_model_staging=not provision._saved_models_verified(args, root, release))
    if args.models not in {None, "none"}:
        return _retired_bundle(args.models)
    return preflight._collect_preflight("none", args)


def main() -> int:
    args = choices._parser().parse_args()
    if args.enable_account_management and (args.command not in {"install", "preflight"} or args.auth != "local"):
        choices._parser().error("--enable-account-management requires install or preflight with explicit --auth local; existing nodes retain their saved account configuration")
    console = Console(
        color=not (args.no_color or args.plain),
        animation=not (args.no_animation or args.no_color or args.plain),
        quiet=args.quiet,
    )
    if args.solo and not args.docker:
        if args.command != "install":
            choices._parser().error("--solo is only supported with the install command")
        from case_intelligence.solo_runtime import (
            SoloCapabilities,
            SoloConfig,
            default_solo_data_dir,
            resolve_solo_generator_config,
            run_solo,
        )

        capabilities = SoloCapabilities(
            docker=False,
            postgres=args.postgres,
            clamav=args.clamav,
            transcription=args.transcription,
            multi_user=args.multi_user,
        )
        try:
            solo_auth = args.auth or "preview"
            generator = resolve_solo_generator_config(
                external_generator=args.external_generator,
                external_generator_url=args.external_generator_url,
                external_generator_model=args.external_generator_model,
                generator_egress_pins=args.generator_egress_pins,
                confirm_remote_generator=args.confirm_remote_generator,
                external_generator_api_key_stdin=args.external_generator_api_key_stdin,
                local_llm=getattr(args, "local_llm", None),
                local_llm_model=getattr(args, "local_llm_model", None),
                local_llm_port=getattr(args, "local_llm_port", None),
            )
            config = SoloConfig(
                data_dir=args.root or default_solo_data_dir(),
                port=args.port,
                auth_mode=solo_auth,
                generator=generator,
            )
            return run_solo(config, capabilities=capabilities, dry_run=args.dry_run)
        except (OSError, RuntimeError, ValueError) as exc:
            console.warn(f"Solo stopped :: {exc}")
            return 1
    if args.retire_bundled_models and args.command != "update":
        choices._parser().error("--retire-bundled-models requires update")
    if args.json and args.command != "preflight":
        choices._parser().error("--json is only supported by the preflight command")
    if args.command == "preflight":
        args.root = (args.root or node_paths._default_root()).expanduser()
        try:
            result = _cli_preflight(args)
        except (OSError, RuntimeError, ValueError) as exc:
            resuming = bool(args.resume and (args.root / "installation.json").is_file())
            if resuming:
                result = PreflightResult((PreflightCheck(
                    "saved-node", "fail",
                    str(exc) if isinstance(exc, NamingError) else "Saved node configuration or storage coordinates are unavailable or unsafe",
                    "Inspect the existing node using its canonical account, storage and model configuration", True,
                    "Restore a valid installation record, saved configuration and accessible protected mounts before resuming. Preflight does not change the saved account mode or paths.",
                ),))
            else:
                result = PreflightResult((PreflightCheck(
                    "preflight", "fail", str(exc) or "Preflight options or paths are invalid",
                    "Validate fresh installation options before creating node state", True,
                    "Correct the reported installation option or path and rerun preflight.",
                ),))
        if args.json:
            print(json.dumps(result.payload(), indent=2))
        else:
            preflight._render_preflight(console, result)
        return 0 if result.ready else 1
    console.banner(args.command, VERSION)
    try:
        if args.command == "uninstall" and args.root is None:
            raise RuntimeError("uninstall requires --root. Nothing was removed.")
        if args.root is None:
            default_root = node_paths._default_root()
            args.root = Path(
                choices._ask(
                    "Installation state root",
                    str(default_root),
                    non_interactive=args.non_interactive,
                )
            )
        if not node_paths._storage_path_text_valid(args.root):
            raise RuntimeError("installation root cannot contain control characters")
        root = args.root.expanduser().resolve(strict=False)
        node_paths._select_names(args, root)
        if bundle_migration.journal_exists(root) and args.command in {"install", "update"} and not args.retire_bundled_models:
            raise RuntimeError("An interrupted model migration needs update --retire-bundled-models on this root.")
        if args.command == "uninstall":
            uninstall._uninstall(console, args, root)
            return 0
        if args.command == "doctor":
            diagnostics._doctor(console, args, root)
            health._handoff(console, root, dry_run=args.dry_run)
            return 0
        if args.command == "backup":
            recovery._backup(console, args, root)
            console.line(console.paint("  >>> VAULT SNAPSHOT COMPLETE <<<", C.green + C.bold))
            return 0
        if args.command == "restore":
            recovery._restore(console, args, root)
            console.line(console.paint("  >>> RECOVERY DRILL VERIFIED <<<", C.green + C.bold))
            return 0
        if args.command == "update":
            with bundle_migration.lifecycle_lock(root):
                _update(console, args, root)
            health._handoff(console, root, dry_run=args.dry_run)
            console.line(console.paint("  >>> NODE UPGRADE COMPLETE <<<", C.green + C.bold))
            return 0
        if args.resume and (root / "installation.json").is_file():
            with bundle_migration.lifecycle_lock(root):
                if bundle_migration.journal_exists(root):
                    raise RuntimeError("Complete interrupted migration using update --retire-bundled-models.")
                provision._resume_node(console, args, root)
            health._handoff(console, root, dry_run=args.dry_run)
            return 0
        if args.models not in {None, "none"}:
            preflight._render_preflight(console, _retired_bundle(args.models))
            return 1
        offer_answer_server = args.models is None and not (
            args.password_stdin or args.hf_token_stdin or args.external_generator_api_key_stdin
        )
        models = args.models or "none"
        args.models = models
        if offer_answer_server or any((args.external_generator, args.external_generator_url, args.external_generator_model)):
            choices._collect_external_generator(console, args)
        if args.storage_root is None and not args.non_interactive:
            args.storage_root = Path(
                choices._ask(
                    "Managed matter storage root",
                    str(root / "matter-storage"),
                    non_interactive=False,
                )
            )
        if args.bind_address is None and not args.non_interactive:
            args.bind_address = choices._ask("HTTPS bind address", "127.0.0.1", non_interactive=False)
        if (
            not args.non_interactive
            and args.bind_address not in {None, "127.0.0.1", "::1"}
        ):
            if args.tls_cert is None:
                cert = choices._ask("Path to TLS certificate PEM file", "", non_interactive=False).strip()
                if cert:
                    args.tls_cert = Path(cert)
            if args.tls_key is None:
                key = choices._ask("Path to TLS private key PEM file", "", non_interactive=False).strip()
                if key:
                    args.tls_key = Path(key)
            port_text = choices._ask("HTTPS port", str(args.https_port), non_interactive=False).strip()
            try:
                args.https_port = int(port_text)
            except ValueError as exc:
                raise RuntimeError("HTTPS port must be an integer between 1 and 65535") from exc
        if not args.server_name:
            args.server_name = choices._ask(
                node_paths._server_name_prompt(args.names), node_paths._default_server_name(args.names), non_interactive=args.non_interactive
            )
        # Reject an invalid hostname before asking unrelated identity questions.
        private_files._valid_host(args.server_name)
        choices._collect_identity_choices(args)
        args.root = args.root.expanduser()
        # Resolve storage, TLS and the complete hardware plan before creating
        # state. Dry-run discovery uses the same read-only prerequisite checks.
        gpu_devices = preflight._preflight(console, models=models, dry_run=args.dry_run, args=args)
        with bootstrap._bootstrap_password_input(args, root, args.auth) as password_input:
            paths = node_paths._prepare_directories(
                console,
                root,
                storage_root=args.storage_root,
                resume=args.resume,
                dry_run=args.dry_run,
            )
            console.phase(3, "LOAD RELEASE CAPSULE", "Hashing and staging only the deployable open-source tree")
            release_id, release_path = _stage_release(console, root, dry_run=args.dry_run)
            auth, models, _server_name, admin_user, admin_display = _configure(
                console, args, root, paths, release_id, release_path, gpu_devices
            )
            provision._provision(console, args, root, auth, models, admin_user, admin_display, password_input=password_input)
        console.line()
        health._handoff(console, root, dry_run=args.dry_run)
        return 0
    except (OSError, RuntimeError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        console.line()
        console.warn(f"{args.command[:1].upper()}{args.command[1:]} stopped :: {exc}")
        if (not args.dry_run and args.command != "uninstall" and "root" in locals()
                and (root / "installation.json").is_file()):
            try:
                health._handoff(console, root)
            except (OSError, RuntimeError, KeyError, ValueError):
                console.warn("Handoff unavailable; inspect the retained node configuration before resuming")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
