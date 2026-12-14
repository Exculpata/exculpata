"""Owner-only credentials, account formats and validated environment files."""
from __future__ import annotations

import json
import os
import re
import runpy
import secrets
import stat
from pathlib import Path
from typing import Mapping
from case_intelligence.legacy_names import (
    CURRENT_ENV_PREFIX, LEGACY_ENV_PREFIX, LEGACY_PRODUCT, name_value,
)
from case_intelligence.generator_config import generator_literal
from installer import PROJECT


def _write_env_values(path: Path, values: Mapping[str, object], heading: str) -> None:
    if path.exists():
        for key, value in values.items():
            _replace_env(path, key, str(value), add_missing_aliases=True)
    else:
        _private_write(path, _env_text(values, heading))


def _private_write(path: Path, value: str, *, replace: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if replace else os.O_EXCL)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        os.write(descriptor, value.encode("utf-8"))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    os.chmod(path, 0o600)


def _credential_source_available(source: Path | None, *, minimum_bytes: int = 1,
                                 maximum_bytes: int = 1024 * 1024, private: bool = False) -> bool:
    """Check credential-file metadata without opening or retaining its contents."""
    if source is None:
        return False
    try:
        source = source.expanduser()
        metadata = source.lstat()
        return (stat.S_ISREG(metadata.st_mode) and minimum_bytes <= metadata.st_size <= maximum_bytes
                and (not private or metadata.st_uid == os.geteuid() and stat.S_IMODE(metadata.st_mode) == 0o600)
                and os.access(source, os.R_OK))
    except OSError:
        return False


def _credential_source_content(source: Path | None, *, private: bool = False) -> bytes | None:
    """Read a bounded source without following its final link or reporting secrets."""
    if not _credential_source_available(source, private=private):
        return None
    try:
        descriptor = os.open(source.expanduser(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            before = os.fstat(descriptor)
            if (not stat.S_ISREG(before.st_mode) or before.st_size > 1024 * 1024
                    or private and (before.st_uid != os.geteuid() or stat.S_IMODE(before.st_mode) != 0o600)):
                return None
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                content = stream.read(1024 * 1024 + 1)
            after = os.fstat(descriptor)
            if len(content) > 1024 * 1024 or _read_identity(before) != _read_identity(after):
                return None
            return content
        finally:
            os.close(descriptor)
    except (OSError, ValueError):
        return None


def _oidc_secret_source_valid(source: Path | None, *, private: bool = False) -> bool:
    content = _credential_source_content(source, private=private)
    if content is None:
        return False
    try:
        # Match OidcSettings.from_env: UTF-8, trailing CR/LF only, then
        # character bounds and rejection of embedded CR/LF/NUL.
        secret = content.decode("utf-8").rstrip("\r\n")
        return 16 <= len(secret) <= 4096 and not any(value in secret for value in ("\x00", "\r", "\n"))
    except UnicodeDecodeError:
        return False


def _kerberos_proxy_source_valid(source: Path) -> bool:
    content = _credential_source_content(source, private=True)
    if content is None:
        return False
    try:
        return re.fullmatch(r"[A-Za-z0-9_-]{32,256}", content.decode("ascii").rstrip("\r\n")) is not None
    except UnicodeDecodeError:
        return False


def _read_identity(metadata: os.stat_result) -> tuple:
    return (metadata.st_dev, metadata.st_ino, metadata.st_mode, metadata.st_uid,
            metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns)


def _account_format() -> dict:
    """Load this reviewed launcher's stdlib validator without runtime imports."""
    return runpy.run_path(str(PROJECT / "src/case_intelligence/local_account_format.py"))


def _saved_account_status(path: Path, *, managed: bool) -> str:
    """Validate saved account bytes and private traversal without runtime imports."""
    if not path.is_absolute() or path.name != "local-accounts.json" or ".." in path.parts:
        return "invalid"
    directory = None
    try:
        directory = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        for component in (*path.parent.parts[1:], None):
            metadata = os.fstat(directory)
            mode = stat.S_IMODE(metadata.st_mode)
            final = component is None
            trusted_sticky = not final and metadata.st_uid == 0 and mode == 0o1777
            if (metadata.st_uid not in ({os.geteuid()} if final else {0, os.geteuid()})
                    or (mode & 0o022 and not trusted_sticky)
                    or (final and managed and mode != 0o700)):
                return "invalid"
            if not final:
                child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                os.close(directory)
                directory = child
        if managed:
            allowed = re.compile(r"^(?:local-accounts\.json|\.local-accounts\.json\.lock|\.local-accounts\.json-[0-9a-f]{32}\.tmp)$")
            for name in os.listdir(directory):
                if not allowed.fullmatch(name):
                    return "invalid"
                entry = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                try:
                    metadata = os.fstat(entry)
                    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid()
                            or stat.S_IMODE(metadata.st_mode) != 0o600):
                        return "invalid"
                finally:
                    os.close(entry)
        try:
            descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            return "missing"
        try:
            before = os.fstat(descriptor)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid()
                    or stat.S_IMODE(before.st_mode) != 0o600 or before.st_size > 1024 * 1024):
                return "invalid"
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                content = stream.read(1024 * 1024 + 1)
            if len(content) > 1024 * 1024 or _read_identity(before) != _read_identity(os.fstat(descriptor)):
                return "invalid"
            parser = _account_format()["parse_accounts"]
            version, _accounts = parser(json.loads(content.decode("utf-8")))
            return "valid" if not managed or version == 2 else "invalid"
        finally:
            os.close(descriptor)
    except (OSError, RuntimeError, ValueError):
        return "invalid"
    finally:
        if directory is not None:
            os.close(directory)


def _private_copy(source: Path, target: Path) -> None:
    metadata = source.lstat()
    if source.is_symlink() or not source.is_file() or metadata.st_size > 1024 * 1024:
        raise RuntimeError("source credential file is unavailable or unsafe")
    descriptor = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        content = os.read(descriptor, 1024 * 1024 + 1)
    finally:
        os.close(descriptor)
    if not content or len(content) > 1024 * 1024:
        raise RuntimeError("source credential file is empty or too large")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    output = os.open(
        target,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        os.write(output, content)
        os.fsync(output)
    finally:
        os.close(output)


def _secret(path: Path, size: int = 48) -> str:
    if path.exists():
        metadata = path.lstat()
        if (
            path.is_symlink()
            or not path.is_file()
            or (metadata.st_mode & 0o777) != 0o600
            or metadata.st_uid != os.geteuid()
            or not 16 <= metadata.st_size <= 16_384
        ):
            raise RuntimeError(f"existing secret file is unsafe: {path}")
        value = path.read_text(encoding="utf-8").strip()
        if not value or any(character in value for character in ("\x00", "\r", "\n")):
            raise RuntimeError(f"existing secret file is invalid: {path}")
        return value
    value = secrets.token_urlsafe(size)
    _private_write(path, value + "\n")
    return value


def _generator_literal(key, value):
    try:
        generator_literal(key, value)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc


def _env_text(values: Mapping[str, object], heading: str, *, aliases: bool = False) -> str:
    values = dict(values)
    if aliases:
        expanded = {}
        for key, value in values.items():
            if key.startswith((CURRENT_ENV_PREFIX, f"{LEGACY_ENV_PREFIX}")):
                suffix = str(key).removeprefix(f"{LEGACY_ENV_PREFIX}").removeprefix(CURRENT_ENV_PREFIX)
                preferred = values.get(name_value("environment", suffix=suffix))
                retained = values.get(f"{LEGACY_ENV_PREFIX}{suffix}")
                if preferred not in (None, "") and retained not in (None, "") and preferred != retained:
                    raise RuntimeError("current and legacy environment aliases have conflicting values")
                expanded[name_value("environment", suffix=suffix)] = values.get(f"{LEGACY_ENV_PREFIX}{suffix}", "") if preferred in (None, "") else preferred
            else:
                expanded[key] = value
        values = expanded
    product = "Exculpata" if heading.startswith("Exculpata") else f"{LEGACY_PRODUCT}"
    lines = []
    for key, value in values.items():
        if re.fullmatch(r"[A-Z][A-Z0-9_]*", key) is None:
            raise RuntimeError("generated environment key is invalid")
        _generator_literal(key, value)
        encoded = str(value)
        if any(character in encoded for character in ("\x00", "\r", "\n")):
            raise RuntimeError(f"generated environment value is invalid: {key}")
        lines.append(f"{key}={json.dumps(encoded)}")
    header = f"# {heading}\n# Generated by the {product} node provisioner.\n"
    return header + ("\n".join(lines) + "\n" if lines else "")


def _dotenv(path: Path, *, literal_keys: set[str] | None = None) -> dict[str, str]:
    """Read the supported single-line Compose subset without evaluating code.

    Interpolation is deliberately not performed. The egress selector requires
    literal auth/issuer values so Compose and the proxy cannot resolve different
    destinations. Diagnostics never include environment values.
    """
    values: dict[str, str] = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, encoded = line.partition("=")
        key = key.strip()
        error = f"invalid node environment line {number}; use single-line KEY=value literals (see docs/NETWORK_EGRESS.md)"
        if (
            not separator
            or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) is None
            or key in values
        ):
            raise RuntimeError(error)
        encoded = encoded.strip()
        if encoded.startswith(('"', "'")):
            quote = encoded[0]
            end = 1
            while end < len(encoded):
                if encoded[end] == "\\":
                    end += 2
                    continue
                if encoded[end] == quote:
                    break
                end += 1
            if end >= len(encoded) or (encoded[end + 1:].strip() and not encoded[end + 1:].strip().startswith("#")):
                raise RuntimeError(error)
            quoted = encoded[:end + 1]
            try:
                value = json.loads(quoted) if quote == '"' else quoted[1:-1].replace("\\'", "'")
            except json.JSONDecodeError as exc:
                raise RuntimeError(error) from exc
        else:
            value = re.split(r"\s+#", encoded, maxsplit=1)[0].rstrip()
            if value.startswith("#"):
                value = ""
        if any(character in value for character in ("\x00", "\r", "\n")):
            raise RuntimeError(error)
        if key in (literal_keys or ()) and "$" in value:
            raise RuntimeError(f"unsupported node environment interpolation on line {number}; write the resolved auth/issuer literal (see docs/NETWORK_EGRESS.md)")
        _generator_literal(key, value)
        values[key] = value
    return values


def _valid_host(value: str) -> str:
    candidate = value.strip().casefold()
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", candidate):
        raise RuntimeError("server name is invalid")
    return candidate


def _replace_env(path: Path, key: str, value: str, *, add_missing_aliases: bool = False) -> None:
    _generator_literal(key, value)
    original = path.read_bytes().decode("utf-8")
    saved = _dotenv(path)
    keys = {key}
    aliased = key.startswith((f"{LEGACY_ENV_PREFIX}", CURRENT_ENV_PREFIX))
    if aliased:
        suffix = str(key).removeprefix(f"{LEGACY_ENV_PREFIX}").removeprefix(CURRENT_ENV_PREFIX)
        keys = {name_value("environment", suffix=suffix), f"{LEGACY_ENV_PREFIX}{suffix}"}
    output = []
    for line in original.splitlines(keepends=True):
        current = line.strip().partition("=")[0]
        if current in keys and saved[current] != value:
            ending = line[len(line.rstrip("\r\n")):]
            output.append(f"{current}={json.dumps(value)}{ending}")
        else:
            output.append(line)
    # Updates keep existing aliases. Reconfiguration may introduce a setting,
    # but only when neither alias exists, using the node's current naming style.
    if (not aliased or add_missing_aliases) and keys.isdisjoint(saved):
        if aliased:
            prefix = CURRENT_ENV_PREFIX if any(name.startswith(CURRENT_ENV_PREFIX) for name in saved) else f"{LEGACY_ENV_PREFIX}"
            key = prefix + suffix
        if original and not original.endswith(("\r", "\n")):
            output.append("\n")
        output.append(f"{key}={json.dumps(value)}\n")
    updated = "".join(output)
    if updated != original:
        _private_write(path, updated, replace=True)


def _atomic_private_write(path: Path, value: str) -> None:
    temporary = path.with_name(path.name + f".tmp-{os.getpid()}-{secrets.token_hex(4)}")
    _private_write(temporary, value)
    os.replace(temporary, path)
