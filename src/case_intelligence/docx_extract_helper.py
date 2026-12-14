"""Bounded child process for native OOXML/DOCX text extraction."""
from __future__ import annotations

import json
import resource
import sys
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from xml.etree import ElementTree

from .archive_parts import bounded_xml, office_parts
from .office_layers import hidden_styles, inspect_layers, office_document, visible_text

MAX_BLOCKS = 100_000
MAX_SECTION_CHARS = 50_000
MAX_TOTAL_CHARS = 5_000_000
MAX_SECTIONS = 5_000
BLOCKS_PER_SECTION = 12
TARGET_SECTION_CHARS = 8_000
WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _limit_process() -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    memory = 512 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_FSIZE, (16 * 1024 * 1024, 16 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))


def _tag(name: str) -> str:
    return f"{{{WORD_NS}}}{name}"


def _paragraph(node: ElementTree.Element, hidden) -> tuple[str, bool]:
    text = visible_text(node, hidden)
    style = node.find(f"./{_tag('pPr')}/{_tag('pStyle')}")
    style_value = "" if style is None else style.attrib.get(_tag("val"), "")
    return text, style_value.casefold().startswith("heading")


def _table(node: ElementTree.Element, hidden) -> str:
    rows: list[str] = []
    for row in node.findall(f"./{_tag('tr')}"):
        cells = [" ".join(visible_text(cell, hidden).split()) for cell in row.findall(f"./{_tag('tc')}")]
        if any(cells):
            rows.append(" | ".join(cells))
    return "\n".join(rows)


def _sections(document_xml: bytes) -> list[dict[str, object]]:
    return _word_sections(bounded_xml(document_xml), frozenset())


def _word_sections(root, hidden):
    body = root.find(f"./{_tag('body')}")
    if body is None:
        raise ValueError("body")
    blocks: list[tuple[str, bool]] = []
    for child in body:
        if child.tag == _tag("p"):
            text, heading = _paragraph(child, hidden)
        elif child.tag == _tag("tbl"):
            text, heading = _table(child, hidden), False
        else:
            continue
        text = text.strip()
        if text:
            blocks.append((text, heading))
            if len(blocks) > MAX_BLOCKS:
                raise OverflowError("block_limit")

    sections: list[str] = []
    current: list[str] = []
    current_chars = 0
    for text, heading in blocks:
        start_new = bool(current) and (
            heading
            or len(current) >= BLOCKS_PER_SECTION
            or current_chars + len(text) + 1 > TARGET_SECTION_CHARS
        )
        if start_new:
            sections.append("\n".join(current))
            current = []
            current_chars = 0
        current.append(text)
        current_chars += len(text) + 1
    if current:
        sections.append("\n".join(current))
    if not sections:
        return []
    if len(sections) > MAX_SECTIONS:
        raise OverflowError("section_limit")
    total = 0
    payload: list[dict[str, object]] = []
    for index, text in enumerate(sections, 1):
        if len(text) > MAX_SECTION_CHARS:
            raise OverflowError("section_limit")
        total += len(text)
        if total > MAX_TOTAL_CHARS:
            raise OverflowError("text_limit")
        payload.append({"section_number": index, "text": text})
    return payload


def main() -> int:
    _limit_process()
    mode, suffix, *source = sys.argv[1:]
    try:
        if mode == "inspect" and not source:
            raw = sys.stdin.buffer.read(64 * 1024**2 + 1)
        elif mode == "sections" and len(source) == 1:
            with Path(source[0]).open("rb") as stream:
                raw = stream.read(64 * 1024**2 + 1)
        else:
            raise ValueError("mode")
        if suffix not in (".docx", ".pptx") or not raw.startswith(b"PK\x03\x04"):
            raise ValueError("signature")
        if len(raw) > 64 * 1024**2:
            raise OverflowError("expanded_size_limit")
        with office_parts(raw) as package:
            root = office_document(package, suffix)
            if mode == "sections" and suffix == ".docx":
                result = {"sections": _word_sections(root, hidden_styles(package))}
            else:
                layers, gaps = inspect_layers(package, suffix, root)
                result = {"layers": layers, "gaps": gaps}
                if mode == "sections":
                    groups = groupby((r for r in layers if r["layer"] == "body"), itemgetter("slide"))
                    result = {"sections": [
                        dict(section_number=i, text="\n".join(row["text"] for row in runs), slide=slide)
                        for i, (slide, runs) in enumerate(groups, 1)
                    ]}
        output = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(output) > 16 * 1024**2:
            raise OverflowError("text_limit")
        sys.stdout.buffer.write(output)
        return 0
    except OverflowError as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    except Exception:
        print(json.dumps({"error": "malformed"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
