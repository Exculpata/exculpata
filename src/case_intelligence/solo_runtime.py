"""Native Python Solo Defender runtime: persistent, loopback-only, zero-Docker."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path

from .managed_storage import StoragePolicy

SOLO_SCHEMA_VERSION = "exculpata-solo-v1"
DEFAULT_SOLO_PORT = 8786
LOOPBACK_HOST = "127.0.0.1"


def default_solo_data_dir() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "share"
    return base / "exculpata" / "solo"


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
    storage_reserve_bytes: int = 0

    def validate(self) -> None:
        if self.host != LOOPBACK_HOST:
            raise ValueError("Solo mode binds strictly to 127.0.0.1 (loopback only).")
        if not (1 <= self.port <= 65535):
            raise ValueError("Port must be an integer between 1 and 65535.")
        if self.auth_mode not in {"preview", "local"}:
            raise ValueError("Solo mode supports only --auth preview or --auth local.")
        if self.storage_reserve_bytes < 0:
            raise ValueError("Storage reserve must be non-negative.")


def initialize_solo_workspace(config: SoloConfig) -> Path:
    """Create persistent owner-only solo data directory and profile metadata."""
    config.validate()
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
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    profile_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return profile_path


def build_solo_app(config: SoloConfig):
    """Construct the native SQLite-backed FastAPI workbench application."""
    config.validate()
    from .workbench import create_workbench_app

    return create_workbench_app(
        config.data_dir.expanduser().resolve(),
        auth_mode=config.auth_mode,
        secure_cookie=False,
        learned_retrieval=False,
        background_ingestion=True,
        ingestion_workers=1,
        answer_workers=1,
        storage_policy=StoragePolicy(reserve_bytes=config.storage_reserve_bytes),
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
    root = config.data_dir.expanduser().resolve(strict=False)
    url = f"http://{config.host}:{config.port}"
    if dry_run:
        print(f"Solo dry-run validated: {url} (data={root}, auth={config.auth_mode}, sqlite_only=true)")
        return 0
    initialize_solo_workspace(config)
    print(f"Exculpata Solo workspace ready at {url}")
    print(f"Data directory: {root} (SQLite-only, loopback-only, auth={config.auth_mode})")
    print("Upgrade to the hardened multi-user Docker stack anytime with: ./install --docker")
    import uvicorn

    uvicorn.run(
        build_solo_app(config),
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
    up.add_argument("--docker", action="store_true", help="request Docker Compose deployment instead of native solo")
    up.add_argument("--postgres", action="store_true", help="enable PostgreSQL/pgvector (requires --docker)")
    up.add_argument("--clamav", action="store_true", help="enable ClamAV malware scanning (requires --docker)")
    up.add_argument("--transcription", action="store_true", help="enable transcription worker stack (requires --docker)")
    up.add_argument("--multi-user", action="store_true", help="enable hardened multi-user office mode (requires --docker)")
    up.set_defaults(handler=handler)
