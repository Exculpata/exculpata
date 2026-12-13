"""Node naming generations, paths and release discovery."""
from __future__ import annotations

import argparse
import json
import os
import pwd
import stat
import subprocess
import sys
from pathlib import Path
from typing import Mapping
from installer_terminal import Console
from case_intelligence.compat_env import env as _env
from case_intelligence.legacy_names import (
    CURRENT_PRODUCT, CURRENT_STEM, LEGACY_ENV_PREFIX, LEGACY_PRODUCT, LEGACY_STEM, accepts_product,
    name_value,
)
from installer import PROJECT, private_files


STORAGE_MARKERS = (name_value("storage_marker", LEGACY_STEM), name_value("storage_marker", CURRENT_STEM))


class NamingError(RuntimeError):
    """An existing node cannot change naming generations implicitly or explicitly."""


def _legacy_account() -> bool:
    try:
        pwd.getpwnam(f"{LEGACY_STEM}")
        return True
    except KeyError:
        return False


def _detected_names(root: Path, storage_root: Path | None = None) -> str | None:
    generations = set()
    installation = root / "installation.json"
    if installation.is_symlink():
        raise NamingError("Saved installation metadata cannot be a symbolic link.")
    if installation.exists():
        try:
            record = json.loads(installation.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise NamingError("Saved installation metadata is invalid.") from exc
        if not isinstance(record, dict):
            raise NamingError("Saved installation metadata is invalid.")
        if "names" in record:
            if record["names"] not in (f"{LEGACY_STEM}", CURRENT_STEM):
                raise NamingError("Saved installation naming generation is invalid.")
            generations.add(record["names"])
        else:
            # Installation records predating the naming field are legacy nodes.
            generations = generations | {LEGACY_STEM}
    config_generations = set()
    for names in (f"{LEGACY_STEM}", CURRENT_STEM):
        path = root / "config" / name_value("app_env", names)
        if path.exists() or path.is_symlink():
            config_generations = config_generations | {names}
    storage = storage_root or root / "matter-storage"
    if (root / "compose.env").is_symlink():
        raise NamingError("Saved Compose configuration cannot be a symbolic link.")
    if (root / "compose.env").is_file():
        saved = private_files._dotenv(root / "compose.env")
        storage = Path(_env(f"{LEGACY_ENV_PREFIX}STORAGE_ROOT", str(storage), environ=saved))
    for names in (f"{LEGACY_STEM}", CURRENT_STEM):
        for directory in (root, storage):
            marker = directory / name_value("storage_marker", names)
            if marker.exists() or marker.is_symlink():
                generations = generations | {names}
    if len(generations) > 1:
        raise NamingError("Conflicting naming markers or installation metadata; restore the node's original marker/configuration set. No migration was performed.")
    if generations:
        return generations.pop()
    # Filenames are fallback evidence only. A saved storage generation does not
    # change when an operator selects a different application env filename.
    if len(config_generations) == 1:
        return config_generations.pop()
    # P2 may already use EXCULPATA environment keys; those are not a migration.
    if config_generations or installation.exists() or (root / "compose.env").exists() or _legacy_account():
        return f"{LEGACY_STEM}"
    return None


def _node_names(root: Path) -> str:
    return _detected_names(root) or CURRENT_STEM


def _active_names(names: str | None) -> str:
    return names if names in {LEGACY_STEM, CURRENT_STEM} else CURRENT_STEM


def _default_server_name(names: str | None) -> str:
    return name_value("hostname", _active_names(names))


def _server_name_prompt(names: str | None) -> str:
    product = CURRENT_PRODUCT if _active_names(names) == CURRENT_STEM else LEGACY_PRODUCT
    return f"{product} hostname"


def _select_names(args: argparse.Namespace, root: Path) -> str:
    detected = _detected_names(root, args.storage_root)
    requested = args.names
    if detected and requested and requested != detected:
        raise NamingError(f"This node uses {detected} names. --names {requested} would require a migration, which is not implemented. Existing paths, database, images and backups were left untouched.")
    args.names = detected or requested or CURRENT_STEM
    return args.names


def _default_root() -> Path:
    legacy = Path(name_value("host_root", LEGACY_STEM))
    return legacy if _detected_names(legacy) == LEGACY_STEM else Path(name_value("host_root"))


def _selected_app_env(config: Path, saved: Mapping[str, str], *, names: str | None = None) -> Path:
    """One selection shared by Compose and the node lifecycle."""
    selected = _env(f"{LEGACY_ENV_PREFIX}APP_ENV_FILE", "", environ=saved)
    if not selected:
        current = name_value("app_env")
        generation = names or _detected_names(config.parent)
        retained = name_value("app_env", LEGACY_STEM)
        if generation == LEGACY_STEM and ((config / retained).exists() or (config / retained).is_symlink()):
            selected = retained
        else:
            selected = current if (config / current).is_file() else name_value("app_env", names or LEGACY_STEM)
    if selected in {".", ".."} or Path(selected).name != selected or "\\" in selected:
        raise RuntimeError("application environment selection must be a filename inside the config root")
    if (config / selected).is_symlink():
        raise RuntimeError("application environment file cannot be a symbolic link")
    return config / selected


def _app_env(root: Path, *, names: str | None = None) -> Path:
    compose = root / "compose.env"
    if compose.is_symlink():
        raise RuntimeError("saved node configuration is unavailable or unsafe")
    saved = private_files._dotenv(compose) if compose.is_file() else {}
    config = root / "config"
    if Path(_env(f"{LEGACY_ENV_PREFIX}CONFIG_ROOT", str(config), environ=saved)) != config:
        raise RuntimeError("saved config mount disagrees with the installed node layout")
    return _selected_app_env(config, saved, names=names)


def _installed_release(root: Path) -> tuple[dict[str, object], Path]:
    path = root / "installation.json"
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"{LEGACY_PRODUCT} node is not installed")
    try:
        installation = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"{LEGACY_PRODUCT} installation record is invalid") from exc
    if (not isinstance(installation, dict)
            or installation.get("auth") not in ("local", "oidc", "kerberos")
            or installation.get("models", "none") not in ("none", "review", "transcription", "all")
            or not isinstance(installation.get("profiles", []), list)
            or not all(isinstance(profile, str) for profile in installation.get("profiles", []))):
        raise RuntimeError(f"{LEGACY_PRODUCT} installation record is invalid")
    configured = installation.get("release_path")
    release = Path(configured) if isinstance(configured, str) else PROJECT
    if not release.is_absolute() or not (release / "compose.yaml").is_file():
        raise RuntimeError("installed release capsule is unavailable")
    return installation, release


def _storage_ancestors_safe(ancestor: Path) -> bool:
    """Require a private creation point and a non-replaceable parent chain."""
    uid = os.geteuid()
    # The portable no-follow descriptor walk opens directories read-only, so
    # check its read/search requirements before reporting a usable path.
    if not os.access(ancestor, os.R_OK | os.X_OK):
        return False
    creation = ancestor.stat()
    if not stat.S_ISDIR(creation.st_mode) or creation.st_uid != uid or creation.st_mode & 0o022:
        return False
    for parent in ancestor.parents:
        if not os.access(parent, os.R_OK | os.X_OK):
            return False
        metadata = parent.stat()
        if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid not in {0, uid}:
            return False
        # A trusted sticky system directory protects each owned child from
        # replacement, e.g. an existing private test directory beneath /tmp.
        # It is never itself accepted as the writable creation point above.
        if metadata.st_mode & 0o022 and not metadata.st_mode & stat.S_ISVTX:
            return False
    return True


def _storage_path_status(path: Path) -> tuple[Path, Path, bool]:
    """Check the entered and canonical path without issuing runtime commands."""
    entered_path = path.expanduser()
    if not _storage_path_text_valid(entered_path):
        raise RuntimeError("storage paths cannot contain control characters")
    lexical_path = Path(os.path.abspath(entered_path))
    safe = entered_path.is_absolute() and not any(
        part.is_symlink()
        for part in (entered_path, *entered_path.parents, lexical_path, *lexical_path.parents)
    )
    path = entered_path.resolve(strict=False)
    # HOME may be inherited through sudo; also consult the effective account.
    import pwd
    effective_home = Path(pwd.getpwuid(os.geteuid()).pw_dir).resolve(strict=False)
    safe = safe and path not in {Path("/"), Path.home().resolve(strict=False), effective_home}
    ancestor = path
    while not ancestor.exists() and ancestor != ancestor.parent:
        ancestor = ancestor.parent
    safe = safe and _storage_ancestors_safe(ancestor)
    if path.exists():
        safe = safe and path.is_dir() and path.stat().st_uid == os.geteuid()
    return path, ancestor, safe


def _existing_storage_path(path: Path) -> Path:
    try:
        canonical, ancestor, safe = _storage_path_status(path)
        if safe and canonical.is_dir() and os.access(ancestor, os.W_OK | os.X_OK):
            return canonical
    except (OSError, RuntimeError, KeyError):
        pass
    raise RuntimeError("saved storage path or protected ancestry is unavailable; restore safe ownership and access before resuming")


def _matter_storage_layout_valid(path: Path) -> bool:
    """Inspect initialization names and existing marker metadata without probes or writes."""
    path = Path(path)
    markers = [path / name for name in STORAGE_MARKERS if (path / name).exists() or (path / name).is_symlink()]
    if len(markers) > 1:
        return False
    marker = markers[0] if markers else path / STORAGE_MARKERS[1]
    names = f"{LEGACY_STEM}" if marker.name == STORAGE_MARKERS[0] else "exculpata"
    owned = tuple(path / name for name in ("matters", ".matter-purging", "ingestion-staging"))
    if not marker.exists() and not marker.is_symlink():
        return not any(entry.exists() or entry.is_symlink() for entry in owned)
    try:
        if marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 4096:
            return False
        payload = json.loads(marker.read_text(encoding="utf-8"))
        if (not isinstance(payload, dict) or payload.get("format_version") != 1
                or not accepts_product(payload.get("product"))
                or not isinstance(payload.get("storage_id"), str)
                or not payload["storage_id"].startswith(f"{names}-storage-")):
            return False
        device = path.stat().st_dev
        return all(not entry.is_symlink() and entry.is_dir() and entry.stat().st_dev == device
                   and os.access(entry, os.R_OK | os.W_OK | os.X_OK) for entry in owned)
    except (OSError, ValueError):
        return False


def _storage_path_text_valid(path: Path) -> bool:
    return not any(ord(character) < 32 or ord(character) == 127 for character in str(path))


def _absolute_tls_path(path: Path | None) -> Path | None:
    # Retain invalid text for the blocking preflight check, and preserve lexical
    # symlinks so making a path absolute cannot bypass their rejection.
    if path is None or not _storage_path_text_valid(path):
        return path
    return path.expanduser().absolute()


def _storage_roots_compatible(node: Path, storage: Path) -> bool:
    """Keep managed sources out of installer-owned state and control paths."""
    if not _storage_path_text_valid(node) or not _storage_path_text_valid(storage):
        return False
    try:
        node = node.expanduser().resolve(strict=False)
        storage = storage.expanduser().resolve(strict=False)
        if node.is_relative_to(storage):
            return False
        controls = [path for name, path in _paths(node).items() if name != "storage"]
        controls.extend(node / name for name in ("compose.env", "installation.json", "releases", "accounts"))
        return not any(storage.is_relative_to(control) for control in controls)
    except (OSError, ValueError):
        return False


def _service_home_ready() -> bool:
    """Inspect the HOME used by Compose without creating client state."""
    try:
        value = os.environ.get("HOME", "")
        if not value or any(ord(char) < 32 or ord(char) == 127 for char in value):
            return False
        home = Path(value)
        metadata = home.lstat()
        return (home.is_absolute() and stat.S_ISDIR(metadata.st_mode)
                and metadata.st_uid == os.geteuid()
                and stat.S_IMODE(metadata.st_mode) == 0o700
                and os.access(home, os.R_OK | os.W_OK | os.X_OK)
                and not any(parent.is_symlink() for parent in home.parents)
                and _storage_ancestors_safe(home))
    except (OSError, ValueError):
        return False


def _paths(root: Path, storage_root: Path | None = None) -> dict[str, Path]:
    return {
        "config": root / "config",
        "secrets": root / "secrets",
        "accounts": root / "accounts",
        "runtime": root / "runtime",
        "storage": storage_root or root / "matter-storage",
        "transcription": root / "transcription",
        "state": root / "state",
        "models": root / "models",
        "tls": root / "tls",
    }


def _mkdir_private(component: str, *, dir_fd: int) -> None:
    """Create relative to a held parent with owner access under any caller umask.

    Umask is process-global: change it only in an isolated child, before mkdir.
    The child inherits one already-validated directory descriptor and does not
    traverse an attacker-supplied path or repair permissions through a pathname.
    """
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c",
         "import os,sys\nos.umask(0)\n"
         "try: os.mkdir(sys.argv[1], 0o700, dir_fd=int(sys.argv[2]))\n"
         "except FileExistsError: sys.exit(17)\n"
         "except OSError: sys.exit(1)\n",
         component, str(dir_fd)],
        pass_fds=(dir_fd,), stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    )
    if result.returncode == 17:
        raise FileExistsError("storage component was created concurrently")
    if result.returncode:
        raise OSError("storage component could not be created privately")


def _create_private_directory(path: Path) -> None:
    """Walk held, non-symlink directory descriptors and create each component privately.

    No path-based chmod can follow a replacement symlink. Existing ancestors are
    revalidated at use, and only the selected leaf is tightened to owner-only.
    """
    uid = os.geteuid()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = os.open("/", flags)
    try:
        components = path.parts[1:]
        for index, component in enumerate(components):
            parent = os.fstat(descriptor)
            if parent.st_uid not in {0, uid} or (
                parent.st_mode & 0o022 and not parent.st_mode & stat.S_ISVTX
            ):
                raise RuntimeError("storage parent is replaceable by another account")
            try:
                child = os.open(component, flags, dir_fd=descriptor)
            except FileNotFoundError:
                if parent.st_uid != uid or parent.st_mode & 0o022:
                    raise RuntimeError("storage creation directory must be service-owned and protected")
                # The child preserves owner access even when umask masks 0700.
                try:
                    _mkdir_private(component, dir_fd=descriptor)
                except FileExistsError:
                    pass  # Revalidate a concurrently created entry below.
                child = os.open(component, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
            metadata = os.fstat(descriptor)
            if metadata.st_uid not in {0, uid} or (
                metadata.st_mode & 0o022 and not metadata.st_mode & stat.S_ISVTX
            ):
                raise RuntimeError("storage directory is replaceable by another account")
            if index == len(components) - 1:
                if metadata.st_uid != uid or metadata.st_mode & 0o022:
                    raise RuntimeError("selected storage must be service-owned and protected")
                os.fchmod(descriptor, 0o700)
    except OSError as exc:
        raise RuntimeError("storage directory changed or could not be prepared safely") from exc
    finally:
        os.close(descriptor)


def _prepare_directories(
    console: Console,
    root: Path,
    *,
    storage_root: Path | None,
    resume: bool,
    dry_run: bool,
) -> dict[str, Path]:
    console.phase(2, "CLAIM NODE STORAGE", "Creating narrow, owner-controlled state boundaries")
    if not root.is_absolute() or root == Path("/"):
        raise RuntimeError("--root must be an exact absolute directory other than /")
    if root.is_symlink():
        raise RuntimeError("installation root cannot be a symbolic link")
    if root.exists() and any(root.iterdir()) and not resume:
        raise RuntimeError(f"installation root is not empty; use --resume only for this {LEGACY_PRODUCT} node")
    selected_storage = storage_root.expanduser() if storage_root else None
    for selected in (root, selected_storage):
        if selected is not None and any(part.is_symlink() for part in (selected, *selected.parents)):
            raise RuntimeError("storage paths cannot contain symbolic links")
    selected_storage = selected_storage.resolve(strict=False) if selected_storage else None
    if selected_storage is not None and (
        not selected_storage.is_absolute() or selected_storage == Path("/")
    ):
        raise RuntimeError("--storage-root must be an exact absolute directory other than /")
    if selected_storage is not None and selected_storage.exists() and selected_storage.is_symlink():
        raise RuntimeError("matter storage root cannot be a symbolic link")
    paths = _paths(root, selected_storage)
    if not dry_run:
        _create_private_directory(root)
        for value in paths.values():
            _create_private_directory(value)
    for name, value in paths.items():
        console.ok(f"{name:13s} -> {value}")
    return paths


def hashlib_short(path: Path) -> str:
    import hashlib

    return hashlib.sha256(str(path).encode()).hexdigest()[:10]
