from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from case_intelligence.contracts import validate_relative_path
from .confined_files import (
    _DIRECTORY_FLAGS, _FILE_READ_FLAGS, _FILE_WRITE_FLAGS, _openat2_beneath, _open_directory_path,
)


@dataclass(frozen=True)
class FixtureBuildResult:
    """Result of constructing one validated synthetic fixture tree."""

    root: Path
    manifest: dict[str, Any]
    file_count: int


_TestHook = Callable[[str, str], None]
def _fd_identity(descriptor: int) -> tuple[int, int]:
    details = os.fstat(descriptor)
    return details.st_dev, details.st_ino


def _fd_is_within(candidate: int, ancestor: int) -> bool:
    """Compare already-open directory capabilities, including ancestry."""

    ancestor_identity = _fd_identity(ancestor)
    current = os.dup(candidate)
    try:
        while True:
            current_identity = _fd_identity(current)
            if current_identity == ancestor_identity:
                return True
            parent = os.open("..", _DIRECTORY_FLAGS, dir_fd=current)
            parent_identity = _fd_identity(parent)
            if parent_identity == current_identity:
                os.close(parent)
                return False
            os.close(current)
            current = parent
    finally:
        os.close(current)


def _manifest_records(manifest: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    try:
        matters = manifest["matters"]
        records = [
            record
            for matter in matters
            for source in matter["sources"]
            for record in (source, source["representation"])
        ]
    except (KeyError, TypeError) as exc:
        raise ValueError("fixture manifest has an invalid source structure") from exc
    if not isinstance(matters, list) or not all(isinstance(record, Mapping) for record in records):
        raise ValueError("fixture manifest has an invalid source structure")
    return records


def _destination_key(relative_path: str) -> tuple[str, ...]:
    validated = validate_relative_path(relative_path)
    return tuple(component.rstrip(" .").casefold() for component in validated.split("/"))


def _validate_synthetic_manifest(manifest: Mapping[str, Any]) -> None:
    if (
        manifest.get("provenance") != "synthetic"
        or manifest.get("confidential_data") is not False
        or manifest.get("requires_model") is not False
        or manifest.get("requires_network") is not False
    ):
        raise ValueError("fixture builder accepts synthetic local manifests only")


def _walk_directory(
    root_descriptor: int,
    components: list[str],
    *,
    create: bool,
    label: str,
) -> int:
    descriptor = os.dup(root_descriptor)
    try:
        for component in components:
            if create:
                try:
                    os.mkdir(component, 0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
            try:
                child = os.open(component, _DIRECTORY_FLAGS, dir_fd=descriptor)
            except OSError as exc:
                raise ValueError(
                    f"{label} component must be a non-symlink directory beneath its root"
                ) from exc
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _open_source_file(
    root_descriptor: int,
    relative_path: str,
    *,
    test_hook: _TestHook | None,
) -> int:
    parts = relative_path.split("/")
    parent = _walk_directory(
        root_descriptor,
        parts[:-1],
        create=False,
        label="fixture source path",
    )
    try:
        if test_hook is not None:
            test_hook("source_parent", relative_path)
        if not _fd_is_within(parent, root_descriptor):
            raise ValueError("fixture source path parent no longer remains beneath its root")
        try:
            descriptor = _openat2_beneath(
                root_descriptor,
                relative_path,
                _FILE_READ_FLAGS,
            )
        except OSError as exc:
            message = (
                "fixture source path cannot be a symlink and must remain beneath its root"
            )
            raise ValueError(message) from exc
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            os.close(descriptor)
            raise ValueError("fixture source path must be a regular file")
        return descriptor
    finally:
        os.close(parent)


def _read_bytes(descriptor: int) -> bytes:
    chunks: list[bytes] = []
    while chunk := os.read(descriptor, 1024 * 1024):
        chunks.append(chunk)
    return b"".join(chunks)


def _read_manifest(source_descriptor: int) -> tuple[dict[str, Any], bytes]:
    descriptor = _open_source_file(source_descriptor, "manifest.json", test_hook=None)
    try:
        payload = _read_bytes(descriptor)
    finally:
        os.close(descriptor)
    try:
        parsed = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("fixture manifest must be valid UTF-8 JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError("fixture manifest must be a JSON object")
    return parsed, payload


def _open_destination_file(
    root_descriptor: int,
    relative_path: str,
    *,
    test_hook: _TestHook | None,
) -> int:
    parts = relative_path.split("/")
    parent = _walk_directory(
        root_descriptor,
        parts[:-1],
        create=True,
        label="fixture target path",
    )
    try:
        if test_hook is not None:
            test_hook("destination_parent", relative_path)
        if not _fd_is_within(parent, root_descriptor):
            raise ValueError("fixture target path parent no longer remains beneath its root")
        try:
            return _openat2_beneath(
                root_descriptor,
                relative_path,
                _FILE_WRITE_FLAGS,
                mode=0o600,
            )
        except OSError as exc:
            raise ValueError(
                "fixture target path must remain a non-symlink destination beneath its root"
            ) from exc
    finally:
        os.close(parent)


def _copy_file(source_descriptor: int, target_descriptor: int) -> None:
    while chunk := os.read(source_descriptor, 1024 * 1024):
        view = memoryview(chunk)
        while view:
            written = os.write(target_descriptor, view)
            view = view[written:]


def build_fixture(
    source_root: Path,
    target_root: Path,
    *,
    manifest: Mapping[str, Any] | None = None,
    _test_hook: _TestHook | None = None,
) -> FixtureBuildResult:
    """Copy a validated synthetic fixture into an empty caller-owned directory.

    On Linux, trusted roots and every descendant are traversed through directory
    file descriptors with no-follow checks. Final source and destination opens
    are resolved atomically from the held roots with ``openat2`` beneath/no-
    symlink constraints. Source files are opened and verified before destination
    creation. ``_test_hook`` exists only for deterministic race regression tests.
    """

    source_path, source_descriptor = _open_directory_path(
        Path(source_root), label="fixture source root"
    )
    target_path, target_descriptor = _open_directory_path(
        Path(target_root), label="fixture target root"
    )
    with ExitStack() as resources:
        resources.callback(os.close, source_descriptor)
        resources.callback(os.close, target_descriptor)

        if _fd_is_within(source_descriptor, target_descriptor) or _fd_is_within(
            target_descriptor, source_descriptor
        ):
            raise ValueError("fixture source and target roots must not overlap")
        if os.listdir(target_descriptor):
            raise ValueError("fixture target root must be empty")

        if manifest is None:
            loaded_manifest, manifest_bytes = _read_manifest(source_descriptor)
        else:
            loaded_manifest = dict(manifest)
            manifest_bytes = (
                json.dumps(loaded_manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
            ).encode("utf-8")

        _validate_synthetic_manifest(loaded_manifest)
        records = _manifest_records(loaded_manifest)
        planned: list[str] = []
        destination_keys: set[tuple[str, ...]] = {_destination_key("manifest.json")}

        for record in records:
            relative_value = record.get("path")
            if not isinstance(relative_value, str):
                raise ValueError("fixture source path must be a string")
            relative_path = validate_relative_path(relative_value)
            destination_key = _destination_key(relative_path)
            if destination_key in destination_keys:
                raise ValueError("duplicate or ambiguous fixture destination")
            destination_keys.add(destination_key)
            planned.append(relative_path)

        opened_sources: list[tuple[str, int]] = []
        for relative_path in planned:
            descriptor = _open_source_file(
                source_descriptor,
                relative_path,
                test_hook=_test_hook,
            )
            resources.callback(os.close, descriptor)
            opened_sources.append((relative_path, descriptor))

        for relative_path, source_file in opened_sources:
            target_file = _open_destination_file(
                target_descriptor,
                relative_path,
                test_hook=_test_hook,
            )
            try:
                _copy_file(source_file, target_file)
            finally:
                os.close(target_file)

        manifest_target = _open_destination_file(
            target_descriptor,
            "manifest.json",
            test_hook=_test_hook,
        )
        try:
            view = memoryview(manifest_bytes)
            while view:
                written = os.write(manifest_target, view)
                view = view[written:]
        finally:
            os.close(manifest_target)

    result_manifest = dict(loaded_manifest)
    result_manifest["verified_file_count"] = len(planned)
    return FixtureBuildResult(
        root=target_path,
        manifest=result_manifest,
        file_count=len(planned),
    )
