#!/usr/bin/env python3
"""Fail closed when an OSS candidate contains deployment or secret residue."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import hashlib
import io
import ipaddress
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Iterable


ROOT = Path(__file__).resolve().parents[1]
# Complete owner-supplied set, October 19 2026 (#345). SHA-256 of the
# ASCII-lowercased address bytes; no name, whitespace, or alias rewriting.
MAINTAINER_EMAIL_DIGESTS = frozenset({
    "ae7295bb836bc214423bd65843665313b0507c8cf74439c95dcaed2db2d426cd",
    "3a50f1005a6a06460e89cb24e4e05cdf3fb7c0ac4a505bd890470cc8a9c5dc17",
    "4c3882fd35d77ecd2853a76cc9aea60a3058689d77d45dec872f41bca51e9329",
})
# Owner-reviewed public attribution; exact commit and name/email digest only.
# This retains historical email attribution, never deny terms or content checks.
REVIEWED_COMMIT_EMAIL_IDENTITIES = {
    "6735691a938e42173c6c7a309b700be2e19c0668": {
        "33a1b1226f681d54071f794ee5d2b2cb226c4d91efbe954997eab68adcd3f35b",
    },
    "624fbe4dcfbae093c442955bfb6cc4b6be6fff3e": {
        "33a1b1226f681d54071f794ee5d2b2cb226c4d91efbe954997eab68adcd3f35b",
    },
    "d2f1e779e70063b94fece1291169f547c7c44d83": {
        "33a1b1226f681d54071f794ee5d2b2cb226c4d91efbe954997eab68adcd3f35b",
    },
    "4b8d74be09f41a443abb705bed1c6ab8bb5371c7": {
        "33a1b1226f681d54071f794ee5d2b2cb226c4d91efbe954997eab68adcd3f35b",
    },
    "f8ccae72b39704942c23caecb8195874a74e7699": {
        "33a1b1226f681d54071f794ee5d2b2cb226c4d91efbe954997eab68adcd3f35b",
    },
    "a8f4fbe36439a374746f9c2b2ca9660d89793044": {
        "33a1b1226f681d54071f794ee5d2b2cb226c4d91efbe954997eab68adcd3f35b",
    },
}
# Exact media blobs whose raw bytes were reviewed. Local
# --allow-reviewed-media-digest values are added to this set at scan time.
# docs/assets/exculpata-launch-16x9.mp4 and site/assets/exculpata-launch-16x9.mp4.
# docs/assets/exculpata-launch-9x16.mp4 and site/assets/exculpata-launch-9x16.mp4.
REVIEWED_MEDIA_DIGESTS = (
    "764e069b47c7fb122f7907376868e79498594710745247f0e46416e9f59bd7ca",
    "b82dceab0752282f7442eba2c8630f7f01e4bcd0ec46948c091aba4f8098a62d",
)
ATTRIBUTION_TRAILER = re.compile(
    rb"(?m)^[A-Za-z0-9-]+[ \t]*:[ \t]+[^<>\s\0][^<>\r\n\0]*[ \t]+"
    rb"<([^\r\n]*)>[ \t]*\r?$"
)

UNSUPPORTED_ATTRIBUTION_ADDRESS = (
    "unsupported-attribution-address; use parse_attribution_address() "
    "with one RFC 5322 dot-atom address"
)


def parse_attribution_address(value: bytes) -> bytes | None:
    """Parse one exact ASCII dot-atom address, including bracketed bot atoms."""
    if value.count(b"@") != 1:
        return None
    local, domain = value.split(b"@")
    if not 1 <= len(local) <= 64 or not 1 <= len(domain) <= 253:
        return None
    atom = rb"[A-Za-z0-9!#$%&'*+/=?^_`{|}~\[\]-]+"
    label = rb"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    if re.fullmatch(atom + rb"(?:\." + atom + rb")*", local) is None:
        return None
    if re.fullmatch(label + rb"(?:\." + label + rb")+", domain) is None:
        return None
    return value


def _identity_digest(name: bytes, email: bytes) -> str:
    return hashlib.sha256(name + b"\0" + email).hexdigest()


def _trailer_address_spans(message: bytes, trailers: bytes) -> tuple[tuple[int, int], ...]:
    """Locate bracket contents in Git's raw final trailer paragraph."""
    message = message.rstrip(b"\r\n")
    trailers = trailers.rstrip(b"\r\n")
    if not trailers or not message.endswith(trailers):
        return ()
    offset = len(message) - len(trailers)
    spans = []
    for match in ATTRIBUTION_TRAILER.finditer(trailers):
        start, end = match.span(1)
        while start < end and trailers[start] in b" \t":
            start += 1
        while end > start and trailers[end - 1] in b" \t":
            end -= 1
        spans.append((offset + start, offset + end))
    return tuple(spans)


IGNORED_DIRECTORIES = {".git", ".venv", ".pytest_cache", "__pycache__", "node_modules"}
FORBIDDEN_SUFFIXES = {
    ".db",
    ".cer",
    ".crt",
    ".der",
    ".jks",
    ".key",
    ".keytab",
    ".keystore",
    ".p12",
    ".pfx",
    ".pem",
    ".sqlite",
    ".sqlite3",
}
FORBIDDEN_NAMES = {
    ".env",
    "id_rsa",
    "id_ed25519",
    "credentials",
    "credentials.json",
    "secrets.json",
}
ALLOWED_DOCUMENTATION_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in (
        "192.0.2.0/24",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "2001:db8::/32",
    )
)
IPV4 = re.compile(rb"(?<![0-9])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9])")
IPV6 = re.compile(
    rb"(?<![A-Za-z0-9_:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}"
    rb"(?![A-Za-z0-9_:])"
)
EMAIL = re.compile(
    rb"(?i)(?<![a-z0-9._%+\[\]-])[a-z0-9._%+\[\]-]{1,64}"
    rb"@([a-z0-9.-]{1,253}\.[a-z]{2,63})(?![a-z0-9.-])"
)
# Exact public automation addresses. Brackets are part of the local part so
# Dependabot's no-reply identity is inspected rather than skipped by the grammar.
# Deny terms still apply. The support mailbox is not an identity allowance.
PUBLIC_BOT_NOREPLY_ADDRESSES = frozenset(
    {
        b"49699333+dependabot[bot]@users.noreply.github.com",
        b"noreply@" + b"github.com",
        # Cursor cloud agent commit identity. Exact address only.
        b"cursoragent@" + b"cursor.com",
    }
)
DEPENDABOT_SIGNOFF_LINE = b"Signed-off-by: dependabot[bot] <support@" + b"github.com>"
PUBLIC_GITHUB_CLONE_URL = re.compile(
    r"(?:git@github\.com:|https://github\.com/)"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/"
    r"[A-Za-z0-9._-]{1,100}\.git"
)
GITHUB_NOREPLY_IDENTITY = re.compile(
    r"(?P<account>[0-9]+)\+(?P<username>[A-Za-z0-9-]+)"
    r"@users\.noreply\.github\.com"
)
HOME_PATH = re.compile(rb"(?i)/(?:home|users)/([A-Za-z0-9._-]{1,64})/")
WINDOWS_HOME_PATH = re.compile(
    rb"(?i)(?:[A-Z]:)?\\(?:Users|Documents[ ]and[ ]Settings)\\([^\\/\r\n]{1,128})\\"
)
INTERNAL_FQDN = re.compile(
    rb"(?i)(?<![A-Za-z0-9_-])(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    rb"(?:corp|internal|intranet|lan|local|localdomain|pvt)(?![A-Za-z0-9_.(-])"
)
QUOTED_SECRET_ASSIGNMENT = re.compile(
    rb"(?i)(?:access[_-]?token|api[_-]?key|client[_-]?secret|password|passwd|secret|token)"
    rb"\s*[:=]\s*(['\"])([A-Za-z0-9_./+%@=:-]{20,4096})\1"
)
UNQUOTED_SECRET_ASSIGNMENT = re.compile(
    rb"(?im)(?:access[_-]?token|api[_-]?key|client[_-]?secret|password|passwd|secret|token)"
    rb"\s*[:=]\s*([A-Za-z0-9_./+%@=:-]{20,4096})[ \t]*(?:[#;][^\r\n]*)?$"
)
BEARER_TOKEN = re.compile(
    rb"(?i)\bbearer[ \t]+([A-Za-z0-9._~+/=-]{20,4096})(?![A-Za-z0-9._~+/=-])"
)
PEM_MARKERS = tuple(
    (rule, b"-----BEGIN " + label + b"-----")
    for rule, label in (
        ("private-key-material", b"PRIVATE KEY"),
        ("private-key-material", b"RSA PRIVATE KEY"),
        ("private-key-material", b"EC PRIVATE KEY"),
        ("private-key-material", b"OPENSSH PRIVATE KEY"),
        ("private-key-material", b"ENCRYPTED PRIVATE KEY"),
        ("certificate-material", b"CERTIFICATE"),
        ("certificate-material", b"X509 CERTIFICATE"),
        ("certificate-material", b"CERTIFICATE REQUEST"),
        ("certificate-material", b"NEW CERTIFICATE REQUEST"),
        ("certificate-material", b"PKCS7"),
    )
)
SAFE_LITERAL_PREFIXES = (
    b"synthetic",
    b"example",
    b"placeholder",
    b"change-me",
    b"changeme",
    b"not-a-real",
    b"dry-run",
    b"dummy",
    b"fake-",
    b"fixture-",
    b"test-",
)
SAFE_UNQUOTED_VALUE_PREFIXES = (
    b"/",
    b"./",
    b"../",
    b"self.",
    b"settings.",
    b"config.",
    b"options.",
    b"args.",
)
MEDIA_SUFFIXES = {
    ".avi",
    ".flac",
    ".m4a",
    ".mkv",
    ".mov",
    ".mp3",
    ".mp4",
    ".ogg",
    ".opus",
    ".wav",
    ".webm",
    ".wma",
    ".wmv",
}
IMAGE_MEDIA_SUFFIXES = frozenset({".gif", ".jpeg", ".jpg", ".png", ".webp"})
MEDIA_ALLOWLIST_FILENAME = "publication_media_allowlist.json"
MAX_DERIVED_SCAN_BYTES = 50 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 5_000
_MAX_IMAGE_CHUNKS = 50_000


@dataclass(frozen=True)
class Finding:
    location: str
    rule: str


def _candidate_files(root: Path) -> Iterable[Path]:
    for directory, names, files in os.walk(root, followlinks=False):
        names[:] = sorted(name for name in names if name not in IGNORED_DIRECTORIES)
        base = Path(directory)
        for name in sorted(files):
            if name in IGNORED_DIRECTORIES:
                continue
            yield base / name


def _safe_example_ip(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    return any(address in network for network in ALLOWED_DOCUMENTATION_NETWORKS)


def _previous_fixture_home_owners() -> frozenset[str]:
    """Load retained fixture owners bundled with the reviewed scanner."""
    path = Path(__file__).with_name("publication_home_owners.py")
    if not path.is_file():
        return frozenset()
    import importlib.util

    spec = importlib.util.spec_from_file_location("_publication_home_owners", path)
    if spec is None or spec.loader is None:
        return frozenset()
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    values = getattr(module, "PREVIOUS_FIXTURE_HOME_OWNERS", ())
    return frozenset(item.casefold() for item in values if isinstance(item, str))


_UNIX_HOME_OWNERS = frozenset({"exculpata", "user", "example", *_previous_fixture_home_owners()})
_WINDOWS_HOME_OWNERS = frozenset({"default", "example", "public", "exculpata", "user", *_previous_fixture_home_owners()})


def _recognized_public_automation_email(data: bytes, match: re.Match[bytes]) -> bool:
    """True only for exact public automation addresses or Dependabot's sign-off line."""
    address = match.group(0).lower()
    if address in PUBLIC_BOT_NOREPLY_ADDRESSES:
        return True
    if address != b"support@" + b"github.com":
        return False
    line_start = data.rfind(b"\n", 0, match.start()) + 1
    line_end = data.find(b"\n", match.end())
    if line_end < 0:
        line_end = len(data)
    line = data[line_start:line_end]
    if line.endswith(b"\r"):
        line = line[:-1]
    return line == DEPENDABOT_SIGNOFF_LINE


def _mask_exact_public_literals(
    data: bytes, literals: tuple[bytes, ...]
) -> bytes:
    masked = data
    token_character = rb"A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-"
    for literal in literals:
        if not literal:
            continue
        pattern = re.compile(
            rb"(?<![" + token_character + rb"])"
            + re.escape(literal)
            + rb"(?!["
            + token_character
            + rb"])"
        )
        masked = pattern.sub(lambda match: b"\0" * len(match.group(0)), masked)
    return masked


def _scan_bytes(
    data: bytes,
    *,
    location: str,
    deny: tuple[bytes, ...],
    allowed_deny_literals: tuple[bytes, ...] = (),
    attribution_email_spans: tuple[tuple[int, int], ...] = (),
) -> list[Finding]:
    findings: list[Finding] = []
    lowered = data.lower()

    granted_spans = []
    addresses = []
    unsupported = False
    for start, end in attribution_email_spans:
        address = parse_attribution_address(data[start:end])
        if address is None:
            unsupported = True
        else:
            granted_spans.append((start, end))
            addresses.append(address)
    if unsupported:
        findings.append(Finding(location, UNSUPPORTED_ATTRIBUTION_ADDRESS))

    def granted(match: re.Match[bytes]) -> bool:
        return any(start <= match.start() and match.end() <= end
                   for start, end in granted_spans)

    if any(hashlib.sha256(address.lower()).hexdigest() in MAINTAINER_EMAIL_DIGESTS
           for address in addresses) or any(
        hashlib.sha256(match.group(0).lower()).hexdigest() in MAINTAINER_EMAIL_DIGESTS
        for match in EMAIL.finditer(data) if not granted(match)
    ):
        findings.append(Finding(location, "maintainer-email-address"))
    pem_rules: set[str] = set()
    for rule, marker in PEM_MARKERS:
        if marker.lower() in lowered:
            pem_rules.add(rule)
    findings.extend([Finding(location, rule) for rule in sorted(pem_rules)])
    network_data = data
    logical_path = re.sub(r"^git:[0-9a-f]{12}:", "", location)
    reviewed_cuda_versions = {
        "services/transcription/requirements-nemotron.lock": rb"10[.]3[.](?:9[.]90|7[.]77)",
        "services/transcription/requirements-worker.lock": rb"10[.]3[.](?:9[.]90|7[.]77)",
        "requirements/retrieval.lock": rb"10[.]3[.]7[.]77",
    }
    if logical_path in reviewed_cuda_versions:
        # Reviewed public dependency coordinates, not network endpoints. Exact
        # file, package, version and line grammar only; other rules retain bytes.
        network_data = re.sub(
            rb"(?m)^nvidia-curand-cu12==" + reviewed_cuda_versions[logical_path] + rb"(?: \\)?$",
            b"reviewed-public-dependency-version", data,
        )
    for raw in (*IPV4.findall(network_data), *IPV6.findall(network_data)):
        try:
            address = ipaddress.ip_address(raw.decode("ascii"))
        except ValueError:
            continue
        if address.is_loopback or address.is_unspecified or _safe_example_ip(address):
            continue
        if address.is_private or address.is_link_local:
            findings.append(Finding(location, "private-network-address"))
            break
    for match in EMAIL.finditer(data):
        if granted(match):
            continue
        if _recognized_public_automation_email(data, match):
            continue  # Exact public bot identity or Dependabot sign-off; deny rules still apply.
        domain = match.group(1).decode("ascii", "ignore").casefold()
        if domain not in {
            "example.com",
            "example.net",
            "example.org",
            "example.test",
            "example.invalid",
            "users.noreply.github.com",
        } and not domain.endswith(
            ".example.test"
        ):
            findings.append(Finding(location, "non-example-email-address"))
            break
    for match in HOME_PATH.finditer(data):
        owner = match.group(1).decode("ascii", "ignore").casefold()
        if owner not in _UNIX_HOME_OWNERS:
            findings.append(Finding(location, "personal-home-path"))
            break
    for match in WINDOWS_HOME_PATH.finditer(data):
        owner = match.group(1).decode("ascii", "ignore").casefold()
        if owner not in _WINDOWS_HOME_OWNERS:
            findings.append(Finding(location, "personal-home-path"))
            break
    if INTERNAL_FQDN.search(data):
        findings.append(Finding(location, "internal-fqdn"))
    quoted_values = (
        match.group(2) for match in QUOTED_SECRET_ASSIGNMENT.finditer(data)
    )
    unquoted_values = (
        match.group(1) for match in UNQUOTED_SECRET_ASSIGNMENT.finditer(data)
    )
    for literal in quoted_values:
        if not literal.lower().startswith(SAFE_LITERAL_PREFIXES):
            findings.append(Finding(location, "literal-secret-shaped-value"))
            break
    else:
        for literal in unquoted_values:
            lowered_literal = literal.lower()
            if lowered_literal.startswith(
                (*SAFE_LITERAL_PREFIXES, *SAFE_UNQUOTED_VALUE_PREFIXES)
            ):
                continue
            findings.append(Finding(location, "literal-secret-shaped-value"))
            break
    for match in BEARER_TOKEN.finditer(data):
        literal = match.group(1).lower()
        if not literal.startswith(SAFE_LITERAL_PREFIXES):
            findings.append(Finding(location, "bearer-token"))
            break
    deny_source = _mask_exact_public_literals(data, allowed_deny_literals).lower()
    for term in deny:
        if term and term.lower() in deny_source:
            findings.append(Finding(location, "operator-deny-term"))
            break
    return findings


def _scan_pdf(data: bytes, *, location: str, deny: tuple[bytes, ...]) -> list[Finding]:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data), strict=True)
        if reader.is_encrypted:
            return [Finding(location, "encrypted-document")]
        parts: list[str] = []
        if reader.metadata is not None:
            parts.extend(str(value) for value in reader.metadata.values() if value)
        size = sum(len(value.encode("utf-8", errors="replace")) for value in parts)
        for page in reader.pages:
            value = page.extract_text() or ""
            size += len(value.encode("utf-8", errors="replace"))
            if size > MAX_DERIVED_SCAN_BYTES:
                return [Finding(location, "expanded-document-too-large")]
            parts.append(value)
    except Exception:
        return [Finding(location, "document-inspection-failed")]
    return _scan_bytes(
        "\n".join(parts).encode("utf-8", errors="replace"),
        location=f"{location}#pdf-content",
        deny=deny,
    )


def _scan_media(
    data: bytes,
    *,
    name: str,
    location: str,
    deny: tuple[bytes, ...],
) -> list[Finding]:
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return [Finding(location, "media-inspection-unavailable")]
    try:
        with tempfile.NamedTemporaryFile(
            prefix="exculpata-publication-",
            suffix=Path(name).suffix.casefold(),
        ) as handle:
            handle.write(data)
            handle.flush()
            result = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-show_entries",
                    "format_tags:stream_tags",
                    "-of",
                    "json",
                    handle.name,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=30,
            )
    except (OSError, subprocess.TimeoutExpired):
        return [Finding(location, "media-inspection-failed")]
    if result.returncode != 0 or len(result.stdout) > MAX_DERIVED_SCAN_BYTES:
        return [Finding(location, "media-inspection-failed")]
    try:
        metadata = json.loads(result.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return [Finding(location, "media-inspection-failed")]
    findings = _scan_bytes(
        result.stdout,
        location=f"{location}#media-metadata",
        deny=deny,
    )
    if not isinstance(metadata, dict):
        findings.append(Finding(
            location,
            "unsupported-media-metadata; use _scan_media() with ffprobe JSON object output",
        ))
    return findings


def _scan_archive(data: bytes, *, location: str, deny: tuple[bytes, ...]) -> list[Finding]:
    findings: list[Finding] = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > MAX_ARCHIVE_MEMBERS:
                return [Finding(location, "archive-member-limit")]
            expanded = 0
            for index, member in enumerate(members, start=1):
                member_location = f"{location}!member[{index}]"
                findings.extend(
                    _scan_bytes(
                        member.filename.encode("utf-8", errors="surrogateescape"),
                        location=f"{member_location}-name",
                        deny=deny,
                    )
                )
                member_path = PurePosixPath(member.filename)
                if (
                    member_path.is_absolute()
                    or ".." in member_path.parts
                    or "\\" in member.filename
                    or "\x00" in member.filename
                ):
                    findings.append(Finding(member_location, "unsafe-archive-member-name"))
                member_mode = member.external_attr >> 16
                if stat.S_ISLNK(member_mode):
                    findings.append(Finding(member_location, "symbolic-link"))
                if member.is_dir():
                    continue
                if (
                    member_path.name in FORBIDDEN_NAMES
                    or member_path.suffix.casefold() in FORBIDDEN_SUFFIXES
                ):
                    findings.append(Finding(member_location, "runtime-or-credential-file"))
                    continue
                if member.flag_bits & 0x1:
                    return [Finding(location, "encrypted-document")]
                expanded += member.file_size
                if (
                    member.file_size > MAX_DERIVED_SCAN_BYTES
                    or expanded > MAX_DERIVED_SCAN_BYTES
                ):
                    return [Finding(location, "expanded-document-too-large")]
                findings.extend(
                    _scan_bytes(
                        archive.read(member),
                        location=member_location,
                        deny=deny,
                    )
                )
    except (OSError, RuntimeError, zipfile.BadZipFile, zipfile.LargeZipFile):
        return [Finding(location, "document-inspection-failed")]
    return findings


def load_media_allowlist(path: Path, *, today: date | None = None) -> tuple[str, ...]:
    """Load and fail-closed validate reviewed binary media SHA-256 dispositions."""
    metadata = path.lstat()
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise RuntimeError("Media allowlist file is unsafe")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Media allowlist JSON is invalid") from exc
    if not isinstance(payload, dict) or set(payload.keys()) != {"schema_version", "entries"}:
        raise RuntimeError("Media allowlist schema is invalid")
    version = payload["schema_version"]
    entries = payload["entries"]
    if isinstance(version, bool) or version != 1 or not isinstance(entries, list):
        raise RuntimeError("Media allowlist version or entries field is invalid")
    current_date = today or datetime.now(timezone.utc).date()
    digests: list[str] = []
    required_keys = {"sha256", "reason", "approver", "expires_on"}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry.keys()) != required_keys:
            raise RuntimeError("Media allowlist entry schema is invalid")
        sha256 = entry["sha256"]
        reason = entry["reason"]
        approver = entry["approver"]
        expires_on = entry["expires_on"]
        if not isinstance(sha256, str) or re.fullmatch(r"[0-9a-f]{64}", sha256) is None:
            raise RuntimeError("Media allowlist sha256 is invalid")
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
            raise RuntimeError("Media allowlist reason is invalid")
        if not isinstance(approver, str) or not 1 <= len(approver.strip()) <= 100:
            raise RuntimeError("Media allowlist approver is invalid")
        if not isinstance(expires_on, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", expires_on) is None:
            raise RuntimeError("Media allowlist expires_on date is invalid")
        try:
            expiry = date.fromisoformat(expires_on)
        except ValueError as exc:
            raise RuntimeError("Media allowlist expires_on date is invalid") from exc
        if expiry < current_date:
            raise RuntimeError("Reviewed media allowlist entry has expired")
        digests.append(sha256)
    return tuple(dict.fromkeys(digests))


def _bounded_zlib_decompress(payload: bytes) -> bytes | None:
    try:
        decompressor = zlib.decompressobj()
        expanded = decompressor.decompress(payload, MAX_DERIVED_SCAN_BYTES + 1)
        if len(expanded) > MAX_DERIVED_SCAN_BYTES or decompressor.unconsumed_tail:
            return None
        tail = decompressor.flush()
        if len(expanded) + len(tail) > MAX_DERIVED_SCAN_BYTES:
            return None
        return expanded + tail
    except zlib.error:
        return None


def _validate_gif_lzw(stream: bytes, *, min_code_size: int, expected_pixels: int) -> bool:
    if not (2 <= min_code_size <= 8) or expected_pixels <= 0 or expected_pixels > 64 * 1024 * 1024:
        return False
    clear_code = 1 << min_code_size
    eoi_code = clear_code + 1
    code_size = min_code_size + 1
    next_code = eoi_code + 1
    code_len = [1] * clear_code + [0, 0]
    prev_code = -1
    pixels = 0
    bit_buf = 0
    bit_count = 0
    byte_pos = 0
    stream_len = len(stream)
    saw_eoi = False

    while True:
        while bit_count < code_size:
            if byte_pos >= stream_len:
                return pixels == expected_pixels and saw_eoi
            bit_buf |= stream[byte_pos] << bit_count
            bit_count += 8
            byte_pos += 1
        code = bit_buf & ((1 << code_size) - 1)
        bit_buf >>= code_size
        bit_count -= code_size
        if code == clear_code:
            code_size = min_code_size + 1
            next_code = eoi_code + 1
            code_len = [1] * clear_code + [0, 0]
            prev_code = -1
            continue
        if code == eoi_code:
            saw_eoi = True
            break
        if code < next_code:
            entry_len = code_len[code]
        elif code == next_code and prev_code >= 0:
            entry_len = code_len[prev_code] + 1
        else:
            return False
        pixels += entry_len
        if pixels > expected_pixels:
            return False
        if prev_code >= 0 and next_code < 4096:
            code_len.append(code_len[prev_code] + 1)
            next_code += 1
            if next_code == (1 << code_size) and code_size < 12:
                code_size += 1
        prev_code = code

    return saw_eoi and pixels == expected_pixels and (stream_len - byte_pos) <= 1


def _extract_gif_metadata(data: bytes) -> tuple[bool, bytes]:
    if len(data) < 14 or data[:6] not in {b"GIF87a", b"GIF89a"}:
        return False, b""
    screen_w, screen_h = struct.unpack("<HH", data[6:10])
    if screen_w == 0 or screen_h == 0:
        return False, b""
    packed = data[10]
    pos = 13
    if packed & 0x80:
        pos += 3 * (1 << ((packed & 0x07) + 1))
    if pos > len(data):
        return False, b""
    parts: list[bytes] = []
    total = 0
    has_image = False

    def add_meta(chunk: bytes) -> bool:
        nonlocal total
        if not chunk:
            return True
        total += len(chunk)
        if total > MAX_DERIVED_SCAN_BYTES:
            return False
        parts.append(chunk)
        return True

    for _ in range(_MAX_IMAGE_CHUNKS):
        if pos >= len(data):
            return False, b""
        marker = data[pos]
        if marker == 0x3B:
            if not has_image:
                return False, b""
            if pos + 1 < len(data) and not add_meta(data[pos + 1:]):
                return False, b""
            return True, b"\n".join(parts)
        if marker == 0x2C:
            if pos + 10 > len(data):
                return False, b""
            _left, _top, img_w, img_h = struct.unpack("<HHHH", data[pos + 1 : pos + 9])
            if img_w == 0 or img_h == 0:
                return False, b""
            img_packed = data[pos + 9]
            pos += 10
            if img_packed & 0x80:
                pos += 3 * (1 << ((img_packed & 0x07) + 1))
            if pos >= len(data):
                return False, b""
            min_code_size = data[pos]
            pos += 1
            lzw_bytes = bytearray()
            for _sub in range(_MAX_IMAGE_CHUNKS):
                if pos >= len(data):
                    return False, b""
                sub_len = data[pos]
                pos += 1
                if sub_len == 0:
                    break
                if pos + sub_len > len(data):
                    return False, b""
                lzw_bytes.extend(data[pos : pos + sub_len])
                if len(lzw_bytes) > MAX_DERIVED_SCAN_BYTES:
                    return False, b""
                pos += sub_len
            else:
                return False, b""
            if not _validate_gif_lzw(
                bytes(lzw_bytes), min_code_size=min_code_size, expected_pixels=img_w * img_h
            ):
                return False, b""
            has_image = True
        elif marker == 0x21:
            if pos + 2 > len(data):
                return False, b""
            label = data[pos + 1]
            pos += 2
            ext_bytes = bytearray()
            for _sub in range(_MAX_IMAGE_CHUNKS):
                if pos >= len(data):
                    return False, b""
                sub_len = data[pos]
                pos += 1
                if sub_len == 0:
                    break
                if pos + sub_len > len(data):
                    return False, b""
                if label != 0xF9:
                    ext_bytes.extend(data[pos : pos + sub_len])
                    if len(ext_bytes) > MAX_DERIVED_SCAN_BYTES:
                        return False, b""
                elif sub_len != 4:
                    return False, b""
                pos += sub_len
            else:
                return False, b""
            if label != 0xF9 and not add_meta(bytes(ext_bytes)):
                return False, b""
        else:
            return False, b""
    return False, b""


_PNG_COLOR_TYPE_SPEC: dict[int, tuple[int, frozenset[int]]] = {
    0: (1, frozenset({1, 2, 4, 8, 16})),
    2: (3, frozenset({8, 16})),
    3: (1, frozenset({1, 2, 4, 8})),
    4: (2, frozenset({8, 16})),
    6: (4, frozenset({8, 16})),
}
_PNG_ADAM7_PASSES = (
    (0, 0, 8, 8),
    (4, 0, 8, 8),
    (0, 4, 4, 8),
    (2, 0, 4, 4),
    (0, 2, 2, 4),
    (1, 0, 2, 2),
    (0, 1, 1, 2),
)
_MAX_PNG_UNCOMPRESSED_BYTES = 64 * 1024 * 1024


def _validate_png_idat(
    idat_payload: bytes,
    *,
    width: int,
    height: int,
    bit_depth: int,
    channels: int,
    interlace: int,
) -> bool:
    if not idat_payload:
        return False
    row_specs: list[tuple[int, int]] = []
    if interlace == 0:
        row_bytes = (width * channels * bit_depth + 7) // 8
        row_specs.append((height, 1 + row_bytes))
    else:
        for x0, y0, dx, dy in _PNG_ADAM7_PASSES:
            pw = (width - x0 + dx - 1) // dx if width > x0 else 0
            ph = (height - y0 + dy - 1) // dy if height > y0 else 0
            if pw > 0 and ph > 0:
                row_specs.append((ph, 1 + (pw * channels * bit_depth + 7) // 8))
    expected_total = sum(rows * stride for rows, stride in row_specs)
    if expected_total <= 0 or expected_total > _MAX_PNG_UNCOMPRESSED_BYTES:
        return False
    try:
        decompressor = zlib.decompressobj()
        expanded = decompressor.decompress(idat_payload, expected_total + 1)
        if len(expanded) > expected_total or decompressor.unconsumed_tail:
            return False
        tail = decompressor.flush()
        raw = expanded + tail
    except zlib.error:
        return False
    if not decompressor.eof or decompressor.unused_data or len(raw) != expected_total:
        return False
    offset = 0
    for rows, stride in row_specs:
        for _ in range(rows):
            if raw[offset] > 4:
                return False
            offset += stride
    return True


def _validate_png_layout_chunk(kind: bytes, payload: bytes) -> bool:
    n = len(payload)
    if kind == b"PLTE":
        return 0 < n <= 768 and n % 3 == 0
    if kind == b"tRNS":
        return 0 < n <= 256
    if kind == b"gAMA":
        return n == 4
    if kind == b"cHRM":
        return n == 32
    if kind == b"sRGB":
        return n == 1 and payload[0] <= 3
    if kind == b"bKGD":
        return n in (1, 2, 6)
    if kind == b"pHYs":
        return n == 9 and payload[8] in (0, 1)
    if kind == b"sBIT":
        return 1 <= n <= 4
    if kind == b"hIST":
        return 0 < n <= 512 and n % 2 == 0
    if kind == b"tIME":
        return n == 7
    if kind == b"acTL":
        return n == 8
    if kind == b"fcTL":
        return n == 26
    if kind == b"fdAT":
        return n >= 4 and _bounded_zlib_decompress(payload[4:]) is not None
    return False


_PNG_LAYOUT_CHUNKS = frozenset({
    b"PLTE", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"bKGD",
    b"pHYs", b"sBIT", b"hIST", b"tIME", b"acTL", b"fcTL", b"fdAT",
})


def _extract_png_metadata(data: bytes) -> tuple[bool, bytes]:
    if len(data) < 33 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return False, b""
    pos = 8
    parts: list[bytes] = []
    total = 0
    ihdr: tuple[int, int, int, int, int] | None = None
    has_plte = False
    idat_buf = bytearray()
    idat_started = False
    idat_ended = False

    def add_meta(chunk: bytes) -> bool:
        nonlocal total
        if not chunk:
            return True
        total += len(chunk)
        if total > MAX_DERIVED_SCAN_BYTES:
            return False
        parts.append(chunk)
        return True

    for chunk_index in range(_MAX_IMAGE_CHUNKS):
        if pos + 12 > len(data):
            return False, b""
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        kind = data[pos + 4 : pos + 8]
        end = pos + 8 + length
        if end + 4 > len(data):
            return False, b""
        payload = data[pos + 8 : end]
        crc = struct.unpack(">I", data[end : end + 4])[0]
        if (zlib.crc32(kind + payload) & 0xFFFFFFFF) != crc:
            return False, b""
        pos = end + 4
        if chunk_index == 0:
            if kind != b"IHDR" or length != 13:
                return False, b""
            width, height, bit_depth, color_type, compression, flt, interlace = struct.unpack(
                ">IIBBBBB", payload
            )
            spec = _PNG_COLOR_TYPE_SPEC.get(color_type)
            if (
                spec is None
                or bit_depth not in spec[1]
                or width == 0
                or height == 0
                or width > 65536
                or height > 65536
                or compression != 0
                or flt != 0
                or interlace not in (0, 1)
            ):
                return False, b""
            ihdr = (width, height, bit_depth, spec[0], interlace)
            color_is_indexed = color_type == 3
            continue
        if kind == b"IHDR":
            return False, b""
        if kind == b"IDAT":
            if idat_ended:
                return False, b""
            idat_started = True
            idat_buf.extend(payload)
            if len(idat_buf) > MAX_DERIVED_SCAN_BYTES:
                return False, b""
            continue
        if idat_started:
            idat_ended = True
        if kind == b"IEND":
            if length != 0 or ihdr is None:
                return False, b""
            if color_is_indexed and not has_plte:
                return False, b""
            width, height, bit_depth, channels, interlace = ihdr
            if not _validate_png_idat(
                bytes(idat_buf),
                width=width,
                height=height,
                bit_depth=bit_depth,
                channels=channels,
                interlace=interlace,
            ):
                return False, b""
            if pos < len(data) and not add_meta(data[pos:]):
                return False, b""
            return True, b"\n".join(parts)
        if kind == b"sPLT":
            sep = payload.find(b"\x00")
            if sep < 0 or sep + 2 > len(payload):
                return False, b""
            sample_depth = payload[sep + 1]
            if sample_depth not in (8, 16):
                return False, b""
            entry_width = 6 if sample_depth == 8 else 10
            if (len(payload) - sep - 2) % entry_width != 0:
                return False, b""
            if not add_meta(payload[:sep]):
                return False, b""
            continue
        if kind in _PNG_LAYOUT_CHUNKS:
            if not _validate_png_layout_chunk(kind, payload):
                return False, b""
            if kind == b"PLTE":
                has_plte = True
            continue
        if kind == b"zTXt":
            sep = payload.find(b"\x00")
            if sep < 0 or sep + 2 > len(payload) or payload[sep + 1] != 0:
                return False, b""
            expanded = _bounded_zlib_decompress(payload[sep + 2 :])
            if expanded is None:
                return False, b""
            if not add_meta(payload[:sep] + b":" + expanded):
                return False, b""
        elif kind == b"iTXt":
            sep = payload.find(b"\x00")
            if sep < 0 or sep + 3 > len(payload):
                return False, b""
            keyword = payload[:sep]
            comp_flag = payload[sep + 1]
            comp_method = payload[sep + 2]
            rest = payload[sep + 3 :]
            lang_sep = rest.find(b"\x00")
            if lang_sep < 0:
                return False, b""
            lang = rest[:lang_sep]
            rest2 = rest[lang_sep + 1 :]
            trans_sep = rest2.find(b"\x00")
            if trans_sep < 0:
                return False, b""
            trans = rest2[:trans_sep]
            body = rest2[trans_sep + 1 :]
            if comp_flag == 1:
                if comp_method != 0:
                    return False, b""
                expanded = _bounded_zlib_decompress(body)
                if expanded is None:
                    return False, b""
                body = expanded
            elif comp_flag != 0:
                return False, b""
            if not add_meta(b":".join((keyword, lang, trans, body))):
                return False, b""
        else:
            if not add_meta(payload):
                return False, b""
    return False, b""


_JPEG_SOF_MARKERS = frozenset({
    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
})
_JPEG_TABLE_MARKERS = frozenset({0xDB, 0xC4, 0xDD, 0xDC, 0xCC})


def _extract_jpeg_metadata(data: bytes) -> tuple[bool, bytes]:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return False, b""
    pos = 2
    parts: list[bytes] = []
    total = 0
    has_sof = False
    has_sos = False

    def add_meta(chunk: bytes) -> bool:
        nonlocal total
        if not chunk:
            return True
        total += len(chunk)
        if total > MAX_DERIVED_SCAN_BYTES:
            return False
        parts.append(chunk)
        return True

    for _ in range(_MAX_IMAGE_CHUNKS):
        if pos >= len(data) or data[pos] != 0xFF:
            return False, b""
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        if pos >= len(data):
            return False, b""
        marker = data[pos]
        pos += 1
        if marker == 0xD9:
            if not (has_sof and has_sos):
                return False, b""
            if pos < len(data) and not add_meta(data[pos:]):
                return False, b""
            return True, b"\n".join(parts)
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > len(data):
            return False, b""
        seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > len(data):
            return False, b""
        payload = data[pos + 2 : pos + seg_len]
        pos += seg_len
        if marker in _JPEG_SOF_MARKERS:
            if len(payload) < 6:
                return False, b""
            _prec, height, width, components = struct.unpack(">BHHB", payload[:6])
            if height == 0 or width == 0 or components not in (1, 3, 4) or len(payload) != 6 + 3 * components:
                return False, b""
            has_sof = True
        elif marker == 0xFE or 0xE0 <= marker <= 0xEF:
            if not add_meta(payload):
                return False, b""
        elif marker == 0xDA:
            if not has_sof or len(payload) < 6:
                return False, b""
            ns = payload[0]
            if not (1 <= ns <= 4) or len(payload) != 4 + 2 * ns:
                return False, b""
            scan_start = pos
            while pos < len(data):
                idx = data.find(b"\xff", pos)
                if idx < 0 or idx + 1 >= len(data):
                    return False, b""
                nxt = data[idx + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
                    pos = idx + 2
                elif nxt == 0xFF:
                    pos = idx + 1
                else:
                    pos = idx
                    break
            else:
                return False, b""
            if pos <= scan_start:
                return False, b""
            has_sos = True
        elif marker in _JPEG_TABLE_MARKERS:
            if marker in (0xDD, 0xDC) and len(payload) != 2:
                return False, b""
            if marker == 0xDB:
                p = 0
                if not payload:
                    return False, b""
                while p < len(payload):
                    pq, tq = payload[p] >> 4, payload[p] & 0x0F
                    if pq not in (0, 1) or tq > 3:
                        return False, b""
                    p += 1 + (64 if pq == 0 else 128)
                if p != len(payload):
                    return False, b""
            elif marker == 0xC4:
                p = 0
                if not payload:
                    return False, b""
                while p < len(payload):
                    if p + 17 > len(payload):
                        return False, b""
                    tc, th = payload[p] >> 4, payload[p] & 0x0F
                    if tc not in (0, 1) or th > 3:
                        return False, b""
                    count_sum = sum(payload[p + 1 : p + 17])
                    if count_sum > 256:
                        return False, b""
                    p += 17 + count_sum
                if p != len(payload):
                    return False, b""
            elif marker == 0xCC and (len(payload) % 2 != 0 or len(payload) > 32):
                return False, b""
        else:
            if not add_meta(payload):
                return False, b""
    return False, b""


def _valid_webp_vp8(payload: bytes) -> bool:
    if len(payload) < 10 or (payload[0] & 1) != 0 or payload[3:6] != b"\x9d\x01\x2a":
        return False
    width = struct.unpack("<H", payload[6:8])[0] & 0x3FFF
    height = struct.unpack("<H", payload[8:10])[0] & 0x3FFF
    return width > 0 and height > 0


def _valid_webp_vp8l(payload: bytes) -> bool:
    return len(payload) >= 5 and payload[0] == 0x2F and (payload[4] >> 5) == 0


def _validate_webp_anmf(payload: bytes) -> bool:
    if len(payload) < 24:
        return False
    pos = 16
    has_frame = False
    for _ in range(_MAX_IMAGE_CHUNKS):
        if pos == len(payload):
            return has_frame
        if pos + 8 > len(payload):
            return False
        fourcc = payload[pos : pos + 4]
        chunk_len = struct.unpack("<I", payload[pos + 4 : pos + 8])[0]
        end = pos + 8 + chunk_len
        if end > len(payload):
            return False
        sub = payload[pos + 8 : end]
        pos = end + (chunk_len & 1)
        if pos > len(payload):
            return False
        if fourcc == b"VP8 ":
            if not _valid_webp_vp8(sub):
                return False
            has_frame = True
        elif fourcc == b"VP8L":
            if not _valid_webp_vp8l(sub):
                return False
            has_frame = True
        elif fourcc == b"ALPH":
            if not sub:
                return False
        else:
            return False
    return False


def _extract_webp_metadata(data: bytes) -> tuple[bool, bytes]:
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return False, b""
    riff_size = struct.unpack("<I", data[4:8])[0]
    declared_end = 8 + riff_size
    if declared_end < 12 or declared_end > len(data):
        return False, b""
    pos = 12
    parts: list[bytes] = []
    total = 0
    has_frame = False

    def add_meta(chunk: bytes) -> bool:
        nonlocal total
        if not chunk:
            return True
        total += len(chunk)
        if total > MAX_DERIVED_SCAN_BYTES:
            return False
        parts.append(chunk)
        return True

    for _ in range(_MAX_IMAGE_CHUNKS):
        if pos == declared_end:
            if not has_frame:
                return False, b""
            if declared_end < len(data) and not add_meta(data[declared_end:]):
                return False, b""
            return True, b"\n".join(parts)
        if pos + 8 > declared_end:
            return False, b""
        fourcc = data[pos : pos + 4]
        chunk_len = struct.unpack("<I", data[pos + 4 : pos + 8])[0]
        end = pos + 8 + chunk_len
        if end > declared_end:
            return False, b""
        payload = data[pos + 8 : end]
        pos = end + (chunk_len & 1)
        if pos > declared_end:
            return False, b""
        if fourcc == b"VP8 ":
            if not _valid_webp_vp8(payload):
                return False, b""
            has_frame = True
        elif fourcc == b"VP8L":
            if not _valid_webp_vp8l(payload):
                return False, b""
            has_frame = True
        elif fourcc == b"VP8X":
            if len(payload) != 10:
                return False, b""
        elif fourcc == b"ANIM":
            if len(payload) != 6:
                return False, b""
        elif fourcc == b"ALPH":
            if not payload:
                return False, b""
        elif fourcc == b"ANMF":
            if not _validate_webp_anmf(payload):
                return False, b""
            has_frame = True
        elif not add_meta(payload):
            return False, b""
    return False, b""


def _scan_exiftool_metadata(
    data: bytes,
    *,
    name: str,
    location: str,
    deny: tuple[bytes, ...],
) -> list[Finding]:
    exiftool = shutil.which("exiftool")
    if exiftool is None:
        return []
    try:
        with tempfile.NamedTemporaryFile(
            prefix="exculpata-publication-",
            suffix=Path(name).suffix.casefold(),
        ) as handle:
            handle.write(data)
            handle.flush()
            result = subprocess.run(
                [exiftool, "-j", "-b", handle.name],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=30,
            )
    except (OSError, subprocess.TimeoutExpired):
        return [Finding(location, "media-inspection-failed")]
    if result.returncode != 0 or len(result.stdout) > MAX_DERIVED_SCAN_BYTES:
        return [Finding(location, "media-inspection-failed")]
    try:
        parsed = json.loads(result.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return [Finding(location, "media-inspection-failed")]
    if not isinstance(parsed, list):
        return [Finding(location, "media-inspection-failed")]
    cleaned = []
    for entry in parsed:
        if isinstance(entry, dict):
            cleaned.append({
                key: value for key, value in entry.items()
                if key not in {"SourceFile", "Directory", "FileName"}
            })
        else:
            cleaned.append(entry)
    return _scan_bytes(
        json.dumps(cleaned, ensure_ascii=False).encode("utf-8", errors="replace"),
        location=f"{location}#image-metadata",
        deny=deny,
    )


def _scan_image_media(
    data: bytes,
    *,
    name: str,
    location: str,
    deny: tuple[bytes, ...],
) -> tuple[bool, list[Finding]]:
    suffix = Path(name).suffix.casefold()
    extractors = {
        ".gif": _extract_gif_metadata,
        ".png": _extract_png_metadata,
        ".jpg": _extract_jpeg_metadata,
        ".jpeg": _extract_jpeg_metadata,
        ".webp": _extract_webp_metadata,
    }
    extractor = extractors.get(suffix)
    if extractor is None:
        return False, [Finding(location, "media-inspection-failed")]
    valid, meta_bytes = extractor(data)
    if not valid:
        return False, [Finding(location, "media-inspection-failed")]
    findings: list[Finding] = []
    if meta_bytes:
        findings.extend(
            _scan_bytes(
                meta_bytes,
                location=f"{location}#image-metadata",
                deny=deny,
            )
        )
    findings.extend(
        _scan_exiftool_metadata(data, name=name, location=location, deny=deny)
    )
    return True, findings


# One- or two-character local parts plus a four-character domain are six or
# seven bytes. Only an exact reviewed media blob may ignore that collision.
_SHORT_REVIEWED_EMAIL_COLLISION_BYTES = 8


def _without_short_email_collisions(data: bytes) -> bytes:
    masked = bytearray(data)
    changed = False
    for match in EMAIL.finditer(data):
        if match.end() - match.start() >= _SHORT_REVIEWED_EMAIL_COLLISION_BYTES:
            continue
        at = data.find(b"@", match.start(), match.end())
        if at < 0:
            continue
        masked[at] = 0
        changed = True
    return bytes(masked) if changed else data


def _scan_content(
    data: bytes,
    *,
    name: str,
    location: str,
    deny: tuple[bytes, ...],
    allowed_deny_literals: tuple[bytes, ...] = (),
    reviewed_media_digests: tuple[str, ...] = (),
) -> list[Finding]:
    suffix = Path(name).suffix.casefold()
    if suffix in IMAGE_MEDIA_SUFFIXES:
        valid_image, image_findings = _scan_image_media(
            data, name=name, location=location, deny=deny
        )
        if valid_image:
            lowered = data.lower()
            pem_rules = sorted({rule for rule, marker in PEM_MARKERS if marker.lower() in lowered})
            findings = [Finding(location, rule) for rule in pem_rules] + image_findings
        else:
            findings = image_findings + _scan_bytes(
                data,
                location=location,
                deny=deny,
                allowed_deny_literals=allowed_deny_literals,
            )
        if zipfile.is_zipfile(io.BytesIO(data)):
            findings.extend(_scan_archive(data, location=location, deny=deny))
        return findings
    # Only a manually reviewed, exact media blob may adjudicate accidental
    # three-byte deny terms and sub-8-byte email-shaped runs in its raw bytes.
    # Longer matches, other files, and decoded metadata retain every check.
    raw_deny = deny
    scanned = data
    if (suffix in MEDIA_SUFFIXES
            and hashlib.sha256(data).hexdigest() in reviewed_media_digests):
        raw_deny = tuple(term for term in deny if len(term) != 3)
        scanned = _without_short_email_collisions(data)
    findings = _scan_bytes(
        scanned,
        location=location,
        deny=raw_deny,
        allowed_deny_literals=allowed_deny_literals,
    )
    if suffix == ".pdf":
        findings.extend(_scan_pdf(data, location=location, deny=deny))
    elif zipfile.is_zipfile(io.BytesIO(data)):
        findings.extend(_scan_archive(data, location=location, deny=deny))
    elif suffix in MEDIA_SUFFIXES:
        findings.extend(
            _scan_media(data, name=name, location=location, deny=deny)
        )
    return findings


def scan_tree(
    root: Path,
    deny: tuple[bytes, ...],
    *,
    public_clone_urls: tuple[bytes, ...] = (),
    reviewed_media_digests: tuple[str, ...] = (),
    wording_gate: tuple[object, object] | None = None,
) -> list[Finding]:
    findings: list[Finding] = []
    for index, path in enumerate(_candidate_files(root), start=1):
        relative = path.relative_to(root).as_posix()
        name_findings = _scan_bytes(
            relative.encode("utf-8", errors="surrogateescape"),
            location=f"tree-entry[{index}]-name",
            deny=deny,
        )
        findings.extend(name_findings)
        location = relative if not name_findings else f"tree-entry[{index}]"
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            findings.append(Finding(location, "symbolic-link"))
            continue
        if not stat.S_ISREG(metadata.st_mode):
            findings.append(Finding(location, "non-regular-file"))
            continue
        if path.name in FORBIDDEN_NAMES or path.suffix.casefold() in FORBIDDEN_SUFFIXES:
            findings.append(Finding(location, "runtime-or-credential-file"))
            continue
        if metadata.st_size > 25 * 1024 * 1024:
            findings.append(Finding(location, "unexpected-large-file"))
            continue
        try:
            data = path.read_bytes()
        except OSError:
            findings.append(Finding(location, "unreadable-file"))
            continue
        findings.extend(
            _scan_content(
                data,
                name=relative,
                location=location,
                deny=deny,
                allowed_deny_literals=(
                    public_clone_urls if relative == "README.md" else ()
                ),
                reviewed_media_digests=reviewed_media_digests,
            )
        )
        if wording_gate is not None:
            wording_module, wording_rules = wording_gate
            if (
                path.suffix.casefold() not in wording_module.BINARY_SUFFIXES
                and not wording_module.is_binary_bytes(data)
            ):
                findings.extend(
                    Finding(item.location, item.rule)
                    for item in wording_module.scan_text(
                        data.decode("utf-8", errors="ignore"),
                        location=location,
                        rules=wording_rules,
                    )
                )
    return findings


def scan_history(
    root: Path,
    deny: tuple[bytes, ...],
    *,
    public_clone_urls: tuple[bytes, ...] = (),
    public_git_identities: tuple[tuple[bytes, bytes], ...] = (),
    baseline_public_git_identities: tuple[tuple[str, bytes, bytes], ...] = (),
    reviewed_media_digests: tuple[str, ...] = (),
    public_merge_commits: tuple[str, ...] = (),
) -> list[Finding]:
    if not (root / ".git").exists():
        return [Finding(".git", "git-history-unavailable")]
    check = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=root,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if check.returncode != 0:
        return []
    revisions = subprocess.run(
        ["git", "rev-list", "--all"],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if revisions.returncode != 0:
        return [Finding("git-history", "history-scan-failed")]
    findings: list[Finding] = []
    revision_ids = {
        raw.decode("ascii", errors="strict")
        for raw in revisions.stdout.splitlines()
    }
    baseline_identities: dict[str, set[tuple[bytes, bytes]]] = {}
    for boundary, name, email in baseline_public_git_identities:
        if boundary not in revision_ids:
            findings.append(Finding("git-metadata", "history-scan-failed"))
            continue
        if hashlib.sha256(name + b"\0" + email).hexdigest() in REVIEWED_COMMIT_EMAIL_IDENTITIES.get(boundary, ()):
            # A reviewed personal address is accepted at this commit only.
            # Unlike legacy no-reply baselines, it never covers ancestors.
            baseline_identities.setdefault(boundary, set()).add((name, email))
            continue
        baseline = subprocess.run(
            ["git", "rev-list", boundary],
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if baseline.returncode != 0:
            findings.append(Finding("git-metadata", "history-scan-failed"))
            continue
        for raw_commit in baseline.stdout.splitlines():
            commit = raw_commit.decode("ascii", errors="strict")
            baseline_identities.setdefault(commit, set()).add((name, email))
    scanned: set[tuple[str, str]] = set()
    for raw_commit in revisions.stdout.splitlines():
        commit = raw_commit.decode("ascii", errors="strict")
        tree = subprocess.run(
            ["git", "ls-tree", "-r", "-z", "--long", commit],
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if tree.returncode != 0:
            findings.append(Finding(f"git:{commit[:12]}", "history-scan-failed"))
            continue
        for index, entry in enumerate(tree.stdout.split(b"\0"), start=1):
            if not entry:
                continue
            try:
                metadata, raw_name = entry.split(b"\t", 1)
                mode, kind, raw_oid, raw_size = metadata.split(b" ", 3)
                name = raw_name.decode("utf-8", errors="surrogateescape")
                oid = raw_oid.decode("ascii")
                size = int(raw_size)
            except (ValueError, UnicodeError):
                findings.append(Finding(f"git:{commit[:12]}", "history-scan-failed"))
                continue
            name_findings = _scan_bytes(
                raw_name,
                location=f"git:{commit[:12]}:entry[{index}]-name",
                deny=deny,
            )
            findings.extend(name_findings)
            location = (
                f"git:{commit[:12]}:{name}"
                if not name_findings
                else f"git:{commit[:12]}:entry[{index}]"
            )
            if mode == b"120000":
                findings.append(Finding(location, "symbolic-link"))
                continue
            if kind != b"blob":
                findings.append(Finding(location, "non-regular-file"))
                continue
            path = Path(name)
            if path.name in FORBIDDEN_NAMES or path.suffix.casefold() in FORBIDDEN_SUFFIXES:
                findings.append(Finding(location, "runtime-or-credential-file"))
                continue
            if size > 25 * 1024 * 1024:
                findings.append(Finding(location, "unexpected-large-file"))
                continue
            identity = (oid, name)
            if identity in scanned:
                continue
            scanned.add(identity)
            blob = subprocess.run(
                ["git", "cat-file", "blob", oid],
                cwd=root,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            if blob.returncode != 0:
                findings.append(Finding(location, "history-scan-failed"))
                continue
            findings.extend(
                _scan_content(
                    blob.stdout,
                    name=name,
                    location=location,
                    deny=deny,
                    allowed_deny_literals=(
                        public_clone_urls if name == "README.md" else ()
                    ),
                    reviewed_media_digests=reviewed_media_digests,
                )
            )
    for commit in sorted(revision_ids):
        metadata = subprocess.run(
            [
                "git",
                "show",
                "-s",
                "--format=%an%x00%ae%x00%cn%x00%ce%x00%B%x00%(trailers:unfold=false)",
                commit,
            ],
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        parts = metadata.stdout.split(b"\0", 4)
        if metadata.returncode != 0 or len(parts) != 5:
            findings.append(Finding("git-metadata", "history-scan-failed"))
            continue
        author_name, author_email, committer_name, committer_email, message_block = parts
        message, separator, trailers = message_block.rpartition(b"\0")
        if not separator:
            findings.append(Finding("git-metadata", "history-scan-failed"))
            continue
        allowed_identities = set(public_git_identities)
        allowed_identities.update(baseline_identities.get(commit, set()))
        for name, email in (
            (author_name, author_email),
            (committer_name, committer_email),
        ):
            identity_findings = _scan_bytes(
                name + b"\0" + email,
                location="git-metadata",
                deny=deny,
                attribution_email_spans=((len(name) + 1, len(name) + 1 + len(email)),),
                allowed_deny_literals=(
                    (name, email) if (name, email) in allowed_identities else ()
                ),
            )
            identity_digest = _identity_digest(name, email)
            if identity_digest in REVIEWED_COMMIT_EMAIL_IDENTITIES.get(commit, ()):
                # Retain only the already reviewed exact historical attribution.
                # This cannot admit the address on any newly created commit.
                identity_findings = [
                    item for item in identity_findings
                    if item.rule != "maintainer-email-address"
                ]
            findings.extend(identity_findings)
        allowed_spans = []
        if commit in public_merge_commits:
            for name, email in public_git_identities:
                pattern = rb"\AMerge pull request #[1-9][0-9]* from (" + re.escape(name) + rb")/"
                match = re.match(pattern, message)
                if match:
                    allowed_spans.append(match.span(1))
                # GitHub squash merges can retain an explicit co-author trailer.
                # Only the reviewed no-reply identity on this exact commit is
                # eligible, and neither surrounding text nor other names pass.
                trailer = (rb"(?m)^Co-authored-by: (" + re.escape(name)
                           + rb" <" + re.escape(email) + rb">)$")
                allowed_spans.extend(match.span(1) for match in re.finditer(trailer, message))
        # Scan generic rules against the original bytes. Only deny matches wholly
        # inside the exact reviewed attribution username may be adjudicated.
        findings.extend(_scan_bytes(
            message, location="git-metadata", deny=(),
            attribution_email_spans=_trailer_address_spans(message, trailers),
        ))
        lowered = message.lower()
        for term in deny:
            offset = 0
            while term and (start := lowered.find(term.lower(), offset)) >= 0:
                end = start + len(term)
                if not any(left <= start and end <= right for left, right in allowed_spans):
                    findings.append(Finding("git-metadata", "operator-deny-term"))
                    break
                offset = start + 1
    refs = subprocess.run(
        ["git", "for-each-ref", "--format=%(refname)%00%(objectname)", "refs/heads", "refs/tags"],
        cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if refs.returncode != 0:
        findings.append(Finding("git-refs", "history-scan-failed"))
        return findings
    inspected_tags: set[bytes] = set()
    for ref in refs.stdout.splitlines():
        name, oid = ref.split(b"\0", 1)
        findings.extend(_scan_bytes(name, location="git-refs", deny=deny))
        if not name.startswith(b"refs/tags/"):
            continue
        for _ in range(10_000):
            if oid in inspected_tags:
                break
            inspected_tags.add(oid)
            kind = subprocess.run(["git", "cat-file", "-t", oid], cwd=root,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if kind.returncode:
                findings.append(Finding("git-refs", "history-scan-failed"))
                break
            if kind.stdout.strip() == b"commit":
                break
            if kind.stdout.strip() != b"tag":
                findings.append(Finding("git-refs", "unsupported-tag-target"))
                break
            tag = subprocess.run(["git", "cat-file", "tag", oid], cwd=root,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if tag.returncode:
                findings.append(Finding("git-refs", "history-scan-failed"))
                break
            target = re.match(rb"object ([0-9a-f]{40}|[0-9a-f]{64})\ntype (?:commit|tag|tree|blob)\n", tag.stdout)
            if not target:
                findings.append(Finding("git-refs", "history-scan-failed"))
                break
            findings.extend(_scan_bytes(tag.stdout[target.end():], location="git-refs", deny=deny))
            oid = target.group(1)
        else:
            findings.append(Finding("git-refs", "history-scan-failed"))
    return findings


def _deny_terms(path: Path | None) -> tuple[bytes, ...]:
    if path is None:
        return ()
    metadata = path.lstat()
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise RuntimeError("deny-term file is unsafe")
    result = []
    for raw in path.read_bytes().splitlines():
        value = raw.strip()
        if value and not value.startswith(b"#"):
            if len(value) < 3 or len(value) > 512:
                raise RuntimeError("deny-term file contains an invalid entry")
            result.append(value)
    return tuple(result)


def _ascii_value(value: str, *, label: str, maximum: int) -> bytes:
    if (
        not value
        or len(value) > maximum
        or any(character in value for character in "\r\n\0")
    ):
        raise RuntimeError(f"{label} is invalid")
    try:
        return value.encode("ascii")
    except UnicodeEncodeError as exc:
        raise RuntimeError(f"{label} must be ASCII") from exc


def _public_clone_urls(values: Iterable[str]) -> tuple[bytes, ...]:
    result: list[bytes] = []
    for value in values:
        if PUBLIC_GITHUB_CLONE_URL.fullmatch(value) is None:
            raise RuntimeError(
                "public clone URL must be an exact GitHub SSH or HTTPS clone URL"
            )
        result.append(value.encode("ascii"))
    return tuple(result)


def _public_identity(name: str, email: str, *, current: bool) -> tuple[bytes, bytes]:
    encoded_name = _ascii_value(name, label="Public Git identity name", maximum=100)
    encoded_email = _ascii_value(email, label="Public Git identity email", maximum=254)
    matched = GITHUB_NOREPLY_IDENTITY.fullmatch(email)
    if matched is None:
        raise RuntimeError(
            "public Git identity must use a verified GitHub no-reply address"
        )
    if current and name != matched.group("username"):
        raise RuntimeError(
            "current public Git identity name must match its GitHub username"
        )
    return encoded_name, encoded_email


def _public_git_identities(
    values: Iterable[tuple[str, str]],
) -> tuple[tuple[bytes, bytes], ...]:
    return tuple(_public_identity(name, email, current=True) for name, email in values)


def _baseline_public_git_identities(
    values: Iterable[tuple[str, str, str]],
) -> tuple[tuple[str, bytes, bytes], ...]:
    result: list[tuple[str, bytes, bytes]] = []
    for boundary, name, email in values:
        if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", boundary) is None:
            raise RuntimeError("public baseline boundary must be an exact commit SHA")
        encoded_name = _ascii_value(name, label="Public Git identity name", maximum=100)
        encoded_email = _ascii_value(email, label="Public Git identity email", maximum=254)
        digest = hashlib.sha256(encoded_name + b"\0" + encoded_email).hexdigest()
        if digest not in REVIEWED_COMMIT_EMAIL_IDENTITIES.get(boundary, ()):
            encoded_name, encoded_email = _public_identity(name, email, current=False)
        result.append((boundary, encoded_name, encoded_email))
    return tuple(result)


def _legacy_product_name_findings(root: Path) -> list[Finding]:
    """Working tree only. History still contains the previous product name."""
    checker = Path(__file__).with_name("legacy_name_check.py")
    if not checker.is_file():
        return []
    import importlib.util

    spec = importlib.util.spec_from_file_location("_legacy_name_check", checker)
    if spec is None or spec.loader is None:
        return []
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return [Finding(str(item.location), "legacy-product-name") for item in module.findings(root)]


def _load_wording_gate(
    wording_list: Path | None = None,
) -> tuple[tuple[object, object] | None, Finding | None]:
    """Load the required wording checker and hashed wording list, failing closed if unavailable."""
    checker = Path(__file__).with_name("publication_wording_check.py")
    try:
        metadata = checker.lstat()
    except OSError:
        return None, Finding("publication-wording-gate", "wording-gate-unavailable")
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        return None, Finding("publication-wording-gate", "wording-gate-unavailable")
    import importlib.util

    spec = importlib.util.spec_from_file_location("_publication_wording_check", checker)
    if spec is None or spec.loader is None:
        return None, Finding("publication-wording-gate", "wording-gate-unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        return None, Finding("publication-wording-gate", "wording-gate-unavailable")
    list_path = (
        wording_list.expanduser()
        if wording_list is not None
        else Path(__file__).with_name(module.WORDING_LIST_FILENAME)
    )
    try:
        rules = module.load_wording_rules(list_path)
    except (OSError, RuntimeError):
        return None, Finding("publication-wording-gate", "wording-gate-unavailable")
    return (module, rules), None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--deny-file", type=Path)
    parser.add_argument("--wording-list", type=Path)
    parser.add_argument("--wording-commit-range")
    parser.add_argument("--allow-public-clone-url", action="append", default=[])
    parser.add_argument(
        "--allow-public-git-identity",
        action="append",
        nargs=2,
        default=[],
        metavar=("NAME", "EMAIL"),
    )
    parser.add_argument(
        "--allow-public-baseline-git-identity",
        action="append",
        nargs=3,
        default=[],
        metavar=("COMMIT", "NAME", "EMAIL"),
    )
    parser.add_argument("--skip-history", action="store_true")
    parser.add_argument("--allow-reviewed-media-digest", action="append", default=[])
    parser.add_argument("--media-allowlist", type=Path)
    parser.add_argument("--allow-public-merge-commit", action="append", default=[])
    args = parser.parse_args()
    root = args.root.expanduser().resolve(strict=True)
    deny = _deny_terms(args.deny_file.expanduser()) if args.deny_file else ()
    clone_urls = _public_clone_urls(args.allow_public_clone_url)
    identities = _public_git_identities(args.allow_public_git_identity)
    baseline_identities = _baseline_public_git_identities(
        args.allow_public_baseline_git_identity
    )
    if args.media_allowlist is not None:
        allowlist_digests = load_media_allowlist(args.media_allowlist.expanduser())
    else:
        bundled_allowlist = Path(__file__).with_name(MEDIA_ALLOWLIST_FILENAME)
        allowlist_digests = load_media_allowlist(bundled_allowlist) if bundled_allowlist.exists() else ()
    media_digests = tuple({
        digest: None
        for digest in (*REVIEWED_MEDIA_DIGESTS, *allowlist_digests, *args.allow_reviewed_media_digest)
    })
    merge_commits = tuple(args.allow_public_merge_commit)
    if any(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value) is None for value in merge_commits):
        raise RuntimeError("Public merge must be an exact commit")
    if any(re.fullmatch(r"[0-9a-f]{64}", value) is None for value in media_digests):
        raise RuntimeError("Reviewed media digest must be an exact SHA-256")
    wording_gate, wording_error = _load_wording_gate(args.wording_list)
    findings = scan_tree(
        root,
        deny,
        public_clone_urls=clone_urls,
        reviewed_media_digests=media_digests,
        wording_gate=wording_gate,
    )
    findings.extend(_legacy_product_name_findings(root))
    if wording_error is not None:
        findings.append(wording_error)
    elif wording_gate is not None and (not args.skip_history or args.wording_commit_range):
        wording_module, wording_rules = wording_gate
        findings.extend(
            Finding(item.location, item.rule)
            for item in wording_module.scan_commit_messages(
                root, rules=wording_rules, commit_range=args.wording_commit_range
            )
        )
    if not args.skip_history:
        findings.extend(
            scan_history(
                root,
                deny,
                public_clone_urls=clone_urls,
                public_git_identities=identities,
                baseline_public_git_identities=baseline_identities,
                reviewed_media_digests=media_digests,
                public_merge_commits=merge_commits,
            )
        )
    unique = sorted(set(findings), key=lambda item: (item.location, item.rule))
    if unique:
        print("PUBLICATION GATE: BLOCKED", file=sys.stderr)
        for finding in unique:
            print(f"  {finding.rule}: {finding.location}", file=sys.stderr)
        print("No matched secret value was printed.", file=sys.stderr)
        return 1
    print("PUBLICATION GATE: CLEAN")
    if args.skip_history:
        print("Working tree passed generic residue checks; Git history was not scanned.")
    else:
        print("Tree and available Git history passed generic residue checks.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
