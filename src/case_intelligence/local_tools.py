"""Safe cross-platform resolution of local media, OCR, and PDF rendering binaries."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import shutil

ALLOWED_LOCAL_TOOLS = frozenset({"pdftoppm", "pdftotext", "tesseract", "ffmpeg", "ffprobe", "identify"})
_STANDARD_BIN_DIRS = (
    Path("/usr/bin"),
    Path("/opt/homebrew/bin"),
    Path("/usr/local/bin"),
)
_SAFE_PATH = "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin"


def safe_subprocess_env(*, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return a clean subprocess environment containing standard Linux and Homebrew bin paths."""
    env = {
        "PATH": _SAFE_PATH,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "OMP_THREAD_LIMIT": "1",
    }
    if extra:
        env.update(extra)
    return env


def _is_safe_executable(candidate: Path) -> str | None:
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        return None
    posix = resolved.as_posix()
    if posix.startswith("/tmp/") or posix.startswith("/var/tmp/"):
        return None
    return str(candidate)


def resolve_binary(name: str) -> str | None:
    """Resolve one allowlisted local tool binary across Linux and macOS standard locations."""
    if name not in ALLOWED_LOCAL_TOOLS:
        raise ValueError(f"Unsupported local binary requested: {name}")
    for directory in _STANDARD_BIN_DIRS:
        candidate = directory / name
        found = _is_safe_executable(candidate)
        if found:
            return found
    located = shutil.which(name)
    if located:
        candidate = Path(located)
        if candidate.is_absolute():
            return _is_safe_executable(candidate)
    return None


def local_tool_capabilities() -> dict[str, bool]:
    """Report availability of local PDF rendering, OCR, and media tools without running them."""
    return {
        "pdftoppm": resolve_binary("pdftoppm") is not None,
        "pdftotext": resolve_binary("pdftotext") is not None,
        "tesseract": resolve_binary("tesseract") is not None,
        "ffmpeg": resolve_binary("ffmpeg") is not None,
        "ffprobe": resolve_binary("ffprobe") is not None,
        "pypdfium2": importlib.util.find_spec("pypdfium2") is not None,
    }
