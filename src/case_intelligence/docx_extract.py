"""Resource-bounded native Office extraction for exact section support."""
from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .local_tools import safe_subprocess_env

MAX_DOCX_SECTIONS = 5_000
MAX_DOCX_SECTION_CHARS = 50_000
MAX_DOCX_TOTAL_CHARS = 5_000_000
DOCX_TIMEOUT_SECONDS = 15


@dataclass(frozen=True)
class DocxSection:
    section_number: int
    text: str
    slide: int | None = None


def _run(suffix, *, source=None, raw=None):
    label = suffix[1:].upper()
    args = ["inspect", suffix]
    if source is not None:
        if not source.is_file() or source.is_symlink():
            raise ValueError(f"{label} source must be a regular, non-symlink file")
        args = ["sections", suffix, str(source.resolve(strict=True))]
    try:
        completed = subprocess.run(
            [sys.executable, "-E", "-s", "-S", "-m", "case_intelligence.docx_extract_helper", *args],
            cwd=Path(__file__).resolve().parents[1], env=safe_subprocess_env(), input=raw,
            capture_output=True, check=False, timeout=DOCX_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"{label} extraction timed out") from exc
    if len(completed.stdout) > 16 * 1024 * 1024:
        raise ValueError(f"{label} extraction output exceeded its limit")
    try:
        payload = json.loads(completed.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} could not be extracted") from exc
    error = payload.get("error")
    if error in {"expanded_size_limit", "section_limit", "text_limit", "block_limit"}:
        raise ValueError(f"That {label} exceeds the extraction limits.")
    if completed.returncode != 0 or error:
        raise ValueError(f"That {label} is damaged or malformed.")
    return payload


def office_review(raw, suffix, report):
    payload = _run(suffix, raw=raw)
    report["layers"] = payload["layers"]
    report["gaps"].extend(payload["gaps"])
    counts = {}
    for layer in payload["layers"]:
        layer["sha256"] = report["sha256"]
        kind = layer["layer"]
        counts[kind] = counts.get(kind, 0) + 1
    if "body" not in counts:
        report["gaps"].append("no_native_visible_text")
    for kind, count in counts.items():
        if kind != "body":
            report["findings"].append(dict(kind="office_layer", layer=kind, segments=count))


def extract_docx_sections(path: Path) -> tuple[DocxSection, ...]:
    return _native_sections(path, ".docx")


def extract_pptx_sections(path: Path) -> tuple[DocxSection, ...]:
    return _native_sections(path, ".pptx")


def _native_sections(path, suffix):
    label = suffix[1:].upper()
    payload = _run(suffix, source=Path(path))
    sections = payload.get("sections")
    if not isinstance(sections, list) or len(sections) > MAX_DOCX_SECTIONS:
        raise ValueError(f"{label} extraction returned invalid output")
    result: list[DocxSection] = []
    total = 0
    for index, item in enumerate(sections, 1):
        if (
            not isinstance(item, dict)
            or item.get("section_number") != index
            or not isinstance(item.get("text"), str)
        ):
            raise ValueError(f"{label} extraction returned invalid output")
        text = item["text"]
        if not text or len(text) > MAX_DOCX_SECTION_CHARS:
            raise ValueError(f"{label} extraction returned invalid output")
        total += len(text)
        if total > MAX_DOCX_TOTAL_CHARS:
            raise ValueError(f"That {label} exceeds the extraction limits.")
        slide = item.get("slide")
        if suffix == ".pptx" and (type(slide) is not int or slide < 1):
            raise ValueError("Invalid slide locator")
        result.append(DocxSection(index, text, slide))
    return tuple(result)
