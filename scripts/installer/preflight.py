"""Read-only readiness decisions and operator explanations."""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import platform
import shutil
import subprocess
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from installer_terminal import Console
from case_intelligence.legacy_names import LEGACY_PRODUCT, LEGACY_STEM, name_value
from installer import bootstrap, capacity, choices, hardware, host_probes, node_paths, private_files
from installer.hardware import GpuInventoryError, GpuDevice


@dataclass(frozen=True)
class PreflightCheck:
    name: str
    state: str
    observed: str
    required_capability: str
    blocking: bool
    remedy: str


@dataclass(frozen=True)
class PreflightResult:
    checks: tuple[PreflightCheck, ...]
    devices: tuple[GpuDevice, ...] = ()

    @property
    def ready(self) -> bool:
        return not any(check.blocking and check.state != "pass" for check in self.checks)

    def payload(self) -> dict[str, object]:
        return {"schema_version": 1, "ready": self.ready,
                "checks": [asdict(check) for check in self.checks]}


def _collect_preflight(models: str, args: argparse.Namespace | None = None, *,
                       model_args: argparse.Namespace | None = None,
                       needs_model_staging: bool = True,
                       defer_gpu_free_check: bool = False) -> PreflightResult:
    checks: list[PreflightCheck] = []
    devices: tuple[GpuDevice, ...] = ()

    def add(name: str, passed: bool, observed: str, capability: str, remedy: str,
            *, blocking: bool = True) -> None:
        checks.append(PreflightCheck(name, "pass" if passed else "fail", observed,
                                     capability, blocking, "" if passed else remedy))

    supported = platform.system() == "Linux" and platform.machine().lower() in {"x86_64", "amd64"}
    add("host", supported, "Linux x86-64" if supported else "Unsupported operating system or architecture",
        "Run the Linux application node", "Use a dedicated x86-64 Linux host; this launcher does not provision other platforms.")
    if not supported:
        return PreflightResult(tuple(checks))
    add("ownership", os.geteuid() != 0 and os.getegid() != 0,
        "Non-root account and primary group" if os.geteuid() != 0 and os.getegid() != 0 else "Root account or primary group",
        "Own application state without running containers as root",
        "Run as a dedicated non-root service account with a non-root primary group. Have an administrator assign only the dedicated node and storage directories to it.")
    home_ready = node_paths._service_home_ready()
    names = getattr(args or model_args, "names", None) or "exculpata"
    add("service-home", home_ready,
        "Owner-only HOME is accessible" if home_ready else "HOME is missing, unsafe, or inaccessible",
        "Let Compose and build tools create service-account client state",
        f"Have an administrator prepare /var/lib/{names}-home for a new service account, or repair the existing account HOME without moving it. Require mode 0700 and a root/service-owned parent chain without symlinks or replaceable shared directories, set the account home, and start a new service-account session with that HOME. See docs/INSTALL.md#service-account-home.")
    docker = shutil.which("docker") is not None
    add("docker", docker, "Docker CLI available" if docker else "Docker CLI missing",
        "Build and run application containers", "Install Docker Engine and the Compose v2 plugin using the Docker Linux installation instructions in docs/INSTALL.md.")
    for name, command, capability, remedy in (
        ("docker-access", ["docker", "info", "--format", "{{.ServerVersion}}"], "Access the container engine",
         "Start Docker and arrange approved engine access for the service account. Without systemd PID 1, have the host administrator manage dockerd directly; see docs/INSTALL.md#atypical-docker-hosts. Do not make the Docker socket world-writable; engine access is privileged."),
        ("compose", ["docker", "compose", "version", "--short"], "Run the application service definition",
         "Install Docker Compose v2.20.2 or newer (required for optional depends_on.required), then rerun this command as the service account."),
    ):
        if not docker:
            checks.append(PreflightCheck(name, "unknown", "Docker CLI is required to check this", capability, True, remedy))
            continue
        try:
            passed = host_probes._probe(command).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            passed = False
        add(name, passed, "Available" if passed else "Unavailable or diagnostic timed out", capability, remedy)
    compose_floor = docker and host_probes._compose_meets_floor()
    add("compose-version", compose_floor,
        "Docker Compose 2.20.2 or newer" if compose_floor else "Docker Compose version is below 2.20.2, unknown, or unavailable",
        "Support optional depends_on.required service definitions",
        "Install Docker Compose v2.20.2 or newer, then rerun this command as the service account.")
    dns_engine = docker and host_probes._docker_engine_meets_floor()
    add("docker-dns-version", dns_engine,
        "Docker Engine 28.0.0 or newer; live DNS acceptance still required" if dns_engine else "Docker Engine version is below 28.0.0, prerelease, unknown or unavailable",
        "Require the supported Engine floor independently of live DNS proof",
        "Use Docker Engine 28.0.0 or newer with a recognized release version. Older-engine backports are not an exception. Startup, update and doctor must also pass the container-local DNS challenge. See docs/NETWORK_EGRESS.md.")
    storage_plan = capacity._storage_plan(models, args)
    if docker:
        try:
            driver_probe = host_probes._probe(["docker", "info", "--format", "{{.Driver}}"])
            driver = driver_probe.stdout.strip() if driver_probe.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            driver = ""
        driver_remedy = (
            "Inspect docker info on the engine host. On nested hosts prefer fuse-overlayfs over vfs when supported; budget build space above the 100 GiB runtime reserve. See docs/INSTALL.md#atypical-docker-hosts."
            if storage_plan.profile == "production"
            else "Inspect docker info on the engine host. On nested hosts prefer fuse-overlayfs over vfs when supported; "
            f"budget build space above the {storage_plan.reserve_gib} GiB evaluation reserve. See docs/INSTALL.md#atypical-docker-hosts."
        )
        add("docker-storage-driver", bool(driver) and driver != "vfs",
            "VFS copies image layers" if driver == "vfs" else
            ("Non-VFS driver reported" if driver else "Storage driver unavailable"),
            "Preserve disk headroom during image builds",
            driver_remedy, blocking=False)
    openssl = shutil.which("openssl") is not None
    add("openssl", openssl, "OpenSSL available" if openssl else "OpenSSL missing",
        "Prepare HTTPS", "Install the distribution OpenSSL package; retain HTTPS and secure cookies.")

    options = model_args if model_args is not None else args
    if options is not None:
        try:
            languages = hardware._transcription_languages(options.transcription_languages)
            hardware._model_stage_groups(models, transcription_languages=languages,
                                diarization=bool(options.enable_diarization))
            model_options_ok = True
        except RuntimeError:
            model_options_ok = False
        add("model-options", model_options_ok,
            "Selected model options are compatible" if model_options_ok else "Selected model options conflict or use an unsupported language",
            "Stage the selected AI capabilities",
            "Choose --transcription-languages en, es, or en,es. Enable diarization only with --models transcription or all.")
        if any((
            getattr(options, "external_generator", None),
            getattr(options, "external_generator_url", None),
            getattr(options, "external_generator_model", None),
            (getattr(options, "generator_egress_pins", "") or "").strip(),
        )):
            try:
                endpoint = choices._external_from_args(options)
                if endpoint is None:
                    raise RuntimeError(
                        "Generator egress pins require --external-generator, "
                        "--external-generator-url, and --external-generator-model."
                    )
                external_ok = True
                external_observed = "External answer server options are valid"
                external_remedy = ""
            except RuntimeError as exc:
                external_ok = False
                external_observed = str(exc)
                external_remedy = (
                    "Supply --external-generator, an HTTPS --external-generator-url (no path or loopback), "
                    "--external-generator-model, and either reviewed --generator-egress-pins (for private hosts) "
                    "or --confirm-remote-generator (for remote hosts). See docs/MODEL_CONFIGURATION.md."
                )
            add("external-generator", external_ok, external_observed,
                "Connect answer generation to an operator-managed HTTPS API server", external_remedy)
        if (needs_model_staging and options.non_interactive
                and models in {"transcription", "all"}
                and not (options.enable_diarization and options.diarization_backend == "community-1")):
            add("resource-terms", bool(options.accept_model_terms),
                "Model/resource terms acknowledged" if options.accept_model_terms else "Model/resource terms acknowledgement missing",
                "Acquire the selected transcription models and tokenizer data",
                "Review config/models.json and docs/MODEL_ACQUISITION.md, then pass --accept-model-terms. Nemotron needs no hub account or token.")
        if (needs_model_staging and options.non_interactive
                and options.enable_diarization and options.diarization_backend == "community-1"
                and models in {"transcription", "all"}):
            add("model-terms", bool(options.accept_model_terms),
                "Diarization terms acknowledged" if options.accept_model_terms else "Diarization terms acknowledgement missing",
                "Stage the selected gated speaker module",
                "Accept the selected model's terms, then pass --accept-model-terms.")
            add("model-token-input", bool(options.hf_token_stdin),
                "Token input selected; no token read" if options.hf_token_stdin else "One-time token input not selected",
                "Authorize one-time gated model staging without retaining credentials",
                "Pass --hf-token-stdin and supply a read-only token through controlled standard input when staging runs.")
    if args is not None:
        existing_resume = False
        if args.resume:
            try:
                node_paths._installed_release(args.root)
                existing_resume = True
            except RuntimeError:
                pass
        account_directory = (getattr(args, "account_root", args.root / "accounts")
                             if args.enable_account_management else args.root / "secrets")
        account_status = "missing"
        if existing_resume and args.auth in {None, "local"}:
            account_status = private_files._saved_account_status(account_directory / "local-accounts.json",
                                                   managed=args.enable_account_management)
            if account_status == "missing":
                try:
                    bootstrap._assert_unfinished_account_bootstrap(args.root)
                except RuntimeError:
                    account_status = "recovery-required"
            if account_status != "missing":
                valid = account_status == "valid"
                add("saved-node", valid,
                    "Saved local account store is valid" if valid else "Saved local account store is unsafe or invalid",
                    "Resume using the existing attributed account store",
                    "Restore the saved canonical account file with owner-only mode 0600, safe ownership and ancestry, and valid account JSON. Browser management requires a dedicated mode-0700 account directory and version 2; migrate version 1 explicitly with a backup before enabling it.")
        needs_local_account = args.auth in {None, "local"} and (
            not existing_resume or account_status == "missing")
        if needs_local_account:
            # Share account-admin's NFC and Unicode control policy; names are
            # reported only as valid/invalid, with no runtime dependency.
            login = (args.admin_username if args.admin_username is not None else
                     "" if existing_resume else name_value("administrator", node_paths._active_names(args.names))).strip().casefold()
            display = (args.admin_display_name if args.admin_display_name is not None else
                       "" if existing_resume else (f"{LEGACY_PRODUCT} Administrator" if args.names == f"{LEGACY_STEM}" else "Exculpata Administrator")).strip()
            try:
                private_files._account_format()["normalized_account"](login, display)
                identity_ok = True
            except RuntimeError:
                identity_ok = False
            add("admin-identity", identity_ok,
                "Initial administrator identity is valid" if identity_ok else "Initial administrator identity is invalid",
                "Create the initial local administrator account",
                "Choose --admin-username with 3-128 letters, numbers, dots, dashes, underscores or @, starting with a letter or number. Choose a nonempty --admin-display-name of at most 160 NFC-normalized characters without Unicode control or formatting characters.")
        if args.non_interactive and not args.dry_run and needs_local_account:
            add("admin-password-input", bool(args.password_stdin),
                "Password input selected; no password read" if args.password_stdin else "Initial administrator password input not selected",
                "Create the initial local administrator account",
                "Pass --password-stdin and supply the initial administrator password through controlled standard input when installation runs.")
        if existing_resume and args.auth in {"oidc", "kerberos"}:
            valid = choices._saved_provider_options_valid(args)
            add("saved-provider-options", valid,
                "Saved provider settings are valid" if valid else "Saved provider settings are invalid or disagree with canonical credentials",
                "Resume with the retained identity provider boundary",
                "Repair the retained provider settings in the installed application environment file and matching Compose identity. Keep canonical secret-file references, a readable valid CA certificate in the secrets mount when configured, valid provider options and the configured external origin; replacement command-line values do not change saved settings.")
            if args.auth == "oidc":
                valid = private_files._oidc_secret_source_valid(args.root / "secrets/oidc-client-secret", private=True)
                add("oidc-secret-input", valid,
                    "Saved OIDC secret is valid; contents not reported" if valid else "Saved OIDC secret is missing, unsafe or invalid",
                    "Start the configured OIDC provider",
                    "Restore secrets/oidc-client-secret as an owned mode-0600 regular file. UTF-8 content must contain 16–4096 characters after trailing CR/LF removal, without embedded CR/LF or NUL.")
            else:
                valid = private_files._credential_source_available(args.root / f"secrets/{LEGACY_STEM}.keytab", private=True)
                add("kerberos-keytab-input", valid,
                    "Saved keytab metadata is valid" if valid else "Saved keytab is missing or unsafe",
                    "Start the configured Kerberos gateway",
                    f"Restore secrets/{LEGACY_STEM}.keytab as a nonempty owned mode-0600 regular file of at most 1 MiB. The proxy still validates its HTTP service principal at startup.")
                valid = private_files._kerberos_proxy_source_valid(args.root / "secrets/kerberos-proxy-secret")
                add("kerberos-proxy-secret", valid,
                    "Saved proxy secret is valid; contents not reported" if valid else "Saved proxy secret is missing, unsafe or invalid",
                    "Preserve the gateway's trusted-proxy identity boundary",
                    "Restore secrets/kerberos-proxy-secret as an owned mode-0600 regular file containing 32–256 ASCII letters, digits, underscores or dashes, with optional trailing CR/LF.")
        if not existing_resume:
            if args.auth in {"oidc", "kerberos"}:
                valid = choices._identity_options_valid(args)
                add("identity-options", valid,
                    "Identity provider settings are valid" if valid else "Identity provider settings are invalid",
                    "Configure an identity provider accepted by the runtime",
                    "Use an HTTPS issuer and non-loopback server name for OIDC, a nonempty client ID of at most 512 characters, and group names of at most 256 characters. Supply reviewed issuer-bound --oidc-egress-pins JSON for private issuer addresses; unsafe addresses remain denied. Kerberos requires a dotted realm and at least one valid admission group. Limit allowed/admin groups to 100/50; omit control characters. See docs/INSTALL.md.")
            for auth, source, name, option in (
                ("oidc", args.oidc_client_secret_file, "oidc-secret-input", "--oidc-client-secret-file"),
                ("kerberos", args.kerberos_keytab, "kerberos-keytab-input", "--kerberos-keytab"),
            ):
                if args.auth == auth and (source is not None or (args.non_interactive and not args.dry_run)):
                    available = (private_files._oidc_secret_source_valid(source) if auth == "oidc"
                                 else private_files._credential_source_available(source))
                    observation = ("OIDC secret source is valid; contents not reported" if auth == "oidc"
                                   else "Credential source metadata is available; contents not read")
                    requirement = ("UTF-8 with 16–4096 characters after stripping trailing CR/LF, without embedded CR/LF or NUL"
                                   if auth == "oidc" else "nonempty")
                    add(name, available,
                        observation if available else "Required credential source is missing, unsafe or invalid",
                        "Configure the selected identity provider",
                        f"Supply {option} as a readable regular file of at most 1 MiB without a symbolic link. It must be {requirement}.")
        if args.auth == "kerberos" and (existing_resume or not args.dry_run):
            host_join = Path("/var/lib/sss/pipes").is_dir() and Path("/etc/krb5.conf").is_file()
            add("kerberos-host", host_join,
                "Host SSSD and Kerberos configuration paths are present" if host_join else "Host SSSD or Kerberos configuration is missing",
                "Connect the Kerberos gateway to the host identity service",
                "Complete the host SSSD/NSS join and Kerberos configuration before installation. Presence checks do not prove a working identity exchange.")
        storage_root = args.storage_root or args.root / "matter-storage"
        compatible = node_paths._storage_roots_compatible(args.root, storage_root)
        add("storage-separation", compatible,
            "Managed storage is separate from node control paths" if compatible else "Managed storage overlaps node control paths or uses an invalid path",
            "Keep source storage separate from installation configuration",
            "Use the default matter-storage directory, a separate dedicated directory, or a custom child outside config, secrets, runtime, transcription, state, models, tls, accounts, releases, compose.env and installation.json. Matter storage cannot equal or contain the node root.")
        if storage_plan.refusal or storage_plan.profile == "evaluation":
            evaluation_selected = storage_plan.profile == "evaluation" and not storage_plan.refusal
            add("storage-profile", evaluation_selected,
                "Evaluation node, not for real case data" if evaluation_selected else "Production storage profile remains in effect",
                "Try the product with synthetic or sample data only" if evaluation_selected else "Keep the 100 GiB production reserve",
                storage_plan.refusal or "Use synthetic or sample data only. This evaluation node is not for real case data.")
        for name, path in (("node-storage", args.root), ("matter-storage", storage_root)):
            try:
                path, ancestor, safe = node_paths._storage_path_status(path)
                writable = safe and os.access(ancestor, os.W_OK | os.X_OK)
                if name == "node-storage" and safe and path.is_dir():
                    empty_or_resume = existing_resume or not any(path.iterdir())
                    add("node-empty", empty_or_resume,
                        "Existing root can be prepared" if empty_or_resume else "Installation root already contains files",
                        "Prepare a dedicated installation root",
                        f"Choose a new empty node directory. Use --resume only when this directory belongs to the {LEGACY_PRODUCT} node being resumed.")
                add(name, writable, "Directory access checks pass (no write attempted)" if writable else "Unsafe path, ownership, or directory access",
                    "Create private application state" if name == "node-storage" else "Store and process admitted sources",
                    "Choose a dedicated absolute directory without symlinks or control characters, owned by the service account. Use an existing service-owned creation directory without group or other write access, beneath root-owned or service-owned protected parents. The service account needs read and search access to every ancestor; do not use a home directory or shared export root.")
                if name == "matter-storage" and writable:
                    layout_ok = node_paths._matter_storage_layout_valid(path)
                    add("matter-storage-layout", layout_ok,
                        "Managed storage initialization metadata is compatible" if layout_ok else "Managed storage initialization names conflict or existing metadata is invalid",
                        "Initialize or reopen the managed source boundary",
                        f"Choose an empty dedicated matter storage root, or an intact initialized {LEGACY_PRODUCT} storage root. Without a valid marker, matters, .matter-purging and ingestion-staging must not exist; do not delete existing data to bypass this check.")
                free = shutil.disk_usage(ancestor).free / (1024 ** 3) if safe else None
                reserve_capability, reserve_remedy = capacity._reserve_messages(storage_plan)
                add(name + "-reserve", free is not None and free > storage_plan.reserve_gib,
                    f"{free:.1f} GiB free" if free is not None else "Capacity could not be checked safely",
                    reserve_capability,
                    reserve_remedy)
                if name == "node-storage":
                    capacity_observed, capacity_capability, capacity_remedy = capacity._capacity_messages(storage_plan)
                    add("capacity-target", free is not None and free >= storage_plan.capacity_target_gib,
                        capacity_observed,
                        capacity_capability,
                        capacity_remedy, blocking=False)
            except (OSError, RuntimeError, KeyError, ValueError):
                add(name, False, "Directory metadata unavailable", "Inspect storage before installation",
                    "Ask the storage administrator to restore directory access, then rerun preflight.")
        try:
            private_files._valid_host(args.server_name or node_paths._default_server_name(args.names))
            server_name_ok = True
        except RuntimeError:
            server_name_ok = False
        add("server-name", server_name_ok,
            "Server name is valid" if server_name_ok else "Server name is invalid",
            "Configure the HTTPS gateway identity",
            "Choose --server-name using letters, digits, dots and hyphens, starting and ending with a letter or digit.")
        bind = args.bind_address if args.bind_address is not None else "127.0.0.1"
        try:
            ipaddress.ip_address(bind)
            bind_ok = "%" not in bind and not any(ord(character) < 32 for character in bind)
        except ValueError:
            bind_ok = False
        add("bind-address", bind_ok,
            "Bind address is an IP literal" if bind_ok else "Bind address is invalid",
            "Bind the private HTTPS gateway",
            "Use --bind-address with an IPv4 or unbracketed, unscoped IPv6 literal, without a hostname, port or control characters. Set the port separately with --https-port.")
        args.tls_cert = node_paths._absolute_tls_path(args.tls_cert)
        args.tls_key = node_paths._absolute_tls_path(args.tls_key)
        pair = bool(args.tls_cert) == bool(args.tls_key)
        supplied = bool(args.tls_cert and args.tls_key)
        readable = supplied and all(node_paths._storage_path_text_valid(path) and path.is_file()
                                    and not path.is_symlink() and os.access(path, os.R_OK)
                                    for path in (args.tls_cert, args.tls_key))
        tls_ok = pair and (readable if supplied else bind in {"127.0.0.1", "::1"})
        add("tls", tls_ok, "Readable supplied TLS pair; trust must be verified" if readable else
            "Loopback smoke certificate will be generated during installation" if tls_ok else "TLS choice incomplete or files unavailable",
            "Reach the private HTTPS gateway with secure sessions",
            "Supply both --tls-cert and --tls-key as readable regular files with no control characters in their paths. LAN binding requires an organization-trusted pair; use the default loopback bind for local evaluation.")
        add("https-port", 1 <= args.https_port <= 65535, "Valid port" if 1 <= args.https_port <= 65535 else "Invalid port",
            "Bind the HTTPS gateway", "Choose --https-port between 1 and 65535.")

    if not hardware._required_gpu_count(models):
        try:
            hardware._resolve_gpu_plans(options or choices._parser().parse_args(["--models", models]), models, ())
            gpu_options_ok = True
        except RuntimeError:
            gpu_options_ok = False
        add("gpu-options", gpu_options_ok,
            "GPU option syntax is valid for CPU evaluation" if gpu_options_ok else "GPU option values or selections conflict",
            "Configure the selected CPU evaluation profile",
            "Remove GPU overrides when using --models none, or choose values accepted by the GPU/model options. CPU evaluation does not require a GPU.")
        checks.append(PreflightCheck("gpu", "pass", "GPU optional for CPU evaluation",
            "Intake, extraction, OCR, word search, source review and exports; no generated answers or transcription",
            False, ""))
    else:
        try:
            if shutil.which("nvidia-smi") is None:
                raise RuntimeError("NVIDIA driver diagnostic unavailable")
            inventory = host_probes._probe(["nvidia-smi", "--query-gpu=index,name,memory.total,memory.free,compute_cap", "--format=csv,noheader,nounits"])
            if inventory.returncode:
                raise RuntimeError("NVIDIA driver diagnostic failed")
            devices = hardware._parse_gpu_inventory(inventory.stdout)
            if not devices or any(device.compute_capability is None for device in devices):
                raise RuntimeError("GPU inventory or compute capability unavailable")
            plan_args = options or choices._parser().parse_args(["--models", models])
            # An update has not stopped its current models yet. Check physical
            # compatibility here, retaining the real inventory in the result.
            # Actual free-memory admission remains mandatory after its own
            # runtime stops; this internal option is never a CLI bypass.
            planning_devices = (tuple(replace(device, free_mib=device.total_mib) for device in devices)
                                if defer_gpu_free_check else devices)
            hardware._resolve_gpu_plans(plan_args, models, planning_devices)
            add("gpu", True,
                "Saved GPU plan fits physical capacity; actual free-memory admission is deferred until this node stops"
                if defer_gpu_free_check else "Selected GPU and model plan fits current reported hardware",
                "Run the selected local AI tasks", "")
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            add("gpu", False, str(error) if isinstance(error, GpuInventoryError) else
                "Selected GPU/model plan unavailable, incompatible, or short of free memory",
                "Generate cited answers" if models == "review" else "Transcribe recordings" if models == "transcription" else "Generate cited answers and transcribe recordings",
                "Install the NVIDIA driver and Container Toolkit; provide compute capability 7.5 or newer and sufficient free VRAM for the selected model/GPU options. Saved bfloat16 precision requires 8.0 or newer on every generator GPU. Stop competing GPU work or choose a smaller model. Use --models none for CPU evaluation.")
        # Check the engine configuration without pulling an image or launching a
        # container. Actual offline model/container readiness is a later gate.
        try:
            runtime_probe = host_probes._probe(["docker", "info", "--format", "{{json .Runtimes}}"] ) if docker else None
            runtimes = json.loads(runtime_probe.stdout) if runtime_probe and runtime_probe.returncode == 0 else None
            registered = isinstance(runtimes, dict) and "nvidia" in runtimes
        except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
            registered = False
        add("gpu-runtime", bool(registered), "NVIDIA runtime registered" if registered else "NVIDIA runtime registration not confirmed",
            "Make NVIDIA devices available to model containers",
            "Install and configure NVIDIA Container Toolkit for Docker using docs/INSTALL.md, then restart Docker through the approved operator procedure.")
    return PreflightResult(tuple(checks), devices)


def _render_preflight(console: Console, result: PreflightResult) -> None:
    console.phase(1, "HOST HANDSHAKE", "Read-only prerequisites; no state created or services started")
    for check in result.checks:
        marker = "OK" if check.state == "pass" else "BLOCK" if check.blocking else "NOTE"
        console.status(marker, f"{check.name}: {check.observed}")
        console.line(f"          Enables: {check.required_capability}")
        if check.remedy:
            console.line(f"          Next: {check.remedy}")
    console.line("  Prerequisites pass; installation and acceptance are still required." if result.ready else
                 "  Resolve blocking items and rerun ./install preflight with the same options.")


def _preflight(console: Console, *, models: str, dry_run: bool,
               args: argparse.Namespace | None = None,
               model_args: argparse.Namespace | None = None,
               needs_model_staging: bool = True,
               defer_gpu_free_check: bool = False) -> tuple[GpuDevice, ...]:
    result = _collect_preflight(models, args, model_args=model_args,
                                needs_model_staging=needs_model_staging,
                                defer_gpu_free_check=defer_gpu_free_check)
    _render_preflight(console, result)
    if not result.ready:
        raise RuntimeError("installation prerequisites are incomplete; see the checklist above")
    return result.devices
