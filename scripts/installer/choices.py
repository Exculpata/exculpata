"""Shared command-line options, identity choices and generator consent."""
from __future__ import annotations

import argparse
import ipaddress
import re
import ssl
import sys
import urllib.parse
from pathlib import Path
from typing import Mapping, Sequence
from installer_terminal import Console
from case_intelligence.oidc_network_policy import (
    issuer_pins as _oidc_issuer_pins, public_ip as _public_oidc_ip, validated_https_url,
)
from case_intelligence.compat_env import env as _env
from case_intelligence.legacy_names import (
    CURRENT_PRODUCT, CURRENT_STEM, LEGACY_ENV_PREFIX, LEGACY_PRODUCT, LEGACY_STEM, name_value,
)
from case_intelligence.external_generator import (
    REMOTE_CONFIRMATION, SERVERS as EXTERNAL_GENERATOR_SERVERS, EndpointRejected, GeneratorEndpoint,
    environment_values as _external_environment_values, parse_generator_endpoint, require_local_or_confirmed,
)
from case_intelligence.generator_config import generator_pins
from case_intelligence.hardware_profile import load_profiles
from case_intelligence.legacy_names import LEGACY_CONTAINER_SECRETS as CONTAINER_SECRETS
from installer import node_paths, private_files


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="./install",
        description="Provision or inspect a private Exculpata node.",
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=("install", "preflight", "doctor", "update", "backup", "restore", "uninstall"),
        default="install",
    )
    parser.add_argument("--names", choices=(LEGACY_STEM, CURRENT_STEM), help="naming generation for a fresh node; existing nodes cannot be renamed")
    parser.add_argument("--root", type=Path, help="exact installation state directory")
    parser.add_argument("--storage-root", type=Path, help="dedicated local or mounted-NAS matter storage directory")
    parser.add_argument(
        "--storage-profile",
        choices=("production", "evaluation"),
        default=None,
        help="production keeps the 100 GiB reserve; evaluation is a smaller reserve for synthetic data only",
    )
    parser.add_argument(
        "--evaluation-reserve-gib",
        type=int,
        default=None,
        help="whole GiB evaluation reserve from 1 through 100 (default 10, or EXCULPATA_EVALUATION_RESERVE_GIB)",
    )
    parser.add_argument(
        "--allow-evaluation-downgrade",
        action="store_true",
        help="required to switch an existing production node to the evaluation storage profile",
    )
    parser.add_argument("--auth", choices=("local", "oidc", "kerberos"), default=None)
    parser.add_argument("--enable-account-management", action="store_true", help="enable browser account changes for an explicit --auth local installation")
    parser.add_argument(
        "--models", choices=("none", "review", "transcription", "all"), default=None, metavar="none",
        help="new nodes use none; resume and update retain the installed model profile",
    )
    parser.add_argument(
        "--external-generator",
        choices=EXTERNAL_GENERATOR_SERVERS,
        help="connect answer generation to an operator-managed API server",
    )
    parser.add_argument("--generator-egress-pins", default="", help="reviewed exact address pins as JSON with issuer (generator URL) and addresses")
    parser.add_argument("--external-generator-url", help="HTTPS origin of that server, without /v1 or /api/chat; host loopback is unreachable from the app")
    parser.add_argument("--external-generator-model", help="model name the server lists; nothing is downloaded")
    parser.add_argument("--external-generator-api-key-stdin", action="store_true",
                        help="read an optional API key from stdin; it is stored only in the node secrets directory")
    parser.add_argument("--confirm-remote-generator", action="store_true",
                        help="allow an answer server outside the local network to receive matter text")
    parser.add_argument(
        "--gpu-layout",
        choices=("auto", "shared", "split"),
        default="auto",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--generator-gpus",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--transcription-gpu", help=argparse.SUPPRESS)
    parser.add_argument("--retrieval-gpu", help=argparse.SUPPRESS)
    parser.add_argument(
        "--retrieval-device",
        choices=("auto", "cpu", "cuda"),
        default="auto", help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--review-model-profile",
        choices=("auto", "portable", "quality"),
        default="auto",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--model-tier", type=lambda value: value.strip().casefold(), choices=tuple(p["id"] for p in load_profiles()["profiles"]),
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--generator-gpu-utilization", type=float, help=argparse.SUPPRESS)
    parser.add_argument("--transcription-min-free-vram-mib", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--server-name")
    parser.add_argument("--bind-address")
    parser.add_argument("--https-port", type=int, default=8443)
    parser.add_argument("--tls-cert", type=Path)
    parser.add_argument("--tls-key", type=Path)
    parser.add_argument("--admin-username")
    parser.add_argument("--admin-display-name")
    parser.add_argument("--oidc-issuer")
    parser.add_argument("--oidc-egress-pins", default="",
                        help="reviewed issuer-bound JSON pins for a fresh OIDC installation; private issuers require explicit exact IPs")
    parser.add_argument("--oidc-client-id")
    parser.add_argument("--oidc-client-secret-file", type=Path)
    parser.add_argument("--oidc-allowed-groups")
    parser.add_argument("--oidc-admin-groups")
    parser.add_argument("--kerberos-realm")
    parser.add_argument("--kerberos-allowed-groups")
    parser.add_argument("--kerberos-admin-groups")
    parser.add_argument("--kerberos-keytab", type=Path)
    parser.add_argument("--non-interactive", action="store_true")
    parser.add_argument("--password-stdin", action="store_true")
    parser.add_argument("--hf-token-stdin", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--accept-model-terms", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--transcription-languages",
        default="en",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--enable-diarization",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--diarization-backend", choices=("nemotron", "community-1"), default="nemotron", help=argparse.SUPPRESS)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true", help="emit a structured preflight result (preflight command only)")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--retire-bundled-models", action="store_true",
                        help="update this saved node to operator-managed model APIs")
    parser.add_argument("--no-backup", action="store_true", help="allow an update without a configured recovery snapshot")
    parser.add_argument("--repository", type=Path, help="encrypted restic repository for backup initialization")
    parser.add_argument("--recovery-key-output", type=Path, help="separate owner-only recovery credential path")
    parser.add_argument("--retention", default="14d")
    parser.add_argument("--allow-local-backup", action="store_true")
    parser.add_argument("--restore-target", type=Path)
    parser.add_argument("--snapshot", default="latest")
    parser.add_argument("--schedule-backups", action="store_true")
    parser.add_argument("--no-color", action="store_true", help="plain output without color or animation")
    parser.add_argument("--plain", action="store_true", help="plain, screen-reader-friendly output without color or animation")
    parser.add_argument("--no-animation", action="store_true", help="keep color but disable typing and progress redraws")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--yes", action="store_true",
                        help="confirm uninstall without a prompt; other commands ignore it")
    parser.add_argument("--delete-data", action="store_true",
                        help="uninstall also removes this node's volumes, namespace images, and node data")
    return _add_solo_arguments(parser)


def _external_from_args(args: argparse.Namespace) -> GeneratorEndpoint | None:
    server = getattr(args, "external_generator", None)
    url = getattr(args, "external_generator_url", None)
    model = getattr(args, "external_generator_model", None)
    if not any((server, url, model)):
        return None
    if not server or not url or not model:
        raise RuntimeError(
            "An external answer server needs --external-generator, --external-generator-url, "
            "and --external-generator-model together. Enter the server origin and the model "
            "name it lists. Nothing is downloaded."
        )
    if args.models in {"review", "all"}:
        raise RuntimeError(
            "The review and all profiles start the bundled generator. "
            "Use --models none or --models transcription with your own answer server."
        )
    try:
        endpoint = require_local_or_confirmed(parse_generator_endpoint(
            server, url, model, remote_confirmed=bool(args.confirm_remote_generator),
        ))
        pins = generator_pins(getattr(args, "generator_egress_pins", ""), endpoint.url)
        if endpoint.local_network and not pins:
            raise ValueError("Private answer servers require explicit reviewed --generator-egress-pins.")
        return endpoint
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc


def _collect_external_generator(console: Console, args: argparse.Namespace) -> GeneratorEndpoint | None:
    """Ask for a local answer server. Invalid answers are asked again."""

    if args.models in {"review", "all"}:
        if args.external_generator:
            raise RuntimeError(
                "The review and all profiles start the bundled generator. "
                "Use --models none or --models transcription with your own answer server."
            )
        return None
    if args.non_interactive or args.external_generator or args.external_generator_url or args.external_generator_model:
        return _external_from_args(args)
    print("Answer generation can use your Ollama, llama.cpp, LM Studio, vLLM, or OpenAI-compatible API.")
    print("The server supplies the model.")
    choice = _choose(
        "Connect an answer server",
        ("no", "yes"),
        "no",
        non_interactive=False,
    )
    if choice != "yes":
        return None
    while True:
        server = _choose("Answer server", EXTERNAL_GENERATOR_SERVERS, "ollama", non_interactive=False)
        url = input("Server HTTPS URL (origin only; host loopback is unreachable from the app): ").strip()
        model = input("Model name the server lists: ").strip()
        try:
            endpoint = parse_generator_endpoint(server, url, model, remote_confirmed=False)
        except EndpointRejected as exc:
            print(str(exc))
            continue
        if not endpoint.local_network:
            try:
                require_local_or_confirmed(parse_generator_endpoint(
                    server, endpoint.url, model, remote_confirmed=True,
                ))
            except EndpointRejected as exc:
                print(str(exc))
                continue
            print(REMOTE_CONFIRMATION)
            if input("Type yes to send matter text to this host: ").strip() != "yes":
                print("That host was not confirmed. Enter a different URL.")
                continue
            endpoint = require_local_or_confirmed(parse_generator_endpoint(
                server, endpoint.url, model, remote_confirmed=True,
            ))
        if endpoint.local_network and not getattr(args, "generator_egress_pins", ""):
            args.generator_egress_pins = input("Reviewed private address pins (JSON with issuer URL and addresses): ").strip()
        try:
            pins = generator_pins(args.generator_egress_pins, endpoint.url)
            if endpoint.local_network and not pins:
                raise ValueError("Private answer servers require explicit reviewed generator egress pins.")
        except ValueError as exc:
            print(str(exc))
            args.generator_egress_pins = ""
            continue
        args.external_generator = endpoint.server
        args.external_generator_url = endpoint.url
        args.external_generator_model = endpoint.model
        args.confirm_remote_generator = endpoint.remote_confirmed
        console.note(
            f"external generator :: {endpoint.server} {endpoint.model} at {endpoint.url}"
        )
        return endpoint


def _apply_external_generator(
    args: argparse.Namespace,
    app_values: dict[str, object],
    compose_values: dict[str, object],
    paths: Mapping[str, Path],
) -> GeneratorEndpoint | None:
    endpoint = _external_from_args(args)
    if endpoint is None:
        return None
    api_key_file = ""
    secret_path = paths["secrets"] / "generator-api-key"
    if args.external_generator_api_key_stdin and not args.dry_run:
        secret = sys.stdin.readline(4097)
        if not secret.strip() or len(secret) > 4096:
            raise RuntimeError("The generator API key is missing or too long. Enter it on one line.")
        private_files._private_write(secret_path, secret if secret.endswith("\n") else secret + "\n")
        api_key_file = f"{CONTAINER_SECRETS}/generator-api-key"
    elif secret_path.is_file():
        api_key_file = f"{CONTAINER_SECRETS}/generator-api-key"
    values = _external_environment_values(endpoint, api_key_file=api_key_file)
    app_values.update(values)
    compose_values["EXCULPATA_GENERATOR_ALLOWED_HOSTS"] = endpoint.allowed_host
    app_values["CASE_INTELLIGENCE_GENERATOR_EGRESS_PINS"] = getattr(args, "generator_egress_pins", "")
    app_values["CASE_INTELLIGENCE_GENERATOR_REMOTE_CONFIRMED"] = "1" if endpoint.remote_confirmed else "0"
    return endpoint


def _ask(prompt: str, default: str, *, non_interactive: bool) -> str:
    if non_interactive:
        return default
    value = input(f"{prompt} [{default}]: ").strip()
    return value or default


def _choose(prompt: str, choices: Sequence[str], default: str, *, non_interactive: bool) -> str:
    if non_interactive:
        return default
    rendered = "/".join(f"[{value}]" if value == default else value for value in choices)
    while True:
        value = input(f"{prompt} ({rendered}): ").strip().casefold() or default
        if value in choices:
            return value
        print(f"Choose one of: {', '.join(choices)}")


IDENTITY_FIELDS = {
    "local": (
        ("admin_username", "Initial administrator username", name_value("administrator")),
        ("admin_display_name", "Administrator display name", "Exculpata Administrator"),
    ),
    "oidc": (
        ("oidc_issuer", "OIDC issuer URL", "https://identity.example.test/realms/case-team"),
        ("oidc_client_id", "OIDC client ID", f"{LEGACY_STEM}"),
        ("oidc_allowed_groups", "OIDC allowed groups", f"{LEGACY_PRODUCT}_Users"),
        ("oidc_admin_groups", "OIDC administrator groups", f"{LEGACY_PRODUCT}_Administrators"),
    ),
    "kerberos": (
        ("kerberos_realm", "Kerberos realm", "EXAMPLE.TEST"),
        ("kerberos_allowed_groups", "Allowed Kerberos group", f"{LEGACY_STEM}_users@example.test"),
        ("kerberos_admin_groups", "Administrator Kerberos group", f"{LEGACY_STEM}_administrators@example.test"),
    ),
}
EXCULPATA_IDENTITY_FIELDS = {
    "oidc": (
        ("oidc_issuer", "OIDC issuer URL", "https://identity.example.test/realms/case-team"),
        ("oidc_client_id", "OIDC client ID", "exculpata"),
        ("oidc_allowed_groups", "OIDC allowed groups", f"{CURRENT_PRODUCT}_Users"),
        ("oidc_admin_groups", "OIDC administrator groups", f"{CURRENT_PRODUCT}_Administrators"),
    ),
    "kerberos": (
        ("kerberos_realm", "Kerberos realm", "EXAMPLE.TEST"),
        ("kerberos_allowed_groups", "Allowed Kerberos group", "exculpata_users@example.test"),
        ("kerberos_admin_groups", "Administrator Kerberos group", "exculpata_administrators@example.test"),
    ),
}


def _identity_fields(args: argparse.Namespace):
    if args.names != f"{LEGACY_STEM}" and args.auth in EXCULPATA_IDENTITY_FIELDS:
        return EXCULPATA_IDENTITY_FIELDS[args.auth]
    fields = IDENTITY_FIELDS[args.auth]
    if args.auth == "local" and args.names == f"{LEGACY_STEM}":
        return tuple([(name, prompt, f"{LEGACY_STEM}.admin" if name == "admin_username"
                      else f"{LEGACY_PRODUCT} Administrator") for name, prompt, _ in IDENTITY_FIELDS["local"]])
    return fields


def _collect_identity_choices(args: argparse.Namespace) -> None:
    """Collect non-secret choices once so preflight checks the actual installation."""
    if args.auth is None:
        args.auth = _choose("Identity mode", ("local", "oidc", "kerberos"), "local",
                            non_interactive=args.non_interactive)
    for name, prompt, default in _identity_fields(args):
        if getattr(args, name) is None:
            setattr(args, name, _ask(prompt, default, non_interactive=args.non_interactive))
    if args.auth == "local":
        args.admin_username = args.admin_username.strip().casefold()
        args.admin_display_name = args.admin_display_name.strip()
    if args.auth == "kerberos":
        args.kerberos_realm = args.kerberos_realm.upper()
        if args.kerberos_keytab is None and not args.non_interactive and not args.dry_run:
            keytab = _ask("Path to the exported HTTP service keytab", "", non_interactive=False).strip()
            if keytab:
                args.kerberos_keytab = Path(keytab)


def _identity_options_valid(args: argparse.Namespace) -> bool:
    """Mirror non-secret identity.py settings without importing runtime dependencies."""
    values = {name: getattr(args, name) if getattr(args, name) is not None else default
              for name, _prompt, default in IDENTITY_FIELDS[args.auth]}
    if any(any(character in value for character in ("\x00", "\r", "\n"))
           for value in values.values()):
        return False
    groups = []
    for suffix, limit in (("allowed_groups", 100), ("admin_groups", 50)):
        selected = {value.strip() for value in values[f"{args.auth}_{suffix}"].split(",") if value.strip()}
        if args.auth == "kerberos":
            selected = {value.casefold() for value in selected}
            valid = all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@\\ -]{0,254}", value) for value in selected)
        else:
            valid = all(len(value) <= 256 and not any(ord(character) < 32 for character in value)
                        for value in selected)
        if len(selected) > limit or not valid:
            return False
        groups.append(selected)
    if args.auth == "kerberos":
        realm = values["kerberos_realm"].strip().upper()
        principals = []
        for name, limit in (("kerberos_allowed_principals", 200), ("kerberos_admin_principals", 50)):
            selected = {value.strip().casefold() for value in getattr(args, name, "").split(",") if value.strip()}
            if len(selected) > limit:
                return False
            for principal in selected:
                if len(principal) > 255 or principal.count("@") != 1:
                    return False
                login, principal_realm = principal.rsplit("@", 1)
                if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", login) is None or principal_realm.upper() != realm:
                    return False
            principals.append(selected)
        return bool(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", realm)
                    and "." in realm and (any(groups) or any(principals)))
    # The reference Compose adapter accepts resolved issuer literals only.
    if "$" in values["oidc_issuer"]:
        return False
    client = values["oidc_client_id"].strip()
    if not client or len(client) > 512 or any(ord(character) < 32 for character in client):
        return False
    for value, origin_only in ((values["oidc_issuer"], False),
                               (f"https://{(args.server_name or node_paths._default_server_name(args.names)).strip().casefold()}:{args.https_port}", True)):
        try:
            validated_https_url(value, origin_only=origin_only)
        except ValueError:
            return False
    try:
        raw_pins = getattr(args, "oidc_egress_pins", "")
        if any(character in raw_pins for character in ("$", "\x00", "\r", "\n")):
            return False
        pins = _oidc_issuer_pins(raw_pins, values["oidc_issuer"])
        host = urllib.parse.urlsplit(values["oidc_issuer"].strip()).hostname
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None and address not in pins and (pins or not _public_oidc_ip(address)):
            return False
    except (TypeError, ValueError):
        return False
    return True


def _saved_oidc_ca_valid(root: Path, value: str) -> bool:
    if not value:
        return True
    path = Path(value)
    # The standard app graph mounts this canonical credential directory. Do not
    # mistake a host path or a traversal outside that mount for a runtime file.
    if (path.parent != Path(CONTAINER_SECRETS)
            or path.name in {'', '.', '..'} or '..' in path.parts):
        return False
    source = root / 'secrets' / path.name
    try:
        if source.lstat().st_mode & 0o022:
            return False
        content = private_files._credential_source_content(source)
        if not content:
            return False
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        try:
            context.load_verify_locations(cadata=content.decode('ascii'))
        except (UnicodeError, ssl.SSLError):
            context.load_verify_locations(cadata=content)
        return True
    except (OSError, ValueError, UnicodeError):
        return False


def _saved_provider_options_valid(args: argparse.Namespace) -> bool:
    """Validate retained provider choices, never substitute new CLI defaults."""
    try:
        environment = private_files._dotenv(node_paths._app_env(args.root), literal_keys={
            "CASE_INTELLIGENCE_AUTH_MODE", "CASE_INTELLIGENCE_OIDC_ISSUER",
            "CASE_INTELLIGENCE_OIDC_EGRESS_PINS",
        })
        compose = private_files._dotenv(args.root / "compose.env")
        options = argparse.Namespace(**vars(args))
        for name, _prompt, _default in IDENTITY_FIELDS[args.auth]:
            setattr(options, name, environment.get("CASE_INTELLIGENCE_" + name.upper(), ""))
        options.oidc_egress_pins = environment.get("CASE_INTELLIGENCE_OIDC_EGRESS_PINS", "")
        if args.auth == "kerberos":
            for name in ("kerberos_allowed_principals", "kerberos_admin_principals"):
                setattr(options, name, environment.get("CASE_INTELLIGENCE_" + name.upper(), ""))
        if not _identity_options_valid(options):
            return False
        if args.auth == "kerberos":
            return (environment.get("CASE_INTELLIGENCE_KERBEROS_PROXY_SECRET_FILE", "").strip() == f"{CONTAINER_SECRETS}/kerberos-proxy-secret"
                    and _env(f"{LEGACY_ENV_PREFIX}KERBEROS_PRINCIPAL", environ=compose) == f"HTTP/{args.server_name}@{options.kerberos_realm.strip().upper()}")
        _oidc_issuer_pins(environment.get("CASE_INTELLIGENCE_OIDC_EGRESS_PINS", ""), options.oidc_issuer)
        origin = environment.get("CASE_INTELLIGENCE_EXTERNAL_ORIGIN", "").strip().rstrip("/")
        origins = {f"https://{args.server_name}:{args.https_port}"}
        if args.https_port == 443:
            origins.add(f"https://{args.server_name}")
        if (origin not in origins or environment.get("CASE_INTELLIGENCE_OIDC_CLIENT_SECRET_FILE", "").strip()
                != f"{CONTAINER_SECRETS}/oidc-client-secret"):
            return False
        if not _saved_oidc_ca_valid(args.root, environment.get('CASE_INTELLIGENCE_OIDC_CA_FILE', '').strip()):
            return False
        scopes = set(environment.get("CASE_INTELLIGENCE_OIDC_SCOPES", "openid profile email").split())
        if ("openid" not in scopes or len(scopes) > 12
                or any(re.fullmatch(r"[A-Za-z0-9:._/-]{1,80}", value) is None for value in scopes)):
            return False
        for name, default in (("GROUPS", "groups"), ("DISPLAY_NAME", "name"), ("LOGIN_NAME", "preferred_username")):
            claim = environment.get(f"CASE_INTELLIGENCE_OIDC_{name}_CLAIM", default).strip()
            if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,79}", claim) is None:
                return False
        return environment.get("CASE_INTELLIGENCE_OIDC_TOKEN_AUTH_METHOD", "client_secret_post").strip() in {"client_secret_basic", "client_secret_post"}
    except (OSError, RuntimeError, ValueError):
        return False


def _endpoint_only_arguments(args: argparse.Namespace) -> None:
    args.models = "none"
    args.gpu_layout = args.retrieval_device = args.review_model_profile = "auto"
    args.model_tier = args.generator_gpus = args.transcription_gpu = args.retrieval_gpu = None
    args.generator_dtype = args.generator_gpu_utilization = args.transcription_min_free_vram_mib = None
    args.enable_diarization = False


def _add_solo_arguments(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser.add_argument("--solo", action="store_true", help="launch a native loopback-only SQLite workspace without Docker")
    parser.add_argument("--port", type=int, default=8786, help="loopback TCP port for --solo mode (default 8786)")
    parser.add_argument(
        "--local-llm",
        choices=("ollama", "llamacpp", "lmstudio"),
        default=None,
        help="connect native Solo directly to a loopback model server (ollama, llamacpp, lmstudio)",
    )
    parser.add_argument(
        "--local-llm-model",
        default=None,
        help="model identifier served by the local loopback LLM server",
    )
    parser.add_argument(
        "--local-llm-port",
        type=int,
        default=None,
        help="explicit loopback port for --local-llm (defaults: ollama 11434, llamacpp 8080, lmstudio 1234)",
    )
    parser.add_argument("--docker", action="store_true", help="use Docker Compose orchestration")
    parser.add_argument("--postgres", action="store_true", help="enable PostgreSQL/pgvector (requires Docker)")
    parser.add_argument("--clamav", action="store_true", help="enable ClamAV scanning (requires Docker)")
    parser.add_argument("--transcription", action="store_true", help="enable transcription service (requires Docker)")
    parser.add_argument("--multi-user", action="store_true", help="enable multi-user office stack (requires Docker)")
    return parser
