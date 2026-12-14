"""Descriptor-relative source access with Linux openat2 confinement."""
from __future__ import annotations

import ctypes
import errno
import os
import platform
import sys
from pathlib import Path


_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW
_FILE_READ_FLAGS = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW
_FILE_WRITE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW
_RESOLVE_NO_SYMLINKS = 0x04
_RESOLVE_BENEATH = 0x08
_OPENAT2_RESOLVE_FLAGS = _RESOLVE_BENEATH | _RESOLVE_NO_SYMLINKS
_OPENAT2_SYSCALLS = {
    "aarch64": 437,
    "armv7l": 437,
    "ppc64le": 437,
    "riscv64": 437,
    "s390x": 437,
    "x86_64": 437,
}


class _OpenHow(ctypes.Structure):
    _fields_ = [
        ("flags", ctypes.c_uint64),
        ("mode", ctypes.c_uint64),
        ("resolve", ctypes.c_uint64),
    ]


def _openat2_beneath(
    root_descriptor: int,
    relative_path: str,
    flags: int,
    *,
    mode: int = 0,
) -> int:
    """Atomically resolve a no-symlink path beneath a held Linux root."""

    if sys.platform != "linux":
        raise RuntimeError("fixture builder requires Linux openat2 containment")
    syscall_number = _OPENAT2_SYSCALLS.get(platform.machine().lower())
    if syscall_number is None:
        raise RuntimeError(
            f"fixture builder does not support openat2 on architecture {platform.machine()!r}"
        )
    encoded_path = os.fsencode(relative_path)
    how = _OpenHow(flags=flags, mode=mode, resolve=_OPENAT2_RESOLVE_FLAGS)
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    result = libc.syscall(
        ctypes.c_long(syscall_number),
        ctypes.c_int(root_descriptor),
        ctypes.c_char_p(encoded_path),
        ctypes.byref(how),
        ctypes.c_size_t(ctypes.sizeof(how)),
    )
    if result < 0:
        error_number = ctypes.get_errno()
        if error_number in {errno.ENOSYS, errno.E2BIG, errno.EINVAL}:
            raise RuntimeError("fixture builder requires kernel support for Linux openat2")
        raise OSError(error_number, os.strerror(error_number), relative_path)
    return int(result)


def _open_directory_path(path: Path, *, label: str) -> tuple[Path, int]:
    """Open every absolute path component without following symlinks."""

    absolute = Path(os.path.abspath(os.fspath(path)))
    descriptor = os.open("/", _DIRECTORY_FLAGS)
    try:
        for component in absolute.parts[1:]:
            try:
                child = os.open(component, _DIRECTORY_FLAGS, dir_fd=descriptor)
            except OSError as exc:
                if exc.errno == errno.ENOENT:
                    message = f"{label} must already exist"
                else:
                    message = f"{label} ancestry cannot contain a symlink and must be directories"
                raise ValueError(message) from exc
            os.close(descriptor)
            descriptor = child
        return absolute, descriptor
    except BaseException:
        os.close(descriptor)
        raise
