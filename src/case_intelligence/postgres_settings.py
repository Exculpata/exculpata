"""Read the private PostgreSQL DSN for both the application and offline rebuilds."""
import os
from pathlib import Path
import stat


def postgres_dsn_from_environment() -> str:
    inline = os.getenv("CASE_INTELLIGENCE_POSTGRES_DSN", "").strip()
    configured_file = os.getenv(
        "CASE_INTELLIGENCE_POSTGRES_DSN_FILE", ""
    ).strip()
    if inline and configured_file:
        raise RuntimeError(
            "Configure only one of CASE_INTELLIGENCE_POSTGRES_DSN or "
            "CASE_INTELLIGENCE_POSTGRES_DSN_FILE"
        )
    if not configured_file:
        return inline
    path = Path(configured_file)
    try:
        metadata = path.lstat()
        if (
            path.is_symlink()
            or not stat.S_ISREG(metadata.st_mode)
            or stat.S_IMODE(metadata.st_mode) != 0o600
            or metadata.st_uid != os.geteuid()
            or metadata.st_size > 4_096
        ):
            raise RuntimeError("PostgreSQL connection file is unsafe")
        value = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError("PostgreSQL connection file is unavailable") from exc
    if not value or any(character in value for character in "\r\n\x00"):
        raise RuntimeError("PostgreSQL connection file is invalid")
    return value
