"""Native Python Solo local runtime: persistent, loopback-only, zero-Docker."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import importlib.util
import json
import mimetypes
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

from .external_generator import _destination_reason
from .generator_config import generator_literal, generator_pins, validate_generator_url
from .managed_storage import StoragePolicy

SOLO_SCHEMA_VERSION = "exculpata-solo-v1"
DEFAULT_SOLO_PORT = 8786
LOOPBACK_HOST = "127.0.0.1"
OPENAI_DEFAULT_URL = "https://api.openai.com"
SOLO_GENERATOR_SERVERS = ("openai", "ollama", "vllm", "llamacpp", "lmstudio")
SOLO_DEMO_CORPORA = {
    "meridian-ledger": (
        "Meridian Coastal Holdings",
        "Synthetic white-collar discovery walkthrough (ownership dilution, wire impeachment, Brady/Giglio)",
        "Meridian Ledger synthetic discovery",
    ),
    "harbor-street": (
        "Harbor Street",
        "Synthetic parcel-transfer discovery demo",
        "Harbor Street synthetic discovery",
    ),
}
_SOLO_PREVIEW_ACTOR_ID = "development-taylor-morgan"
_AMBIENT_POSTGRES_ENV_VARS = (
    "CASE_INTELLIGENCE_POSTGRES_DSN",
    "CASE_INTELLIGENCE_POSTGRES_DSN_FILE",
    "CASE_REVIEW_POSTGRES_DSN",
    "CASE_REVIEW_POSTGRES_DSN_FILE",
)


def default_solo_data_dir() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "share"
    return base / "exculpata" / "solo"


def verify_native_solo_dependencies() -> None:
    """Fail closed before reporting readiness if native runtime packages are absent."""
    missing = [pkg for pkg in ("fastapi", "uvicorn") if importlib.util.find_spec(pkg) is None]
    if missing:
        names = ", ".join(missing)
        raise RuntimeError(
            f"Native solo mode requires installed Python packages ({names}). "
            "Run `make bootstrap` and invoke with `.venv/bin/python` (or `exculpata up`)."
        )


def verify_no_ambient_postgres() -> None:
    """Reject ambient PostgreSQL DSN configuration in SQLite-only solo mode."""
    configured = [key for key in _AMBIENT_POSTGRES_ENV_VARS if os.environ.get(key, "").strip()]
    if configured:
        names = ", ".join(configured)
        raise ValueError(
            f"Ambient PostgreSQL environment variable(s) ({names}) are set; "
            "native solo mode is strictly SQLite-only. Unset them or deploy with `./install --docker --postgres`."
        )


@dataclass(frozen=True)
class SoloGeneratorConfig:
    """Validated operator configuration for an external HTTPS model API in solo mode."""

    server: str
    model: str
    url: str = ""
    api_key: str = ""
    api_key_file: str = ""
    egress_pins: str = ""
    confirm_remote: bool = False

    @property
    def normalized_server(self) -> str:
        return self.server.strip().casefold()

    @property
    def backend(self) -> str:
        return "ollama" if self.normalized_server == "ollama" else "openai"

    @property
    def resolved_url(self) -> str:
        raw = self.url.strip()
        if not raw and self.normalized_server == "openai":
            return OPENAI_DEFAULT_URL
        return raw.rstrip("/")

    @property
    def allowed_host(self) -> str:
        return (urlsplit(self.resolved_url).hostname or "").casefold()

    def validate(self) -> None:
        server = self.normalized_server
        if server not in SOLO_GENERATOR_SERVERS:
            supported = ", ".join(SOLO_GENERATOR_SERVERS)
            raise ValueError(f"Unsupported --external-generator '{self.server}'; choose one of: {supported}.")
        url = self.resolved_url
        if not url:
            raise ValueError("--external-generator-url is required for this model server.")
        validate_generator_url(url)
        model = self.model.strip()
        if not model or len(model) > 200:
            raise ValueError("--external-generator-model must be 1 to 200 characters.")
        generator_literal("CASE_INTELLIGENCE_GENERATOR_MODEL", model)
        generator_literal("CASE_INTELLIGENCE_GENERATOR_URL", url)
        generator_literal("CASE_INTELLIGENCE_GENERATOR_EGRESS_PINS", self.egress_pins)
        if self.api_key:
            generator_literal("CASE_INTELLIGENCE_GENERATOR_API_KEY", self.api_key)
        pins = generator_pins(self.egress_pins, url)
        if pins:
            reason = _destination_reason(pins, remote_confirmed=self.confirm_remote)
            if reason:
                raise ValueError(reason)
        elif not self.confirm_remote:
            raise ValueError(
                "Remote cloud model APIs require --confirm-remote-generator "
                "(or CASE_INTELLIGENCE_GENERATOR_REMOTE_CONFIRMED=1); "
                "private LAN servers require --generator-egress-pins."
            )
        if server == "openai" and self.allowed_host == "api.openai.com" and not (self.api_key or self.api_key_file):
            raise ValueError(
                "OpenAI API requires an API key via OPENAI_API_KEY, "
                "CASE_INTELLIGENCE_GENERATOR_API_KEY, or --external-generator-api-key-stdin."
            )

    def environment(self, proxy_url: str) -> dict[str, str]:
        self.validate()
        env = {
            "CASE_INTELLIGENCE_GENERATOR_BACKEND": self.backend,
            "CASE_INTELLIGENCE_GENERATOR_SERVER": self.normalized_server,
            "CASE_INTELLIGENCE_GENERATOR_URL": self.resolved_url,
            "CASE_INTELLIGENCE_GENERATOR_MODEL": self.model.strip(),
            "CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS": self.allowed_host,
            "CASE_INTELLIGENCE_GENERATOR_PROXY": proxy_url,
            "CASE_INTELLIGENCE_GENERATOR_EGRESS_PINS": self.egress_pins.strip(),
            "CASE_INTELLIGENCE_GENERATOR_REMOTE_CONFIRMED": "1" if self.confirm_remote else "0",
        }
        if self.api_key:
            env["CASE_INTELLIGENCE_GENERATOR_API_KEY"] = self.api_key
        if self.api_key_file:
            env["CASE_INTELLIGENCE_GENERATOR_API_KEY_FILE"] = self.api_key_file
        return env


def _read_api_key_from_stdin() -> str:
    value = sys.stdin.readline(4_097)
    if not value or len(value) > 4_096:
        raise ValueError("API key input from stdin is missing or too large.")
    return value.rstrip("\r\n")


def resolve_solo_generator_config(
    *,
    external_generator: str | None = None,
    external_generator_url: str | None = None,
    external_generator_model: str | None = None,
    generator_egress_pins: str | None = None,
    confirm_remote_generator: bool = False,
    external_generator_api_key_stdin: bool = False,
    environ: dict[str, str] | os._Environ[str] | None = None,
) -> SoloGeneratorConfig | None:
    """Resolve optional solo generator settings from CLI flags and explicit environment variables."""
    env = os.environ if environ is None else environ
    has_flag = any(
        (
            external_generator,
            external_generator_url,
            external_generator_model,
            generator_egress_pins,
            confirm_remote_generator,
            external_generator_api_key_stdin,
        )
    )
    if not has_flag:
        return None
    server = (external_generator or env.get("CASE_INTELLIGENCE_GENERATOR_SERVER", "")).strip()
    if not server:
        raise ValueError("Specify --external-generator (e.g. openai, ollama, vllm, llamacpp, lmstudio).")
    url = (external_generator_url or env.get("CASE_INTELLIGENCE_GENERATOR_URL", "")).strip()
    model = (external_generator_model or env.get("CASE_INTELLIGENCE_GENERATOR_MODEL", "")).strip()
    pins = (generator_egress_pins or env.get("CASE_INTELLIGENCE_GENERATOR_EGRESS_PINS", "")).strip()
    confirmed = bool(confirm_remote_generator or env.get("CASE_INTELLIGENCE_GENERATOR_REMOTE_CONFIRMED") == "1")
    api_key_file = env.get("CASE_INTELLIGENCE_GENERATOR_API_KEY_FILE", "").strip()
    if external_generator_api_key_stdin:
        api_key = _read_api_key_from_stdin()
    else:
        api_key = env.get("CASE_INTELLIGENCE_GENERATOR_API_KEY", "").strip()
        if not api_key and server.casefold() == "openai":
            api_key = env.get("OPENAI_API_KEY", "").strip()
    config = SoloGeneratorConfig(
        server=server,
        model=model,
        url=url,
        api_key=api_key,
        api_key_file=api_key_file,
        egress_pins=pins,
        confirm_remote=confirmed,
    )
    config.validate()
    return config


def _proxy_script_path() -> Path:
    path = Path(__file__).resolve().parents[2].joinpath("deploy", "egress-proxy", "proxy").with_suffix(".py")
    if not path.is_file():
        raise RuntimeError(
            f"Bounded CONNECT egress relay script not found at {path}. "
            "Run `exculpata up` from an editable source checkout (`make bootstrap`)."
        )
    return path


def _allocate_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((LOOPBACK_HOST, 0))
        return int(sock.getsockname()[1])


class SoloEgressRelay:
    """Managed loopback-only CONNECT egress relay subprocess (receives zero API secrets)."""

    def __init__(self, target_url: str, egress_pins: str = "", *, startup_timeout: float = 5.0) -> None:
        self.target_url = validate_generator_url(target_url)
        self.egress_pins = egress_pins.strip()
        self.startup_timeout = startup_timeout
        self.port: int | None = None
        self._process: subprocess.Popen[str] | None = None

    @property
    def proxy_url(self) -> str:
        if self.port is None:
            raise RuntimeError("Solo egress relay has not been started.")
        return f"http://{LOOPBACK_HOST}:{self.port}"

    def _relay_env(self, port: int) -> dict[str, str]:
        src_dir = str(Path(__file__).resolve().parents[1])
        return {
            "PYTHONPATH": src_dir,
            "GENERATOR_EGRESS_URL": self.target_url,
            "GENERATOR_EGRESS_PINS": self.egress_pins,
            "EGRESS_PROXY_BIND_HOST": LOOPBACK_HOST,
            "EGRESS_PROXY_BIND_PORT": str(port),
        }

    def __enter__(self) -> SoloEgressRelay:
        script = _proxy_script_path()
        port = _allocate_loopback_port()
        process = subprocess.Popen(
            [sys.executable, str(script)],
            env=self._relay_env(port),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        self._process = process
        self.port = port
        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            if process.poll() is not None:
                err = (process.stderr.read() if process.stderr else "").strip()
                self._stop()
                raise RuntimeError(f"Solo egress relay exited before ready: {err or process.returncode}")
            try:
                with socket.create_connection((LOOPBACK_HOST, port), timeout=0.2):
                    return self
            except OSError:
                time.sleep(0.05)
        self._stop()
        raise RuntimeError("Solo egress relay did not accept loopback connections before timeout.")

    def _stop(self) -> None:
        process = self._process
        self._process = None
        if process is None:
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3.0)
        if process.stderr is not None:
            process.stderr.close()

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        self._stop()


@contextmanager
def _applied_environment(overrides: dict[str, str]):
    previous = {key: os.environ.get(key) for key in overrides}
    os.environ.update(overrides)
    try:
        yield
    finally:
        for key, old in previous.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


@dataclass(frozen=True)
class SoloCapabilities:
    """Composable deployment capabilities for solo vs. hardened Docker profiles."""

    docker: bool = False
    postgres: bool = False
    clamav: bool = False
    transcription: bool = False
    multi_user: bool = False

    def validate(self) -> None:
        docker_only = [
            name
            for name, enabled in (
                ("--postgres", self.postgres),
                ("--clamav", self.clamav),
                ("--transcription", self.transcription),
                ("--multi-user", self.multi_user),
            )
            if enabled
        ]
        if docker_only and not self.docker:
            flags = ", ".join(docker_only)
            raise ValueError(
                f"{flags} require --docker (or the full Compose installer without --solo); "
                "native solo mode runs SQLite-only on 127.0.0.1."
            )


@dataclass(frozen=True)
class SoloConfig:
    """Validated configuration for a native local-first solo workspace."""

    data_dir: Path
    port: int = DEFAULT_SOLO_PORT
    auth_mode: str = "preview"
    host: str = LOOPBACK_HOST
    storage_reserve_bytes: int | None = None
    generator: SoloGeneratorConfig | None = None
    demo: str | None = None

    def validate(self) -> None:
        if self.host != LOOPBACK_HOST:
            raise ValueError("Solo mode binds strictly to 127.0.0.1 (loopback only).")
        if not (1 <= self.port <= 65535):
            raise ValueError("Port must be an integer between 1 and 65535.")
        if self.auth_mode != "preview":
            raise ValueError(
                "Native HTTP solo mode supports only --auth preview (authenticated local/OIDC/Kerberos "
                "modes require HTTPS and secure cookies via `./install --auth local`)."
            )
        if self.storage_reserve_bytes is not None and self.storage_reserve_bytes < 0:
            raise ValueError("Storage reserve must be non-negative.")
        if self.demo is not None and self.demo not in SOLO_DEMO_CORPORA:
            choices = ", ".join(SOLO_DEMO_CORPORA)
            raise ValueError(f"Unsupported --demo '{self.demo}'; choose one of: {choices}.")
        if self.generator is not None:
            self.generator.validate()


def _demo_corpus_dir(demo_name: str) -> Path:
    if demo_name not in SOLO_DEMO_CORPORA:
        raise ValueError(f"Unsupported demo corpus: {demo_name}")
    corpus = Path(__file__).resolve().parents[2] / "demo_data" / demo_name
    if not corpus.is_dir():
        raise RuntimeError(f"Synthetic demo corpus directory not found at {corpus}.")
    return corpus


def seed_solo_demo_matter(app, demo_name: str) -> tuple[str | None, int]:
    """Seed a checked-in synthetic demo matter once when the solo workspace has no matters."""
    bench = app.state.workbench
    if bench.workspace.list_matters(_SOLO_PREVIEW_ACTOR_ID):
        return None, 0
    corpus = _demo_corpus_dir(demo_name)
    paths = sorted(path for path in corpus.rglob("*") if path.is_file())
    if not paths or any(path.is_symlink() for path in paths):
        raise ValueError(f"Synthetic demo corpus '{demo_name}' must contain regular files.")
    name, descriptor, collection_name = SOLO_DEMO_CORPORA[demo_name]
    matter = bench.create_matter(name, descriptor, _SOLO_PREVIEW_ACTOR_ID)
    store = bench.source_store(matter)
    used = 0
    created: list[tuple[str, str]] = []
    for path in paths:
        rel_path = path.relative_to(corpus).as_posix()
        media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        with path.open("rb") as handle:
            document, used = store.store_stream(
                path.name,
                media_type,
                handle,
                request_used=used,
                retain_extraction_failure=True,
                defer_processing=False,
            )
        created.append((document.document_id, rel_path))
    if created:
        collection = bench.workspace.create_source_collection(
            matter.matter_id,
            collection_name,
            "upload",
            _SOLO_PREVIEW_ACTOR_ID,
        )
        bench.workspace.register_source_organizations(
            matter.matter_id,
            collection.collection_id,
            tuple(created),
            _SOLO_PREVIEW_ACTOR_ID,
        )
    return matter.slug, len(created)


def initialize_solo_workspace(config: SoloConfig) -> Path:
    """Create persistent owner-only solo data directory and content-free profile metadata."""
    config.validate()
    verify_no_ambient_postgres()
    root = config.data_dir.expanduser().resolve(strict=False)
    root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    profile_path = root.joinpath("solo-profile").with_suffix(".json")
    record = {
        "schema_version": SOLO_SCHEMA_VERSION,
        "mode": "solo-native",
        "sqlite_only": True,
        "loopback_only": True,
        "host": config.host,
        "port": config.port,
        "auth_mode": config.auth_mode,
        "demo": config.demo or "",
        "generator_configured": config.generator is not None,
        "generator_server": config.generator.normalized_server if config.generator is not None else "",
        "generator_model": config.generator.model.strip() if config.generator is not None else "",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    profile_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return profile_path


def build_solo_app(config: SoloConfig):
    """Construct the native SQLite-backed FastAPI workbench application."""
    config.validate()
    verify_no_ambient_postgres()
    verify_native_solo_dependencies()
    from .workbench import create_workbench_app

    policy = (
        StoragePolicy(reserve_bytes=config.storage_reserve_bytes)
        if config.storage_reserve_bytes is not None
        else StoragePolicy.from_environment()
    )
    return create_workbench_app(
        config.data_dir.expanduser().resolve(),
        auth_mode=config.auth_mode,
        secure_cookie=False,
        learned_retrieval=False,
        background_ingestion=True,
        ingestion_workers=1,
        answer_workers=1,
        storage_policy=policy,
        malware_scan_mode="disabled",
    )


def run_solo(
    config: SoloConfig,
    *,
    capabilities: SoloCapabilities | None = None,
    dry_run: bool = False,
) -> int:
    """Validate, initialize, and start the native solo loopback workspace."""
    if capabilities is not None:
        capabilities.validate()
    config.validate()
    verify_no_ambient_postgres()
    root = config.data_dir.expanduser().resolve(strict=False)
    url = f"http://{config.host}:{config.port}"
    if dry_run:
        gen_note = (
            f", generator={config.generator.normalized_server}:{config.generator.model.strip()}"
            f" ({config.generator.resolved_url})"
            if config.generator is not None
            else ""
        )
        demo_note = f", demo={config.demo}" if config.demo else ""
        print(f"Solo dry-run validated: {url} (data={root}, auth={config.auth_mode}, sqlite_only=true{demo_note}{gen_note})")
        return 0
    verify_native_solo_dependencies()
    with ExitStack() as stack:
        if config.generator is not None:
            relay = stack.enter_context(
                SoloEgressRelay(config.generator.resolved_url, config.generator.egress_pins)
            )
            stack.enter_context(_applied_environment(config.generator.environment(relay.proxy_url)))
        app = build_solo_app(config)
        initialize_solo_workspace(config)
        seeded_slug = None
        seeded_count = 0
        if config.demo:
            seeded_slug, seeded_count = seed_solo_demo_matter(app, config.demo)
        print(f"Exculpata Solo workspace ready at {url}")
        print(f"Data directory: {root} (SQLite-only, loopback-only, auth={config.auth_mode})")
        if seeded_slug:
            print(f"Seeded synthetic demo '{config.demo}' ({seeded_count} records) -> {url}/matters/{seeded_slug}/home")
        if config.generator is not None:
            print(
                f"External model API: {config.generator.normalized_server} "
                f"({config.generator.model.strip()} @ {config.generator.resolved_url}) "
                "via loopback CONNECT relay"
            )
            print("Approve the per-matter model grant in Matter Settings before asking the Case Assistant.")
        print("Upgrade to the hardened multi-user Docker stack anytime with: ./install --docker")
        import uvicorn

        uvicorn.run(
            app,
            host=config.host,
            port=config.port,
            access_log=False,
            proxy_headers=False,
        )
    return 0


def register_solo_up_parser(commands, handler) -> None:
    """Register the `up` subcommand without introducing legacy-prefix taint in admin_cli."""
    up = commands.add_parser("up", help="Start a native, loopback-only solo SQLite workspace without Docker")
    up.add_argument("--data-dir", type=Path, default=None, help="persistent solo data directory")
    up.add_argument("--port", type=int, default=DEFAULT_SOLO_PORT, help="loopback TCP port (default 8786)")
    up.add_argument("--auth", choices=("preview", "local"), default="preview", help="solo authentication mode")
    up.add_argument("--dry-run", action="store_true", help="validate solo options without starting the server")
    up.add_argument(
        "--demo",
        choices=tuple(SOLO_DEMO_CORPORA),
        default=None,
        help="seed a checked-in synthetic walkthrough matter (meridian-ledger or harbor-street) if workspace is empty",
    )
    up.add_argument(
        "--external-generator",
        choices=SOLO_GENERATOR_SERVERS,
        default=None,
        help="optional HTTPS model server dialect (openai, ollama, vllm, llamacpp, lmstudio)",
    )
    up.add_argument(
        "--external-generator-url",
        default=None,
        help="HTTPS origin of the model server (defaults to https://api.openai.com for --external-generator openai)",
    )
    up.add_argument(
        "--external-generator-model",
        default=None,
        help="model identifier served by the configured endpoint (e.g. gpt-4o)",
    )
    up.add_argument(
        "--generator-egress-pins",
        default=None,
        help="reviewed private IP pin JSON for LAN servers (issuer URL and reviewed IP addresses)",
    )
    up.add_argument(
        "--confirm-remote-generator",
        action="store_true",
        help="confirm sending approved matter excerpts to a remote cloud model API",
    )
    up.add_argument(
        "--external-generator-api-key-stdin",
        action="store_true",
        help="read the model server API key from stdin instead of OPENAI_API_KEY / environment",
    )
    up.add_argument("--docker", action="store_true", help="request Docker Compose deployment instead of native solo")
    up.add_argument("--postgres", action="store_true", help="enable PostgreSQL/pgvector (requires --docker)")
    up.add_argument("--clamav", action="store_true", help="enable ClamAV malware scanning (requires --docker)")
    up.add_argument("--transcription", action="store_true", help="enable transcription worker stack (requires --docker)")
    up.add_argument("--multi-user", action="store_true", help="enable hardened multi-user office mode (requires --docker)")
    up.set_defaults(handler=handler)
