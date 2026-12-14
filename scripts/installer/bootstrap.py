"""Interactive password collection, bootstrap guards and progress records."""
from __future__ import annotations

import argparse
import getpass
import json
import os
import shlex
import sys
import textwrap
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Mapping
from installer_terminal import C, Console, clip_cells, terminal_text, terminal_width
from installer import node_paths, private_files


_PASSWORD_ATTEMPTS = 3
_PASSWORD_RULE = (
    "Administrator password rules: 14 to 1,024 Unicode code points, counted with Python len(). "
    "Spaces count, and combining marks count separately. NUL is not allowed. "
    "A passphrase of several words can meet the length."
)


def _password_problem(value: str) -> str | None:
    """Name the broken rule. The password value is never included."""
    if "\x00" in value:
        return ("administrator password contains a NUL character; "
                "it must contain 14 to 1,024 Unicode code points without NUL")
    count = len(value)
    if count < 14 or count > 1024:
        return (f"administrator password is {count} Unicode code points; "
                "it must contain 14 to 1,024 Unicode code points (spaces count) without NUL")
    return None


def _dev_tty_openable() -> bool:
    """True when getpass can use the controlling terminal. Stdout is not required."""
    try:
        descriptor = os.open("/dev/tty", os.O_RDWR)
    except OSError:
        return False
    os.close(descriptor)
    return True


def _password_interactive(args: argparse.Namespace) -> bool:
    if args.password_stdin or args.non_interactive:
        return False
    try:
        if sys.stdin.isatty():
            return True
    except OSError:
        pass
    return _dev_tty_openable()


def _prompt_line(text: str, marker: str, *, color: bool) -> None:
    width = max(1, terminal_width() - 1)
    prefix = f"  [{marker:^6}] "
    body_width = max(8, width - len(prefix))
    parts = textwrap.wrap(
        terminal_text(text), width=body_width, break_long_words=False, break_on_hyphens=False,
    ) or [""]
    console = Console(color=color, animation=False)
    accent = (C.amber if marker == "WARN" else C.cyan) + C.bold
    for index, part in enumerate(parts):
        body = clip_cells(part, body_width)
        if index == 0 and console.color:
            print(f"  {console.paint(f'[{marker:^6}]', accent)} {body}", flush=True)
        else:
            print((prefix if index == 0 else " " * len(prefix)) + body, flush=True)


def _answered_choices(args: argparse.Namespace) -> str:
    """Non-secret choices already collected. Passwords are not arguments."""
    fields = (
        ("--root", getattr(args, "root", None)),
        ("--storage-root", getattr(args, "storage_root", None)),
        ("--auth", getattr(args, "auth", None)),
        ("--models", getattr(args, "models", None)),
        ("--model-tier", getattr(args, "model_tier", None)),
        ("--admin-username", getattr(args, "admin_username", None)),
        ("--admin-display-name", getattr(args, "admin_display_name", None)),
        ("--server-name", getattr(args, "server_name", None)),
        ("--bind-address", getattr(args, "bind_address", None)),
        ("--storage-profile", getattr(args, "storage_profile", None)),
    )
    parts = []
    for flag, value in fields:
        if value is None or value == "":
            continue
        text = str(value)
        if any(char in text for char in "\x00\r\n"):
            continue
        parts.append(f"{flag} {shlex.quote(text)}")
    return " ".join(parts)


def _password(args: argparse.Namespace) -> str:
    prompt_color = not (getattr(args, "plain", False) or getattr(args, "no_color", False))
    if args.password_stdin:
        value = sys.stdin.readline(4097).rstrip("\r\n")
        problem = _password_problem(value)
        if problem:
            raise RuntimeError(problem)
        return value
    if not _password_interactive(args):
        raise RuntimeError(
            "local non-interactive installation requires --password-stdin. "
            "The administrator password must contain 14 to 1,024 Unicode code points "
            "(spaces count) and no NUL character."
        )
    _prompt_line(_PASSWORD_RULE, "NOTE", color=prompt_color)
    for attempt in range(1, _PASSWORD_ATTEMPTS + 1):
        try:
            value = getpass.getpass("Initial administrator password: ")
            problem = _password_problem(value)
            if problem is None and value != getpass.getpass("Confirm administrator password: "):
                problem = "The two administrator password entries did not match"
        except (EOFError, KeyboardInterrupt) as exc:
            raise RuntimeError(
                "administrator password entry stopped before a valid password. "
                "It must contain 14 to 1,024 Unicode code points (spaces count) and no NUL character."
            ) from exc
        if problem is None:
            return value
        _prompt_line(f"{problem}. Attempt {attempt} of {_PASSWORD_ATTEMPTS}.", "WARN", color=prompt_color)
        value = ""
    raise RuntimeError(
        "administrator password was not accepted after 3 attempts. "
        "It must contain 14 to 1,024 Unicode code points (spaces count) and no NUL character, "
        "and the two entries must match. "
        "No node files were written or changed by this password entry. "
        "Saved installation choices from an earlier run are unchanged and are not asked again on resume. "
        + (f"Re-run with the same non-secret choices: {_answered_choices(args)}." if _answered_choices(args) else "")
    )


def _assert_unfinished_account_bootstrap(root: Path) -> None:
    # Even a stale or damaged seal is evidence of prior provisioning, never
    # authorization to replace a missing attributed account store.
    marker = _provision_marker(root)
    if marker.exists() or marker.is_symlink():
        raise RuntimeError("saved local account store is missing after provisioning; restore the canonical account backup before resuming")


@contextmanager
def _bootstrap_password_input(args: argparse.Namespace, root: Path, auth: str):
    account_root = (getattr(args, 'account_root', root / 'accounts')
                    if args.enable_account_management else root / 'secrets')
    values = []
    try:
        if not args.dry_run and auth == 'local' and not (account_root / 'local-accounts.json').exists():
            _assert_unfinished_account_bootstrap(root)
            values.append(_password(args))
        yield values
    finally:
        values.clear()


def _hf_token(args: argparse.Namespace) -> str:
    if args.hf_token_stdin:
        value = sys.stdin.readline(4097).rstrip("\r\n")
    elif args.non_interactive:
        raise RuntimeError("transcription staging requires --hf-token-stdin")
    else:
        value = getpass.getpass("Read-only Hugging Face token (used once, never retained): ")
    if not value or len(value) > 4096:
        raise RuntimeError("Hugging Face token is missing or invalid")
    return value


def _provision_marker(root: Path) -> Path:
    return root / "state" / "provisioned.json"


INSTALL_PHASES = ("configuration", "runtime", "storage", "administrator", "models", "prepared", "running", "login_reachable", "basic_review", "selected_capabilities")


def _install_progress(root: Path) -> dict[str, object]:
    installation, _ = node_paths._installed_release(root)
    path = root / "state" / "install-progress.json"
    empty = {"format_version": 1, "release_id": installation.get("release_id"), "phases": {}}
    if not path.exists():
        return empty
    metadata = path.lstat()
    if path.is_symlink() or not path.is_file() or metadata.st_uid != os.geteuid() or metadata.st_mode & 0o777 != 0o600 or metadata.st_size > 16_384:
        raise RuntimeError("Installation progress receipt is unsafe; keep the node stopped and inspect its owner-only state directory")
    value = json.loads(path.read_text())
    if (not isinstance(value, dict) or value.get("format_version") != 1 or not isinstance(value.get("phases"), dict)
            or any(key not in INSTALL_PHASES or not isinstance(state, str) or state not in {"checking", "complete", "incomplete", "not-selected"} for key, state in value["phases"].items())):
        raise RuntimeError("Installation progress receipt format is unsupported; use the matching reviewed installer")
    return value if value.get("release_id") == installation.get("release_id") else empty


def _install_phase(root: Path, phase: str, state: str) -> None:
    if phase not in INSTALL_PHASES or state not in {"checking", "complete", "incomplete", "not-selected"}:
        raise RuntimeError("Installation progress state is invalid")
    progress = _install_progress(root)
    if progress["phases"].get(phase) == state:
        return
    progress["phases"][phase] = state
    progress["observed_unix"] = int(time.time())
    private_files._atomic_private_write(root / "state" / "install-progress.json", json.dumps(progress, indent=2) + "\n")


def _record_prepared_phases(root: Path, installation: Mapping[str, object]) -> None:
    if not _provisioning_complete(root, installation):
        return
    for phase in INSTALL_PHASES[:6]:
        not_selected = (phase == 'administrator' and installation.get('auth') != 'local'
                        or phase == 'models' and installation.get('models') == 'none')
        _install_phase(root, phase, 'not-selected' if not_selected else 'complete')


def _provisioning_complete(root: Path, installation: Mapping[str, object]) -> bool:
    marker = _provision_marker(root)
    if marker.is_symlink() or not marker.is_file():
        return False
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return (
        payload.get("release_id") == installation.get("release_id")
        and payload.get("auth") == installation.get("auth")
        and payload.get("models") == installation.get("models")
    )


def _seal_provisioning(root: Path, installation: Mapping[str, object]) -> None:
    payload = {
        "format_version": 1,
        "release_id": installation.get("release_id"),
        "auth": installation.get("auth"),
        "models": installation.get("models"),
        "completed_unix": int(time.time()),
    }
    private_files._atomic_private_write(
        _provision_marker(root), json.dumps(payload, indent=2) + "\n"
    )
