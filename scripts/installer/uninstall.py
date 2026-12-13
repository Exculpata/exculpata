"""Confirm node ownership before any destructive teardown."""
from __future__ import annotations

import argparse
import errno
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Sequence
from installer_terminal import Console, terminal_text
from case_intelligence.compat_env import env as _env
from case_intelligence.legacy_names import LEGACY_ENV_PREFIX, LEGACY_STEM, name_value
from installer import PROJECT, node_paths, private_files
from installer.node_paths import hashlib_short


_PROJECT_NAME = re.compile(rf"^(?:exculpata|{LEGACY_STEM})-[0-9a-f]{{10}}$")
_DOCKER_ID = re.compile(r"^[0-9a-f]{12,64}$")


def _docker_capture(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(command, cwd=PROJECT, text=True, capture_output=True, check=False, timeout=120)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Docker did not answer within 120 seconds.") from exc


def _owned_image(tag: str, namespace: str) -> bool:
    repository = tag.rsplit(":", 1)[0] if ":" in tag else tag
    return bool(namespace) and repository.startswith(namespace + "/") and repository.count("/") == 1 and ".." not in repository


def _image_tags_owned(image_id: str, namespace: str) -> bool:
    result = _docker_capture(["docker", "image", "inspect", "--format", "{{json .RepoTags}}", image_id])
    if result.returncode != 0:
        return False
    try:
        tags = json.loads(result.stdout)
    except json.JSONDecodeError:
        return False
    return isinstance(tags, list) and bool(tags) and all(
        isinstance(tag, str) and _owned_image(tag, namespace) for tag in tags
    )


def _remove_node_tree(path: Path) -> str:
    """Remove a node directory. An empty remainder means the parent is not writable."""
    _refuse_broad_deletion(path)
    try:
        for child in list(path.iterdir()):
            if child.is_symlink() or not child.is_dir():
                child.unlink()
            else:
                shutil.rmtree(child)
    except OSError as exc:
        raise RuntimeError(
            f"Could not remove {terminal_text(str(path))} ({exc.strerror or exc.errno}). "
            "Removal already started. The node root was kept."
        ) from exc
    try:
        path.rmdir()
    except OSError as exc:
        if exc.errno in {errno.EACCES, errno.EPERM} and path.is_dir() and not any(path.iterdir()):
            return "empty"
        raise
    return "removed"


def _refuse_broad_deletion(path: Path) -> None:
    if path.is_symlink() or not path.is_absolute() or path == Path("/") or len(path.parts) < 3:
        raise RuntimeError("uninstall refused to delete this path. Nothing further was removed.")
    resolved = path.resolve()
    banned = {Path("/"), Path.home().resolve(), PROJECT.resolve()}
    if resolved in banned or resolved in PROJECT.resolve().parents or resolved in Path.home().resolve().parents:
        raise RuntimeError("uninstall refused to delete this path. Nothing further was removed.")
    if any(parent.is_symlink() for parent in path.parents):
        raise RuntimeError("uninstall refused a path that contains a symbolic link. Nothing further was removed.")


def _uninstall_rows(command: Sequence[str], label: str, *, untouched: bool = True) -> list[str]:
    result = _docker_capture(command)
    if result.returncode != 0:
        detail = terminal_text(result.stderr or result.stdout or "docker failed").strip()
        suffix = "Nothing was removed." if untouched else "Removal already started; the node root was kept."
        raise RuntimeError(f"Could not list this node's {label} ({detail or 'docker failed'}). {suffix}")
    return [terminal_text(line).strip() for line in result.stdout.splitlines() if line.strip()]


def _docker_label(kind: str, ident: str) -> str:
    if kind == "container":
        command = ["docker", "inspect", "--type", "container", "--format",
                   '{{index .Config.Labels "com.docker.compose.project"}}', ident]
    elif kind == "network":
        command = ["docker", "network", "inspect", "--format",
                   '{{index .Labels "com.docker.compose.project"}}', ident]
    elif kind == "volume":
        command = ["docker", "volume", "inspect", "--format",
                   '{{index .Labels "com.docker.compose.project"}}', ident]
    else:
        raise RuntimeError("uninstall refused an unknown Docker resource. Nothing was removed.")
    result = _docker_capture(command)
    if result.returncode != 0:
        return ""
    return terminal_text(result.stdout).strip()


def _checked_docker_ids(rows: Sequence[str], project: str, kind: str) -> list[str]:
    checked = []
    for row in rows:
        ident, separator, _name = row.partition("\t")
        ident = ident.removeprefix("sha256:")
        if not separator or not _DOCKER_ID.fullmatch(ident) or _docker_label(kind, ident) != project:
            raise RuntimeError(
                f"Refusing to remove {kind} {terminal_text(row)}; it is not labeled for this project. Nothing was removed."
            )
        checked.append(ident)
    return checked


def _classified_volumes(rows: Sequence[str], project: str) -> tuple[list[str], list[str]]:
    """Named project volumes can be removed. Every other listed volume stays."""
    remove, keep = [], []
    for name in rows:
        owned = (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,200}", name) is not None
                 and name.startswith(project + "_")
                 and _docker_label("volume", name) == project)
        (remove if owned else keep).append(terminal_text(name))
    return remove, keep


def _classified_images(images: Sequence[tuple[str, str]], namespace: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Remove an image only when every current tag is in this namespace."""
    remove, keep = [], []
    for image_id, tag in images:
        if _image_tags_owned(image_id, namespace):
            remove.append((image_id, tag))
        else:
            keep.append(tag)
    return remove, keep


def _docker_remove(command: Sequence[str], label: str) -> None:
    result = _docker_capture(command)
    if result.returncode != 0:
        detail = terminal_text(result.stderr or result.stdout or "docker failed").strip()
        raise RuntimeError(
            f"Could not remove {label} ({detail or result.returncode}). "
            "Removal stopped. The node root was kept."
        )


def _uninstall(console: Console, args: argparse.Namespace, root: Path) -> None:
    """Remove this node's Compose resources. Data stays unless --delete-data is set."""
    original = args.root.expanduser() if args.root is not None else root
    if original.is_symlink() or any(parent.is_symlink() for parent in original.parents):
        raise RuntimeError("uninstall --root cannot be or contain a symbolic link. Nothing was removed.")
    if not root.is_dir() or root.is_symlink() or not root.is_absolute() or root == Path("/"):
        raise RuntimeError("uninstall --root must be an existing absolute directory other than /. Nothing was removed.")
    compose_env = root / "compose.env"
    installation_path = root / "installation.json"
    if (not compose_env.is_file() or compose_env.is_symlink()
            or not installation_path.is_file() or installation_path.is_symlink()):
        raise RuntimeError("uninstall refused: compose.env and installation.json must be regular files. Nothing was removed.")
    env = private_files._dotenv(compose_env)
    names = node_paths._node_names(root)
    expected = f"{names}-{hashlib_short(root)}"
    # Fresh nodes store EXCULPATA_* names. Older nodes store EXCULPATA_* names.
    project = _env(f"{LEGACY_ENV_PREFIX}COMPOSE_PROJECT", "", environ=env) or ""
    namespace = _env(f"{LEGACY_ENV_PREFIX}IMAGE_NAMESPACE", "", environ=env) or ""
    if project != expected or namespace != expected or not _PROJECT_NAME.fullmatch(project):
        raise RuntimeError("uninstall refused: the Compose project does not match this root. Nothing was removed.")
    installation = json.loads(installation_path.read_text(encoding="utf-8"))
    if not isinstance(installation, dict):
        raise RuntimeError("uninstall refused: installation.json is invalid. Nothing was removed.")
    storage_value = installation.get("storage_root")
    storage = Path(storage_value) if isinstance(storage_value, str) else None
    external_storage = None
    if args.delete_data:
        # Root and external matter-storage checks run before Docker is asked to
        # list or remove anything. Deletion repeats the root check.
        _refuse_broad_deletion(root)
        if storage is not None and storage.is_absolute() and not storage.is_symlink():
            try:
                inside = storage.resolve().is_relative_to(root.resolve())
            except OSError:
                inside = False
            marker = storage / name_value("storage_marker", names)
            if not inside and marker.is_file() and not marker.is_symlink():
                external_storage = storage
                _refuse_broad_deletion(external_storage)
    containers = _uninstall_rows([
        "docker", "ps", "-a", "--no-trunc", "--filter", f"label=com.docker.compose.project={project}",
        "--format", "{{.ID}}\t{{.Names}}",
    ], "containers")
    volumes = _uninstall_rows([
        "docker", "volume", "ls", "--filter", f"label=com.docker.compose.project={project}",
        "--format", "{{.Name}}",
    ], "volumes")
    networks = _uninstall_rows([
        "docker", "network", "ls", "--no-trunc", "--filter", f"label=com.docker.compose.project={project}",
        "--format", "{{.ID}}\t{{.Name}}",
    ], "networks")
    images = []
    seen_images: set[str] = set()
    for line in _uninstall_rows(["docker", "image", "ls", "--no-trunc", "--format", "{{.ID}}\t{{.Repository}}:{{.Tag}}"], "images"):
        image_id, separator, tag = line.partition("\t")
        image_id = image_id.removeprefix("sha256:")
        if separator and image_id not in seen_images and _DOCKER_ID.fullmatch(image_id) and _owned_image(tag, namespace):
            seen_images.add(image_id)
            images.append((image_id, tag))
    container_ids = _checked_docker_ids(containers, project, "container")
    network_ids = _checked_docker_ids(networks, project, "network")
    removable_volumes, kept_volumes = _classified_volumes(volumes, project)
    removable_images, kept_images = (
        _classified_images(images, namespace) if args.delete_data else ([], [])
    )
    console.line("\n  UNINSTALL PLAN")
    console.note(f"Compose project: {project}")
    console.note("Containers to remove: " + (", ".join(containers) if containers else "none listed"))
    console.note("Networks to remove: " + (", ".join(networks) if networks else "none listed"))
    if args.delete_data:
        console.note("Volumes to remove: " + (", ".join(removable_volumes) if removable_volumes else "none listed"))
        console.note("Volumes to keep: " + (", ".join(kept_volumes) if kept_volumes else "none"))
        console.note("Namespace images to remove: " + (
            ", ".join(tag for _, tag in removable_images) if removable_images else "none listed"
        ))
        console.note("Images left in place because a tag is outside this namespace: " + (
            ", ".join(kept_images) if kept_images else "none"
        ))
    else:
        console.note("Volumes to keep: " + (", ".join(volumes) if volumes else "none listed"))
        console.note("Namespace images to keep: " + (", ".join(tag for _, tag in images) if images else "none listed"))
    console.note(f"Node root to {'remove' if args.delete_data else 'keep'}: {root}")
    if external_storage is not None:
        console.note(f"Matter storage outside the node root to remove: {external_storage}")
    elif storage is not None and args.delete_data:
        console.note(f"Matter storage is inside the node root and will be removed with it: {storage}")
    elif storage is not None:
        console.note(f"Matter storage to keep: {storage}")
    console.note("Service account and group are not changed by this command")
    if args.dry_run:
        console.note("Dry run: nothing was removed")
        return
    if not args.yes:
        try:
            interactive = sys.stdin.isatty()
        except OSError:
            interactive = False
        if not interactive:
            raise RuntimeError("Uninstall confirmation requires a terminal or --yes. Nothing was removed.")
        prompt = "Type the installation root to confirm: "
        if external_storage is not None:
            prompt = f"Type the installation root to confirm removal, including matter storage at {external_storage}: "
        typed = input(prompt).strip()
        if typed != str(root):
            raise RuntimeError("Confirmation did not match the installation root. Nothing was removed.")
    for ident in container_ids:
        if _docker_label("container", ident) != project:
            raise RuntimeError(f"Refusing to remove container {ident}; its project label changed. The node root was kept.")
        _docker_remove(["docker", "rm", "-f", "--", ident], f"container {ident}")
    for ident in network_ids:
        if _docker_label("network", ident) != project:
            raise RuntimeError(f"Refusing to remove network {ident}; its project label changed. The node root was kept.")
        _docker_remove(["docker", "network", "rm", ident], f"network {ident}")
    if not args.delete_data:
        remaining_volumes = set(_uninstall_rows([
            "docker", "volume", "ls", "--filter", f"label=com.docker.compose.project={project}", "--format", "{{.Name}}",
        ], "volumes", untouched=False))
        missing = [name for name in volumes if name not in remaining_volumes]
        if missing:
            raise RuntimeError("Uninstall stopped because a volume that should have been kept is gone: " + ", ".join(missing))
        if not root.is_dir():
            raise RuntimeError("Uninstall stopped because the node root is missing after a data-keeping uninstall.")
        console.ok("Uninstall finished. Listed containers and networks were removed. Volumes, images, and the node root were kept.")
        console.note("The service account and group were not changed")
        return
    for name in removable_volumes:
        if _docker_label("volume", name) != project:
            raise RuntimeError(f"Refusing to remove volume {name}; its project label changed. The node root was kept.")
        _docker_remove(["docker", "volume", "rm", name], f"volume {name}")
    for image_id, tag in removable_images:
        if not _image_tags_owned(image_id, namespace):
            raise RuntimeError(
                f"Refusing to remove image {tag}; its tags are not all in this namespace. "
                "Removal already started. The node root was kept."
            )
        _docker_remove(["docker", "image", "rm", image_id], f"namespace image {tag}")
    if external_storage is not None:
        storage_fate = _remove_node_tree(external_storage)
        if storage_fate == "removed":
            console.ok(f"Removed matter storage {external_storage}")
        else:
            console.note(
                f"Matter storage contents were removed. The empty directory {external_storage} "
                "remains because this account cannot remove it from its parent."
            )
    root_fate = _remove_node_tree(root)
    if root_fate == "removed":
        root_sentence = "The node root was removed."
    else:
        root_sentence = (
            f"The node root contents were removed. The empty directory {root} remains "
            "because this account cannot remove it from its parent."
        )
    console.ok(
        "Uninstall finished. Listed containers, networks, and removable volumes were removed. "
        "Confirmed namespace images were removed. " + root_sentence
    )
    if kept_images:
        console.note("Images left in place because a tag is outside this namespace: " + ", ".join(kept_images))
    console.note("The service account and group were not changed")
