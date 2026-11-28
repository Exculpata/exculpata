#!/usr/bin/env python3
"""Hashed restricted-wording gate for text files and commit messages (#302).

Stores only SHA-256 digests of normalized word n-grams so restricted terms are
never published in the repository. Diagnostics suggest the neutral replacement
phrase without echoing matched input text.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess


WORDING_LIST_FILENAME = "publication_wording_list.json"
WORD_RE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*")
IGNORED_DIRECTORIES = {".git", ".venv", ".pytest_cache", "__pycache__", "node_modules"}
BINARY_SUFFIXES = frozenset({
    ".avi", ".docx", ".flac", ".gif", ".ico", ".jpeg", ".jpg", ".m4a", ".mkv",
    ".mov", ".mp3", ".mp4", ".ogg", ".opus", ".otf", ".pdf", ".png", ".pyc",
    ".pyz", ".ttf", ".wav", ".webm", ".webp", ".wma", ".wmv", ".woff", ".woff2",
    ".zip",
})


@dataclass(frozen=True)
class WordingFinding:
    location: str
    rule: str


@dataclass(frozen=True)
class WordingRules:
    by_token_count: dict[int, dict[str, str]]
    history_cutoff_commit: str | None = None


def load_wording_rules(path: Path) -> WordingRules:
    """Load and fail-closed validate the hashed wording list."""
    metadata = path.lstat()
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise RuntimeError("Wording list file is unsafe")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Wording list JSON is invalid") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("Wording list schema is invalid")
    allowed_top = {"schema_version", "entries", "history_cutoff_commit"}
    if not {"schema_version", "entries"} <= set(payload.keys()) or not set(payload.keys()) <= allowed_top:
        raise RuntimeError("Wording list schema is invalid")
    version = payload["schema_version"]
    entries = payload["entries"]
    cutoff = payload.get("history_cutoff_commit")
    if isinstance(version, bool) or version != 1 or not isinstance(entries, list):
        raise RuntimeError("Wording list version or entries field is invalid")
    if cutoff is not None:
        if not isinstance(cutoff, str) or re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", cutoff) is None:
            raise RuntimeError("Wording list history_cutoff_commit is invalid")
    by_n: dict[int, dict[str, str]] = {}
    required = {"sha256", "token_count", "replacement"}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry.keys()) != required:
            raise RuntimeError("Wording list entry schema is invalid")
        digest = entry["sha256"]
        token_count = entry["token_count"]
        replacement = entry["replacement"]
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise RuntimeError("Wording list sha256 is invalid")
        if isinstance(token_count, bool) or not isinstance(token_count, int) or not 1 <= token_count <= 8:
            raise RuntimeError("Wording list token_count is invalid")
        if not isinstance(replacement, str) or not 1 <= len(replacement.strip()) <= 120:
            raise RuntimeError("Wording list replacement is invalid")
        by_n.setdefault(token_count, {})[digest] = replacement.strip()
    return WordingRules(by_token_count=by_n, history_cutoff_commit=cutoff)


def scan_text(text: str, *, location: str, rules: WordingRules) -> list[WordingFinding]:
    """Scan normalized word n-grams and report suggested neutral wording."""
    if not rules.by_token_count or not text:
        return []
    tokens = WORD_RE.findall(text.lower())
    if not tokens:
        return []
    suggestions: set[str] = set()
    for n, mapping in rules.by_token_count.items():
        if len(tokens) < n:
            continue
        for idx in range(len(tokens) - n + 1):
            gram = " ".join(tokens[idx : idx + n])
            digest = hashlib.sha256(gram.encode("utf-8")).hexdigest()
            replacement = mapping.get(digest)
            if replacement is not None:
                suggestions.add(replacement)
    return [
        WordingFinding(location, f"restricted-wording (use '{replacement}')")
        for replacement in sorted(suggestions)
    ]


def is_binary_bytes(data: bytes) -> bool:
    return b"\x00" in data[:4096]


_is_binary_bytes = is_binary_bytes


def scan_tree(
    root: Path,
    *,
    rules: WordingRules,
    sanitize_location=None,
) -> list[WordingFinding]:
    """Scan text files in the working tree, ignoring binary media and binary blobs."""
    findings: list[WordingFinding] = []
    for directory, names, files in os.walk(root, followlinks=False):
        names[:] = sorted(name for name in names if name not in IGNORED_DIRECTORIES)
        base = Path(directory)
        for name in sorted(files):
            if name in IGNORED_DIRECTORIES:
                continue
            path = base / name
            if path.suffix.casefold() in BINARY_SUFFIXES:
                continue
            try:
                metadata = path.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
                continue
            if metadata.st_size > 25 * 1024 * 1024:
                continue
            try:
                data = path.read_bytes()
            except OSError:
                continue
            if is_binary_bytes(data):
                continue
            relative = path.relative_to(root).as_posix()
            location = sanitize_location(relative) if sanitize_location is not None else relative
            findings.extend(
                scan_text(data.decode("utf-8", errors="ignore"), location=location, rules=rules)
            )
    return findings


def scan_commit_messages(
    root: Path,
    *,
    rules: WordingRules,
    commit_range: str | None = None,
) -> list[WordingFinding]:
    """Scan commit messages in the pushed/new commit range (never pre-cutoff history)."""
    if not (root / ".git").exists():
        return []
    head_check = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    )
    if head_check.returncode != 0:
        return []
    if commit_range:
        if re.fullmatch(r"[0-9A-Za-z_./~^]+(?:\.\.[0-9A-Za-z_./~^]+)?", commit_range) is None or commit_range.startswith("-"):
            raise RuntimeError("Wording commit range is invalid")
        rev_args = ["git", "rev-list", commit_range]
    elif rules.history_cutoff_commit:
        cutoff_exists = subprocess.run(
            ["git", "cat-file", "-e", f"{rules.history_cutoff_commit}^{{commit}}"],
            cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        if cutoff_exists.returncode == 0:
            rev_args = ["git", "rev-list", "--all", f"^{rules.history_cutoff_commit}"]
        else:
            rev_args = ["git", "rev-list", "--all"]
    else:
        rev_args = ["git", "rev-list", "--all"]
    revs = subprocess.run(rev_args, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
    if revs.returncode != 0:
        return [WordingFinding("git-metadata", "wording-history-scan-failed")]
    findings: list[WordingFinding] = []
    for commit in revs.stdout.splitlines():
        commit = commit.strip()
        if not commit:
            continue
        msg = subprocess.run(
            ["git", "show", "-s", "--format=%B", commit],
            cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
        )
        if msg.returncode != 0:
            findings.append(WordingFinding(f"git:{commit[:12]}", "wording-history-scan-failed"))
            continue
        findings.extend(scan_text(msg.stdout, location=f"git:{commit[:12]}:commit-message", rules=rules))
    return findings
