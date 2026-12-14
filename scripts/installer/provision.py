"""Stage containers and models, verify saved choices, and resume interrupted installs."""
from __future__ import annotations

import argparse
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Mapping, Sequence
from installer_terminal import Console
from case_intelligence.compat_env import env as _env, required_env as _required_env
from case_intelligence.legacy_names import (
    CURRENT_PRODUCT, LEGACY_ENV_PREFIX, LEGACY_PRODUCT, LEGACY_STEM,
)
from case_intelligence.generator_config import bundled_generator
from case_intelligence.hardware_profile import load_profiles
from case_intelligence.legacy_names import (
    LEGACY_CONTAINER_DATA as CONTAINER_DATA, LEGACY_CONTAINER_SECRETS as CONTAINER_SECRETS,
    LEGACY_CONTAINER_ACCOUNTS as CONTAINER_ACCOUNTS,
)
from installer import (
    bootstrap, capacity, choices, commands, hardware, health, host_probes, node_paths, preflight,
    private_files,
)
from installer.node_paths import STORAGE_MARKERS
from installer.bootstrap import INSTALL_PHASES


def _provision(
    console: Console,
    args: argparse.Namespace,
    root: Path,
    auth: str,
    models: str,
    admin_username: str | None,
    admin_display: str | None,
    *, model_cache_verified: bool = False, password_input: list[str] | None = None,
) -> None:
    if password_input is None:
        account_root = (getattr(args, 'account_root', root / 'accounts')
                        if args.enable_account_management else root / 'secrets')
        if auth == 'local' and not (account_root / 'local-accounts.json').exists() and (not admin_username or not admin_display):
            raise RuntimeError('unfinished local installation requires --admin-username and --admin-display-name when resumed')
        with bootstrap._bootstrap_password_input(args, root, auth) as values:
            return _provision(console, args, root, auth, models, admin_username, admin_display,
                              model_cache_verified=model_cache_verified, password_input=values)
    account_root = (getattr(args, 'account_root', root / 'accounts')
                    if args.enable_account_management else root / 'secrets')
    if auth == 'local' and not (account_root / 'local-accounts.json').exists():
        bootstrap._assert_unfinished_account_bootstrap(root)
    profiles = ["tools"]
    if not args.dry_run:
        for phase in INSTALL_PHASES[1:]:
            bootstrap._install_phase(root, phase, "incomplete")
    if models in {"all", "review"}:
        profiles.append("ai")
    if models in {"all", "transcription"}:
        profiles.append("transcription")
    if getattr(args, "transcription_history", False):
        profiles.append("transcription-history")
    compose = commands._compose(root, profiles, auth=auth, local_accounts=args.enable_account_management)

    build_detail = (
        "Building isolated application, gateway, database, and malware-scan images"
        if models == "none" and not profiles
        else "Building isolated application, gateway, and selected service images"
    )
    console.phase(5, "PREPARE RUNTIME", build_detail)
    if not args.dry_run:
        bootstrap._install_phase(root, "runtime", "checking")
    targets = _build_targets(auth, models, profiles)
    commands._run(console, [*compose, "build", *targets], dry_run=args.dry_run)
    if not args.dry_run:
        bootstrap._install_phase(root, "runtime", "complete")
    console.ok("Runtime images built")

    console.phase(6, "CONFIGURE SERVICES", "Initializing managed storage and attributed access")
    if args.dry_run:
        storage_root = args.storage_root or root / "matter-storage"
    else:
        installation, _release = node_paths._installed_release(root)
        configured_storage = installation.get("storage_root")
        if not isinstance(configured_storage, str):
            raise RuntimeError("installed matter storage path is invalid")
        storage_root = Path(configured_storage)
    storage_root = Path(storage_root)
    markers = tuple([storage_root / name for name in STORAGE_MARKERS])
    if not args.dry_run:
        bootstrap._install_phase(root, "storage", "checking")
    if not any(marker.exists() or marker.is_symlink() for marker in markers):
        commands._run(
            console,
            [*compose, "run", "--rm", "--no-deps", "account-admin", "storage", "init", "--root", f"{CONTAINER_DATA}/matter-storage"],
            dry_run=args.dry_run,
        )
    if not args.dry_run:
        # The storage tool validates the existing ownership marker without reset.
        commands._run(console, [*compose, "run", "--rm", "--no-deps", "account-admin", "storage", "status", "--root", f"{CONTAINER_DATA}/matter-storage"], capture=True)
        bootstrap._install_phase(root, "storage", "complete")
    account_directory = (getattr(args, "account_root", root / "accounts")
                         if args.enable_account_management else root / "secrets")
    account_container_file = f"{CONTAINER_ACCOUNTS}/local-accounts.json" if args.enable_account_management else f"{CONTAINER_SECRETS}/local-accounts.json"
    if not args.dry_run:
        bootstrap._install_phase(root, "administrator", "checking" if auth == "local" else "not-selected")
    if auth == "local" and not (account_directory / "local-accounts.json").exists():
        if not admin_username or not admin_display:
            raise RuntimeError(
                "unfinished local installation requires --admin-username and "
                "--admin-display-name when resumed"
            )
        if not args.dry_run and not password_input:
            raise RuntimeError('Initial account state changed; rerun preflight before initialization')
        password = "dry-run-password-placeholder" if args.dry_run else password_input.pop()
        try:
            commands._run(
                console,
                [*compose, "run", "--rm", "--no-deps", "-T", "account-admin", "accounts", "init", "--file", account_container_file, "--username", str(admin_username), "--display-name", str(admin_display), "--password-stdin"],
                input_value=password + "\n",
                dry_run=args.dry_run,
            )
        finally:
            password = ""
    if not args.dry_run and auth == "local":
        commands._run(console, [*compose, "run", "--rm", "--no-deps", "account-admin", "accounts", "list", "--file", account_container_file], capture=True)
        bootstrap._install_phase(root, "administrator", "complete")
    password_input.clear()
    console.ok("Managed storage boundary and identity control plane sealed")

    if models != "none":
        if not args.dry_run:
            bootstrap._install_phase(root, "models", "checking")
        console.phase(7, "OPEN MODEL VAULT", "Acquiring exact revisions, hashing artifacts, then cutting network access")
        languages = hardware._transcription_languages(args.transcription_languages)
        groups = ",".join(
            hardware._model_stage_groups(
                models,
                transcription_languages=languages,
                diarization=bool(args.enable_diarization),
            )
        )
        verification = commands._run(console, [*compose, "run", "--rm", "--no-deps", "-T", "model-stager", "verify",
            "--groups", groups, "--review-profile", args.review_model_profile,
            "--diarization-backend", args.diarization_backend], check=False, capture=True, dry_run=args.dry_run)
        # A dry-run may reuse the launcher's read-only receipt verification.
        # Real provisioning always rechecks through the selected runtime image.
        verified = model_cache_verified if args.dry_run else verification.returncode == 0
        if verified:
            console.ok("Existing model selection verified offline; staging and token entry skipped")
        else:
            token = None
            commands._run(console, [*compose, "run", "--rm", "--no-deps", "-T", "model-stager", "plan",
                "--groups", groups, "--review-profile", args.review_model_profile,
                "--diarization-backend", args.diarization_backend], dry_run=args.dry_run)
            if models in {"all", "transcription"} and not args.accept_model_terms:
                if args.non_interactive:
                    raise RuntimeError("transcription acquisition requires --accept-model-terms")
                console.warn("Review the displayed model/resource sources. punkt_tab data terms require operator review; the NLTK code license does not cover them automatically.")
                if not args.dry_run and input("Type ACCEPT after reviewing model and resource terms: ").strip() != "ACCEPT":
                    raise RuntimeError("model/resource terms were not acknowledged")
                args.accept_model_terms = True
            if (models in {"all", "transcription"} and args.enable_diarization
                    and args.diarization_backend == "community-1"):
                if not args.accept_model_terms:
                    if args.non_interactive:
                        raise RuntimeError("transcription staging requires --accept-model-terms")
                    console.warn("Community-1 is gated and CC-BY-4.0; accept its upstream terms before continuing")
                    if input("Type ACCEPT after reviewing the linked model terms: ").strip() != "ACCEPT":
                        raise RuntimeError("model terms were not accepted")
                token = "dry-run-token-placeholder" if args.dry_run else bootstrap._hf_token(args)
            command = [
                *compose,
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "model-stager",
                "stage",
                "--groups",
                groups,
                "--review-profile",
                args.review_model_profile,
                "--diarization-backend", args.diarization_backend,
            ]
            if args.accept_model_terms:
                command.append("--accept-model-terms")
            if token is not None:
                command.append("--token-stdin")
            try:
                commands._run(console, command, input_value=(token + "\n") if token else None, dry_run=args.dry_run)
            finally:
                token = None
        if models in {"all", "transcription"} and not args.dry_run:
            private_files._replace_env(root / "config" / "transcription.env", "TRANSCRIPTION_V2_PIPELINE", "whisperx")
        console.ok("Model vault sealed; runtime services retain no hub token")
        if not args.dry_run:
            bootstrap._install_phase(root, "models", "complete")
    elif not args.dry_run:
        bootstrap._install_phase(root, "models", "not-selected")

    if not args.dry_run:
        installation, _release = node_paths._installed_release(root)
        bootstrap._seal_provisioning(root, installation)
        bootstrap._install_phase(root, "prepared", "complete")

    if args.prepare_only:
        console.phase(8, "NODE ARMED", "Preparation complete; services intentionally remain stopped")
        console.ok(f"Resume with: ./install install --root {shlex.quote(str(root))} --resume")
        return
    console.phase(8, "START SERVICES", "Starting services and checking application health and sign-in readiness")
    active = []
    if models in {"all", "review"}:
        active.append("ai")
    if models in {"all", "transcription"}:
        active.append("transcription")
    if getattr(args, "transcription_history", False):
        active.append("transcription-history")
    runtime_compose = commands._compose(root, active, local_accounts=args.enable_account_management)
    if not args.dry_run:
        bootstrap._install_phase(root, "running", "checking")
    try:
        commands._run(console, [*runtime_compose, "up", "-d", "--remove-orphans"], dry_run=args.dry_run)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError("Service startup failed. " + health._startup_remedy(root)) from exc
    if not args.dry_run:
        host_probes._verify_installed_package(root)
        health._wait_health(console, root)
    product_name = LEGACY_PRODUCT if args.names == f"{LEGACY_STEM}" else CURRENT_PRODUCT
    console.ok(f"{product_name} node is online")


def _restore_model_options(
    args: argparse.Namespace,
    installation: Mapping[str, object],
    compose_env: Mapping[str, str],
    transcription_env: Mapping[str, str],
) -> None:
    """Validate the saved deployment's choices, never substitute an automatic plan."""
    languages = installation.get("transcription_languages", ["en"])
    topology = installation.get("gpu_topology", {})
    if (not isinstance(languages, list)
            or not all(isinstance(value, str) for value in languages)
            or not isinstance(topology, dict)):
        raise RuntimeError("installed model metadata is invalid")
    generator = topology.get("generator", [])
    if not isinstance(generator, list) or not all(isinstance(value, str) for value in generator):
        raise RuntimeError("installed GPU metadata is invalid")
    args.transcription_languages = ",".join(languages)
    args.enable_diarization = bool(installation.get("transcription_diarization", False))
    args.diarization_backend = str(installation.get("diarization_backend", "community-1"))
    if (args.diarization_backend not in {"community-1", "nemotron"}
            or (args.enable_diarization and transcription_env.get(
                "TRANSCRIPTION_V2_DIARIZATION_BACKEND", "community-1") != args.diarization_backend)):
        raise RuntimeError("installed diarization selections disagree")
    args.review_model_profile = str(installation.get("review_model_profile", "portable"))
    args.gpu_layout = _env(f"{LEGACY_ENV_PREFIX}GPU_LAYOUT", str(installation.get("gpu_layout", "shared")), environ=compose_env)
    args.generator_gpus = _env(f"{LEGACY_ENV_PREFIX}GENERATOR_GPU", ",".join(generator), environ=compose_env) or None
    # Match Compose's default when an older environment omits this setting.
    args.generator_dtype = _env(f"{LEGACY_ENV_PREFIX}GENERATOR_DTYPE", environ=compose_env) or "bfloat16"
    args.transcription_gpu = _env(f"{LEGACY_ENV_PREFIX}TRANSCRIPTION_GPU", topology.get("transcription"), environ=compose_env)
    args.retrieval_device = _env(f"{LEGACY_ENV_PREFIX}RETRIEVAL_DEVICE", str(topology.get("retrieval_device", "cpu")), environ=compose_env)
    args.retrieval_gpu = (_env(f"{LEGACY_ENV_PREFIX}RETRIEVAL_GPU", topology.get("retrieval_gpu"), environ=compose_env)
                          if args.retrieval_device == "cuda" else None)
    models = str(installation.get("models", "none"))
    if (args.review_model_profile not in {"portable", "quality"}
            or (models in {"review", "all"} and not args.generator_gpus)
            or (models in {"transcription", "all"} and not args.transcription_gpu)
            or (args.retrieval_device == "cuda" and not args.retrieval_gpu)):
        raise RuntimeError("installed model/GPU selections are incomplete")
    try:
        utilization = _env(f"{LEGACY_ENV_PREFIX}GENERATOR_GPU_UTILIZATION", environ=compose_env)
        args.generator_gpu_utilization = float(utilization) if utilization is not None else None
        minimum_free = transcription_env.get("TRANSCRIPTION_V2_MIN_FREE_VRAM_MB")
        args.transcription_min_free_vram_mib = int(minimum_free) if minimum_free is not None else None
    except (TypeError, ValueError) as exc:
        raise RuntimeError("installed GPU capacity settings are invalid") from exc


def _saved_node_arguments(args: argparse.Namespace, root: Path) -> tuple[dict[str, object], Path]:
    """Restore actual saved coordinates and check all mounts before any Compose call."""
    canonical = node_paths._existing_storage_path(args.root if args.root is not None else root)
    if canonical != root:
        raise RuntimeError("saved storage root does not match the selected node")
    # Validate controlled children before reading environment files through them.
    for name, directory in node_paths._paths(root).items():
        if name not in {"accounts", "storage"}:
            node_paths._existing_storage_path(directory)
    installation, release = node_paths._installed_release(root)
    if not isinstance(installation, dict):
        raise RuntimeError("installed node metadata is invalid")
    auth, models = installation.get("auth"), installation.get("models")
    profiles = installation.get("profiles")
    account_management = installation.get("local_account_management", False)
    if (auth not in {"local", "oidc", "kerberos"}
            or models not in {"none", "review", "transcription", "all"}
            or not isinstance(profiles, list) or any(profile not in {"ai", "transcription", "transcription-history"} for profile in profiles)
            or not isinstance(account_management, bool) or account_management and auth != "local"):
        raise RuntimeError("installed node metadata is invalid")
    for path in (root / "compose.env", node_paths._app_env(root), root / "config/transcription.env"):
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("saved node configuration is unavailable or unsafe")
    compose_env = private_files._dotenv(root / "compose.env")
    app_env = private_files._dotenv(node_paths._app_env(root))
    transcription_env = private_files._dotenv(root / "config/transcription.env")
    storage = installation.get("storage_root")
    if not isinstance(storage, str) or _env(f"{LEGACY_ENV_PREFIX}STORAGE_ROOT", environ=compose_env) != storage:
        raise RuntimeError("saved storage coordinates disagree with the Compose mount")
    args.root = canonical
    args.storage_root = node_paths._existing_storage_path(Path(storage))
    args.resume = True
    args.auth, args.models = auth, models
    tier = installation.get("model_tier")
    if tier is not None and (not isinstance(tier, str) or tier not in {
        p["id"] for p in load_profiles()["profiles"]
    }):
        raise RuntimeError("installed model tier is invalid")
    args.model_tier = tier
    external = installation.get("external_generator")
    if external is not None:
        if not isinstance(external, dict):
            raise RuntimeError("installed external generator record is invalid")
        server, url, model_name = external.get("server"), external.get("url"), external.get("model")
        if not isinstance(server, str) or not isinstance(url, str) or not isinstance(model_name, str):
            raise RuntimeError("installed external generator record is invalid")
        args.external_generator = server
        args.external_generator_url = url
        args.external_generator_model = model_name
        args.confirm_remote_generator = bool(external.get("remote_confirmed"))
        args.generator_egress_pins = app_env.get("CASE_INTELLIGENCE_GENERATOR_EGRESS_PINS", "")
        choices._external_from_args(args)
    args.enable_account_management = account_management
    paths = node_paths._paths(root, args.storage_root)
    mount_keys = {"config": "CONFIG", "secrets": "SECRETS", "runtime": "RUNTIME",
                  "storage": "STORAGE", "transcription": "TRANSCRIPTION", "state": "STATE", "models": "MODEL"}
    if account_management:
        saved_accounts = _env(f"{LEGACY_ENV_PREFIX}LOCAL_ACCOUNT_ROOT", environ=compose_env)
        if not isinstance(saved_accounts, str):
            raise RuntimeError("saved account storage mount is unavailable")
        args.account_root = node_paths._existing_storage_path(Path(saved_accounts))
    for name, key in mount_keys.items():
        saved = _env(f"{LEGACY_ENV_PREFIX}{key}_ROOT", environ=compose_env)
        if not isinstance(saved, str) or node_paths._existing_storage_path(Path(saved)) != paths[name]:
            raise RuntimeError("saved storage mount disagrees with the installed node layout")
    if app_env.get("CASE_INTELLIGENCE_AUTH_MODE") != auth:
        raise RuntimeError("saved authentication mode disagrees with application configuration")
    capacity._assert_saved_storage_consistent(root, installation)
    if auth == "local":
        expected_file = (f"{CONTAINER_ACCOUNTS}/local-accounts.json" if account_management
                         else f"{CONTAINER_SECRETS}/local-accounts.json")
        expected_management = f"{CONTAINER_ACCOUNTS}" if account_management else ""
        if (app_env.get("CASE_INTELLIGENCE_LOCAL_ACCOUNTS_FILE") != expected_file
                or app_env.get("CASE_INTELLIGENCE_LOCAL_ACCOUNT_MANAGEMENT_ROOT", "") != expected_management):
            raise RuntimeError("saved local-account paths disagree with the installed application configuration")
        account_root = args.account_root if account_management else root / "secrets"
        if not (account_root / "local-accounts.json").exists():
            bootstrap._assert_unfinished_account_bootstrap(root)
    server_name = installation.get("server_name")
    if not isinstance(server_name, str) or _env(f"{LEGACY_ENV_PREFIX}SERVER_NAME", environ=compose_env) != server_name:
        raise RuntimeError("saved HTTPS hostname coordinates disagree")
    args.server_name = private_files._valid_host(server_name)
    try:
        args.bind_address = _required_env(f"{LEGACY_ENV_PREFIX}BIND_ADDRESS", environ=compose_env)
        args.https_port = int(_required_env(f"{LEGACY_ENV_PREFIX}HTTPS_PORT", environ=compose_env))
        args.tls_cert = Path(_required_env(f"{LEGACY_ENV_PREFIX}TLS_CERT", environ=compose_env))
        args.tls_key = Path(_required_env(f"{LEGACY_ENV_PREFIX}TLS_KEY", environ=compose_env))
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("saved HTTPS coordinates are invalid") from exc
    if not args.tls_cert.is_absolute() or not args.tls_key.is_absolute():
        raise RuntimeError("saved HTTPS certificate paths must be absolute")
    args.transcription_history = "transcription-history" in profiles
    if args.transcription_history:
        if (models != "none" or profiles != ["transcription-history"] or
                transcription_env.get("TRANSCRIPTION_V2_HISTORY_ONLY") != "1" or
                app_env.get("CASE_INTELLIGENCE_TRANSCRIPTION_HISTORY_ONLY") != "1"):
            raise RuntimeError("Saved transcription history configuration is inconsistent.")
    _restore_model_options(args, installation, compose_env, transcription_env)
    if installation.get("bundled_models_retired") is True:
        if models != "none":
            raise RuntimeError("Retired model bundle conflicts with its saved profile.")
        choices._endpoint_only_arguments(args)
    return installation, release


def _saved_models_verified(args: argparse.Namespace, root: Path, release: Path) -> bool:
    """Check cached bytes offline before deciding whether a resumed download needs input."""
    if args.models == "none":
        return True
    model_root = root / "models"
    receipt = model_root / f".{LEGACY_STEM}-stage-receipt.json"
    if receipt.is_symlink() or not receipt.is_file():
        return False
    # Use this reviewed launcher's verifier (including the current receipt
    # format), while binding to the installed release's exact model catalog.
    tool = Path(__file__).parent.with_name("stage-models.py")
    catalog = release / "config/models.json"
    if tool.is_symlink() or not tool.is_file() or catalog.is_symlink() or not catalog.is_file():
        return False
    groups = hardware._model_stage_groups(args.models,
        transcription_languages=hardware._transcription_languages(args.transcription_languages),
        diarization=bool(args.enable_diarization))
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-S", str(tool), "verify", "--catalog", str(catalog),
             "--model-root", str(model_root), "--groups", ",".join(groups),
             "--review-profile", args.review_model_profile,
            "--diarization-backend", args.diarization_backend],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=1800, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _resume_node(console: Console, args: argparse.Namespace, root: Path) -> None:
    installation, _release = _saved_node_arguments(args, root)
    args.admin_username = args.admin_username or installation.get("initial_administrator")
    args.admin_display_name = args.admin_display_name or installation.get("initial_administrator_display_name")
    auth, models, profiles = args.auth, args.models, installation["profiles"]
    needs_model_staging = not _saved_models_verified(args, root, _release)
    if (needs_model_staging and args.non_interactive and args.enable_diarization
            and args.diarization_backend == "community-1"
            and not (args.accept_model_terms and args.hf_token_stdin)):
        raise RuntimeError("resumed model staging requires --accept-model-terms and --hf-token-stdin before runtime checks")
    prepared = bootstrap._provisioning_complete(root, installation)
    recover_running_gpu = prepared and models != "none" and not args.prepare_only
    preflight._preflight(console, models=models, dry_run=args.dry_run, args=args,
               needs_model_staging=needs_model_staging,
               defer_gpu_free_check=recover_running_gpu)
    with bootstrap._bootstrap_password_input(args, root, auth) as password_input:
        console.phase(2, "REJOIN NODE", "Using sealed identity, storage, model, and release coordinates")
        compose = commands._compose(root, profiles)
        commands._run(console, [*compose, "config", "--quiet"], dry_run=args.dry_run)
        running: list[str] = []
        if recover_running_gpu:
            if args.dry_run:
                console.note("Dry run: observe this node's running services, stop them if a selected model is running, then recheck GPU capacity; actual free-memory admission is deferred")
            else:
                enabled = {line for line in commands._run(console, [*compose, "config", "--services"], capture=True).stdout.splitlines() if line}
                # Compose may emit a bare newline when no service is running.
                # Ignore empty records only; malformed names must still fail closed.
                observed = {line for line in commands._run(console, [*compose, "ps", "--status", "running", "--services", "--orphans=false"], capture=True).stdout.splitlines() if line}
                if any(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", service) is None for service in enabled | observed):
                    raise RuntimeError("could not safely identify this node's running services")
                model_services = set()
                if models in {"review", "all"}:
                    model_services.add("generator")
                    if args.retrieval_device == "cuda":
                        model_services.add("retrieval")
                if models in {"transcription", "all"}:
                    model_services.add("transcription-worker")
                if enabled & observed & model_services:
                    running = sorted(enabled & observed)
        stop_attempted = False
        try:
            if running:
                console.note("Stopping this node's observed running services to release its model allocation")
                stop_attempted = True
                commands._run(console, [*compose, "stop", "--timeout", "120", *running])
            if recover_running_gpu and not args.dry_run:
                # Deferral never authorizes provisioning: even an empty running
                # model set must pass admission using actual free device memory.
                preflight._preflight(console, models=models, dry_run=False, args=args,
                           needs_model_staging=needs_model_staging)
            capacity._apply_storage_profile(args, root, dry_run=args.dry_run)
            if not args.dry_run:
                bootstrap._install_phase(root, "configuration", "complete")
            console.ok(f"release capsule :: {installation.get('release_id', 'legacy')}")
            if not prepared:
                console.warn("Prior boot stopped before the provisioning seal; validating and continuing existing state")
            else:
                console.note("Prepared phase receipt found; revalidating storage, accounts and the offline model selection")
            _provision(console, args, root, auth, models, args.admin_username, args.admin_display_name,
                       model_cache_verified=not needs_model_staging, password_input=password_input)
        except Exception as resume_error:
            if not stop_attempted:
                raise
            try:
                commands._run(console, [*compose, "start", *running])
            except Exception as restore_error:
                raise RuntimeError("resume failed and restoration also failed; inspect this node's service status before retrying") from restore_error
            raise RuntimeError("resume failed; previously running services were restarted, but health is not confirmed") from resume_error


def _build_targets(auth: str, models: str, profiles: Sequence[str] = ()) -> list[str]:
    targets = ["app", "gateway", "clamav", "postgres", "egress-proxy"]
    if auth == "kerberos":
        targets.append("kerberos-proxy")
    if models in {"all", "review"}:
        targets.append("retrieval")
    if models in {"all", "transcription"}:
        targets.extend(("transcription-api", "transcription-worker"))
    if "transcription-history" in profiles and "transcription-api" not in targets:
        targets.append("transcription-api")
    return targets


def _retire_bundle_settings(root: Path, app_path: Path, profiles: list[str]) -> None:
    compose_path = root / "compose.env"
    private_files._replace_env(compose_path, "COMPOSE_PROFILES", ",".join(profiles))
    private_files._replace_env(compose_path, "CASE_INTELLIGENCE_RETRIEVAL_WORKER_URL", "")
    saved = private_files._dotenv(app_path)
    if bundled_generator(saved.get("CASE_INTELLIGENCE_GENERATOR_URL", "")):
        for key in ("BACKEND", "URL", "MODEL"):
            private_files._replace_env(app_path, f"CASE_INTELLIGENCE_GENERATOR_{key}", "")
    if "transcription-history" in profiles:
        private_files._replace_env(app_path, "CASE_INTELLIGENCE_TRANSCRIPTION_HISTORY_ONLY", "1")
        private_files._replace_env(root / "config/transcription.env", "TRANSCRIPTION_V2_HISTORY_ONLY", "1")
