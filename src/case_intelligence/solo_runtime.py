"""Native Python Solo local runtime: persistent, loopback-only, zero-Docker."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import importlib.metadata
import importlib.util
import json
import mimetypes
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import sysconfig
import time
from urllib.parse import urlsplit

from .external_generator import _destination_reason
from .generator_config import (
    SOLO_LOOPBACK_ENV,
    generator_literal,
    generator_pins,
    solo_loopback_generator,
    validate_generator_url,
)
from .local_tools import local_tool_capabilities
from .managed_storage import StoragePolicy

SOLO_SCHEMA_VERSION = "exculpata-solo-v1"
DEFAULT_SOLO_PORT = 8786
LOOPBACK_HOST = "127.0.0.1"
OPENAI_DEFAULT_URL = "https://api.openai.com"
ANTHROPIC_DEFAULT_URL = "https://api.anthropic.com"
GEMINI_DEFAULT_URL = "https://generativelanguage.googleapis.com"
SOLO_GENERATOR_SERVERS = ("openai", "anthropic", "gemini", "ollama", "vllm", "llamacpp", "lmstudio")
SOLO_LOCAL_LLM_DEFAULT_PORTS = {"ollama": 11434, "llamacpp": 8080, "lmstudio": 1234}
SOLO_LOCAL_LLM_SERVERS = ("ollama", "llamacpp", "lmstudio")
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
    """Validated operator configuration for an external HTTPS or local loopback model server in solo mode."""

    server: str
    model: str
    url: str = ""
    api_key: str = ""
    api_key_file: str = ""
    egress_pins: str = ""
    confirm_remote: bool = False
    local_loopback: bool = False

    @property
    def normalized_server(self) -> str:
        return self.server.strip().casefold()

    @property
    def backend(self) -> str:
        if self.normalized_server in {"ollama", "anthropic", "gemini"}:
            return self.normalized_server
        return "openai"

    @property
    def resolved_url(self) -> str:
        raw = self.url.strip()
        if not raw:
            if self.normalized_server == "openai":
                return OPENAI_DEFAULT_URL
            if self.normalized_server == "anthropic":
                return ANTHROPIC_DEFAULT_URL
            if self.normalized_server == "gemini":
                return GEMINI_DEFAULT_URL
        return raw.rstrip("/")

    @property
    def allowed_host(self) -> str:
        return (urlsplit(self.resolved_url).hostname or "").casefold()

    def validate(self) -> None:
        server = self.normalized_server
        model = self.model.strip()
        if self.local_loopback:
            if server not in SOLO_LOCAL_LLM_SERVERS:
                supported = ", ".join(SOLO_LOCAL_LLM_SERVERS)
                raise ValueError(f"Unsupported --local-llm '{self.server}'; choose one of: {supported}.")
            url = self.resolved_url
            if not solo_loopback_generator(url, {SOLO_LOOPBACK_ENV: "1"}):
                raise ValueError("Local loopback model server requires an explicit IPv4 loopback URL and port (1..65535).")
            if not model or len(model) > 200:
                raise ValueError("--local-llm-model must be 1 to 200 characters.")
            generator_literal("CASE_INTELLIGENCE_GENERATOR_MODEL", model)
            generator_literal("CASE_INTELLIGENCE_GENERATOR_URL", url)
            return
        if server not in SOLO_GENERATOR_SERVERS:
            supported = ", ".join(SOLO_GENERATOR_SERVERS)
            raise ValueError(f"Unsupported --external-generator '{self.server}'; choose one of: {supported}.")
        url = self.resolved_url
        if not url:
            raise ValueError("--external-generator-url is required for this model server.")
        validate_generator_url(url)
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
        if server == "anthropic" and self.allowed_host == "api.anthropic.com" and not (self.api_key or self.api_key_file):
            raise ValueError(
                "Anthropic API requires an API key via ANTHROPIC_API_KEY, "
                "CASE_INTELLIGENCE_GENERATOR_API_KEY, or --external-generator-api-key-stdin."
            )
        if server == "gemini" and self.allowed_host == "generativelanguage.googleapis.com" and not (self.api_key or self.api_key_file):
            raise ValueError(
                "Gemini API requires an API key via GEMINI_API_KEY, "
                "CASE_INTELLIGENCE_GENERATOR_API_KEY, or --external-generator-api-key-stdin."
            )

    def environment(self, proxy_url: str = "") -> dict[str, str]:
        self.validate()
        if self.local_loopback:
            return {
                SOLO_LOOPBACK_ENV: "1",
                "CASE_INTELLIGENCE_GENERATOR_BACKEND": self.backend,
                "CASE_INTELLIGENCE_GENERATOR_SERVER": self.normalized_server,
                "CASE_INTELLIGENCE_GENERATOR_URL": self.resolved_url,
                "CASE_INTELLIGENCE_GENERATOR_MODEL": self.model.strip(),
                "CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS": LOOPBACK_HOST,
            }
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
    local_llm: str | None = None,
    local_llm_model: str | None = None,
    local_llm_port: int | None = None,
    environ: dict[str, str] | os._Environ[str] | None = None,
) -> SoloGeneratorConfig | None:
    """Resolve optional solo generator settings from CLI flags and explicit environment variables."""
    env = os.environ if environ is None else environ
    has_external_flag = any(
        (
            external_generator,
            external_generator_url,
            external_generator_model,
            generator_egress_pins,
            confirm_remote_generator,
            external_generator_api_key_stdin,
        )
    )
    has_local_flag = any((local_llm, local_llm_model, local_llm_port is not None))
    if has_local_flag and has_external_flag:
        raise ValueError("Cannot combine --local-llm options with --external-generator options.")
    if has_local_flag:
        server = (local_llm or "").strip().casefold()
        if server not in SOLO_LOCAL_LLM_SERVERS:
            supported = ", ".join(SOLO_LOCAL_LLM_SERVERS)
            raise ValueError(f"Specify --local-llm from: {supported}.")
        port = SOLO_LOCAL_LLM_DEFAULT_PORTS[server] if local_llm_port is None else local_llm_port
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("--local-llm-port must be an integer between 1 and 65535.")
        model = (local_llm_model or env.get("CASE_INTELLIGENCE_GENERATOR_MODEL", "")).strip()
        if not model:
            raise ValueError("Specify --local-llm-model (e.g. an installed model tag from Ollama, llama.cpp, or LM Studio).")
        url = f"http://{LOOPBACK_HOST}:{port}"
        config = SoloGeneratorConfig(
            server=server,
            model=model,
            url=url,
            local_loopback=True,
        )
        config.validate()
        return config
    if not has_external_flag:
        return None
    server = (external_generator or env.get("CASE_INTELLIGENCE_GENERATOR_SERVER", "")).strip()
    if not server:
        raise ValueError("Specify --external-generator (e.g. openai, anthropic, gemini, ollama, vllm, llamacpp, lmstudio).")
    url = (external_generator_url or env.get("CASE_INTELLIGENCE_GENERATOR_URL", "")).strip()
    model = (external_generator_model or env.get("CASE_INTELLIGENCE_GENERATOR_MODEL", "")).strip()
    pins = (generator_egress_pins or env.get("CASE_INTELLIGENCE_GENERATOR_EGRESS_PINS", "")).strip()
    confirmed = bool(confirm_remote_generator or env.get("CASE_INTELLIGENCE_GENERATOR_REMOTE_CONFIRMED") == "1")
    api_key_file = env.get("CASE_INTELLIGENCE_GENERATOR_API_KEY_FILE", "").strip()
    if external_generator_api_key_stdin:
        api_key = _read_api_key_from_stdin()
    else:
        api_key = env.get("CASE_INTELLIGENCE_GENERATOR_API_KEY", "").strip()
        norm_server = server.casefold()
        if not api_key and norm_server == "openai":
            api_key = env.get("OPENAI_API_KEY", "").strip()
        elif not api_key and norm_server == "anthropic":
            api_key = env.get("ANTHROPIC_API_KEY", "").strip()
        elif not api_key and norm_server == "gemini":
            api_key = env.get("GEMINI_API_KEY", "").strip()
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


def _proxy_script_candidates() -> tuple[Path, ...]:
    candidates: list[Path] = []
    checkout = Path(__file__).resolve().parents[2].joinpath("deploy", "egress-proxy", "proxy").with_suffix(".py")
    candidates.append(checkout)
    try:
        dist = importlib.metadata.distribution("exculpata")
    except importlib.metadata.PackageNotFoundError:
        dist = None
    if dist is not None:
        for entry in dist.files or ():
            parts = entry.parts
            if (
                len(parts) >= 3
                and parts[-3:-1] == ("exculpata", "egress-proxy")
                and entry.stem == "proxy"
                and entry.suffix == ".py"
            ):
                candidates.append(Path(dist.locate_file(entry)).resolve())
    data_root = sysconfig.get_path("data")
    if data_root:
        candidates.append(
            Path(data_root).joinpath("share", "exculpata", "egress-proxy", "proxy").with_suffix(".py")
        )
    deduped: list[Path] = []
    for candidate in candidates:
        if candidate not in deduped:
            deduped.append(candidate)
    return tuple(deduped)


def _proxy_script_path() -> Path:
    candidates = _proxy_script_candidates()
    for path in candidates:
        if path.is_file():
            return path
    searched = ", ".join(str(path) for path in candidates)
    raise RuntimeError(
        f"Bounded CONNECT egress relay script not found (searched: {searched}). "
        "Install the `exculpata` package or run from an editable source checkout (`make bootstrap`)."
    )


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


def seed_solo_demo_matter(config: SoloConfig, *, timeout_seconds: float = 30.0) -> tuple[str | None, int]:
    """Seed a checked-in synthetic demo matter once via the real sealed-receipt intake path."""
    import hashlib
    import re
    import uuid
    from fastapi.testclient import TestClient
    from .identity import LOGIN_CHALLENGE_COOKIE

    if not config.demo:
        return None, 0
    demo_name = config.demo
    corpus = _demo_corpus_dir(demo_name)
    paths = sorted(path for path in corpus.rglob("*") if path.is_file())
    if not paths or any(path.is_symlink() for path in paths):
        raise ValueError(f"Synthetic demo corpus '{demo_name}' must contain regular files.")
    name, descriptor, collection_name = SOLO_DEMO_CORPORA[demo_name]
    has_dat = any(path.suffix.lower() == ".dat" for path in paths)
    files = [
        {
            "name": path.name,
            "relative_path": f"Vol1/{path.relative_to(corpus).as_posix()}" if has_dat else path.relative_to(corpus).as_posix(),
            "size": path.stat().st_size,
            "media_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        }
        for path in paths
    ]
    seed_app = build_solo_app(config)
    with TestClient(seed_app, base_url=f"http://{LOOPBACK_HOST}", follow_redirects=False) as client:
        bench = seed_app.state.workbench
        if bench.workspace.list_matters(_SOLO_PREVIEW_ACTOR_ID):
            return None, 0
        matter = bench.create_matter(name, descriptor, _SOLO_PREVIEW_ACTOR_ID)
        if client.get("/auth/login").status_code != 200:
            raise RuntimeError("Solo demo sign-in page was unavailable.")
        login = client.post(
            "/auth/login",
            data={
                "identity_subject": "taylor-morgan",
                "login_challenge": client.cookies.get(LOGIN_CHALLENGE_COOKIE),
                "next": "/matters/new",
            },
        )
        if login.status_code != 303:
            raise RuntimeError("Solo demo preview sign-in did not succeed.")
        page = client.get("/matters/new")
        csrf = re.search(r'data-csrf-token="([0-9a-f]{64})"', page.text)
        if csrf is None:
            raise RuntimeError("Solo demo sign-in did not supply a CSRF token.")
        client.headers["X-CSRF-Token"] = csrf.group(1)
        prefix = f"/matters/{matter.slug}"
        preflight_resp = client.post(prefix + "/upload-preflight", json={"files": files})
        if preflight_resp.status_code != 200:
            raise RuntimeError(f"Solo demo preflight failed ({preflight_resp.status_code}).")
        preflight = preflight_resp.json()
        indexes = list(range(len(files)))
        receipt_resp = client.post(
            prefix + "/intake-receipts",
            json={
                "selection_key": uuid.uuid4().hex,
                "selection_fingerprint": hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
                "selected_count": len(files),
                "eligible_indexes": indexes,
                "collection_name": collection_name,
            },
        )
        if receipt_resp.status_code != 201:
            raise RuntimeError(f"Solo demo intake receipt creation failed ({receipt_resp.status_code}).")
        receipt = receipt_resp.json()
        receipt_api = prefix + "/intake-receipts/" + receipt["receipt_id"]
        if client.post(
            receipt_api + "/items",
            json={"start": 0, "files": files, "reviewed_states": [item["state"] for item in preflight["items"]]},
        ).status_code != 200:
            raise RuntimeError("Solo demo intake receipt items failed.")
        if client.post(receipt_api + "/seal").status_code != 200:
            raise RuntimeError("Solo demo intake receipt seal failed.")
        session_resp = client.post(
            prefix + "/upload-sessions",
            json={
                "files": files,
                "collection_name": collection_name,
                "intake_receipt_id": receipt["receipt_id"],
                "intake_ordinals": indexes,
            },
        )
        if session_resp.status_code != 201:
            raise RuntimeError(f"Solo demo upload session failed ({session_resp.status_code}).")
        session = session_resp.json()
        for path, item in zip(paths, session["items"], strict=True):
            put = client.put(
                item["chunk_url"],
                content=path.read_bytes(),
                headers={"Content-Type": "application/octet-stream", "X-Upload-Offset": "0"},
            )
            if put.status_code != 200:
                raise RuntimeError(f"Solo demo upload chunk failed for {path.name} ({put.status_code}).")
            fin = client.post(item["finalize_url"])
            if fin.status_code != 200:
                raise RuntimeError(f"Solo demo upload finalize failed for {path.name} ({fin.status_code}).")
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            readiness = bench.workspace.matter_readiness(matter.matter_id)
            if readiness.total_count == len(paths) and readiness.processing_count == 0:
                break
            time.sleep(0.05)
        if has_dat:
            from .modules.discovery_review import fields as discovery_fields
            from .modules.discovery_review.stored_index.rebuild import SERVICES

            store = bench.source_store(matter)
            stored = next(
                (service for service in tuple(SERVICES) if service.context.db.connection is bench.workspace.connection),
                None,
            )
            if stored is not None:
                definition = discovery_fields.load_definition()
                for _ in range(200):
                    stored.current(matter.matter_id, store, definition, matter=matter)
                    state = stored.repository.state(matter.matter_id)
                    if state and state.get("phase") == "complete" and not state.get("pending"):
                        break
        return matter.slug, len(paths)


def _ensure_private_workspace_dir(data_dir: Path) -> Path:
    """Ensure the solo data directory exists, is owner-owned, and enforces mode 0700."""
    root = data_dir.expanduser().resolve(strict=False)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(root, 0o700)
    except OSError as exc:
        raise PermissionError(
            f"Could not secure owner-only permissions (0700) on solo workspace directory '{root}': {exc}. "
            "Choose an owner-owned --data-dir."
        ) from exc
    if os.name == "posix":
        st = root.stat()
        if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
            raise PermissionError(
                f"Solo workspace directory '{root}' must be owned by the current account. "
                "Choose an owner-owned --data-dir."
            )
        if stat.S_IMODE(st.st_mode) & 0o077 != 0:
            raise PermissionError(
                f"Solo workspace directory '{root}' must be owner-only (0700), "
                f"got mode {stat.S_IMODE(st.st_mode):04o}. Choose an owner-owned --data-dir."
            )
    return root


def initialize_solo_workspace(config: SoloConfig) -> Path:
    """Create persistent owner-only solo data directory and content-free profile metadata."""
    config.validate()
    verify_no_ambient_postgres()
    root = _ensure_private_workspace_dir(config.data_dir)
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
    root = _ensure_private_workspace_dir(config.data_dir)
    from .workbench import create_workbench_app

    policy = (
        StoragePolicy(reserve_bytes=config.storage_reserve_bytes)
        if config.storage_reserve_bytes is not None
        else StoragePolicy.from_environment()
    )
    return create_workbench_app(
        root,
        auth_mode=config.auth_mode,
        secure_cookie=False,
        learned_retrieval=False,
        background_ingestion=True,
        ingestion_workers=1,
        answer_workers=1,
        storage_policy=policy,
        malware_scan_mode="disabled",
    )


def sync_solo_production_index(app) -> None:
    """Sync discovery-review production load files for existing solo matters on startup."""
    from .modules.discovery_review import fields as discovery_fields
    from .modules.discovery_review.stored_index.rebuild import SERVICES

    bench = app.state.workbench
    stored = next(
        (service for service in tuple(SERVICES) if service.context.db.connection is bench.workspace.connection),
        None,
    )
    if stored is None:
        return
    definition = discovery_fields.load_definition()
    for matter in bench.workspace.list_matters(_SOLO_PREVIEW_ACTOR_ID):
        store = bench.source_store(matter)
        for _ in range(200):
            stored.current(matter.matter_id, store, definition, matter=matter)
            state = stored.repository.state(matter.matter_id)
            if state and state.get("phase") == "complete" and not state.get("pending"):
                break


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
            f" ({config.generator.resolved_url}"
            f"{', local_loopback=true' if config.generator.local_loopback else ''})"
            if config.generator is not None
            else ""
        )
        demo_note = f", demo={config.demo}" if config.demo else ""
        print(f"Solo dry-run validated: {url} (data={root}, auth={config.auth_mode}, sqlite_only=true{demo_note}{gen_note})")
        return 0
    verify_native_solo_dependencies()
    tool_caps = local_tool_capabilities()
    with ExitStack() as stack:
        solo_env: dict[str, str] = {}
        if not os.environ.get("CASE_INTELLIGENCE_OCR_MODE", "").strip() and tool_caps["pdftoppm"] and tool_caps["tesseract"]:
            solo_env["CASE_INTELLIGENCE_OCR_MODE"] = "expanded"
        if config.generator is not None:
            if config.generator.local_loopback:
                solo_env.update(config.generator.environment(""))
            else:
                relay = stack.enter_context(
                    SoloEgressRelay(config.generator.resolved_url, config.generator.egress_pins)
                )
                solo_env.update(config.generator.environment(relay.proxy_url))
        if solo_env:
            stack.enter_context(_applied_environment(solo_env))
        initialize_solo_workspace(config)
        seeded_slug = None
        seeded_count = 0
        if config.demo:
            seeded_slug, seeded_count = seed_solo_demo_matter(config)
        app = build_solo_app(config)
        if config.demo:
            sync_solo_production_index(app)
        print(f"Exculpata Solo workspace ready at {url}")
        print(f"Data directory: {root} (SQLite-only, loopback-only, auth={config.auth_mode})")
        print(
            "Local tools: "
            f"PDF render={'yes' if (tool_caps['pdftoppm'] or tool_caps['pypdfium2']) else 'no'}, "
            f"OCR={'yes' if (tool_caps['pdftoppm'] and tool_caps['tesseract']) else 'no'}, "
            f"FFmpeg={'yes' if tool_caps['ffmpeg'] else 'no'}"
        )
        if seeded_slug:
            print(f"Seeded synthetic demo '{config.demo}' ({seeded_count} records) -> {url}/matters/{seeded_slug}/home")
        if config.generator is not None:
            if config.generator.local_loopback:
                print(
                    f"Local loopback model: {config.generator.normalized_server} "
                    f"({config.generator.model.strip()} @ {config.generator.resolved_url}) — zero external egress"
                )
            else:
                print(
                    f"External model API: {config.generator.normalized_server} "
                    f"({config.generator.model.strip()} @ {config.generator.resolved_url}) "
                    "via loopback CONNECT relay"
                )
                print("Approve the per-matter model grant in Matter Setup (/matters/<slug>/setup#model-grants) before asking the Case Assistant.")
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
        "--local-llm",
        choices=SOLO_LOCAL_LLM_SERVERS,
        default=None,
        help="connect directly to a local loopback model server (ollama, llamacpp, lmstudio)",
    )
    up.add_argument(
        "--local-llm-model",
        default=None,
        help="model identifier served by the local loopback LLM server",
    )
    up.add_argument(
        "--local-llm-port",
        type=int,
        default=None,
        help="explicit loopback TCP port for --local-llm (defaults: ollama 11434, llamacpp 8080, lmstudio 1234)",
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
