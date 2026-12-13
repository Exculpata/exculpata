"""Consistent backup, restore and node-specific scheduling."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from installer_terminal import Console
from case_intelligence.legacy_names import name_value
from installer import commands, node_paths, private_files


def _backup_tool(root: Path) -> Path:
    _installation, release = node_paths._installed_release(root)
    tool = release / "scripts" / name_value("backup_tool", node_paths._node_names(root))
    if tool.is_symlink() or not tool.is_file():
        raise RuntimeError("installed release does not contain the backup tool")
    return tool


def _systemd_quote(value: str) -> str:
    if any(character in value for character in ("\x00", "\r", "\n")):
        raise RuntimeError("systemd unit path is invalid")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _schedule_backup(console: Console, root: Path, *, dry_run: bool) -> None:
    installation, release = node_paths._installed_release(root)
    release = Path(release)
    node_id = str(installation.get("node_id", ""))
    if re.fullmatch(r"[0-9a-f]{10}", node_id) is None:
        raise RuntimeError("node identity is invalid")
    user_units = Path.home() / ".config" / "systemd" / "user"
    names = node_paths._node_names(root)
    service_name = name_value("backup_unit", names, node_id=node_id, kind="service")
    timer_name = name_value("backup_unit", names, node_id=node_id, kind="timer")
    replacements = {
        "@NODE_ID@": node_id,
        "@RELEASE_ROOT@": str(release),
        "@PYTHON@": _systemd_quote(sys.executable),
        "@TOOL@": _systemd_quote(str(_backup_tool(root))),
        "@NODE_ROOT@": _systemd_quote(str(root)),
    }
    if not dry_run:
        user_units.mkdir(parents=True, exist_ok=True)
        for kind in ("service", "timer"):
            template_name = name_value("backup_template", names, kind=kind)
            destination_name = name_value("backup_unit", names, node_id=node_id, kind=kind)
            text = (release / "deploy" / "systemd" / template_name).read_text(
                encoding="utf-8"
            )
            for marker, value in replacements.items():
                text = text.replace(marker, value)
            if "@" in text:
                raise RuntimeError("backup timer template contains an unresolved marker")
            destination = user_units / destination_name
            temporary = destination.with_name(destination.name + ".tmp")
            temporary.write_text(text, encoding="utf-8")
            os.chmod(temporary, 0o600)
            os.replace(temporary, destination)
        commands._run(console, ["systemctl", "--user", "daemon-reload"])
        commands._run(console, ["systemctl", "--user", "enable", "--now", timer_name])
        private_files._atomic_private_write(
            root / "state" / "backup-unit.json",
            json.dumps(
                {
                    "format_version": 1,
                    "service": service_name,
                    "timer": timer_name,
                    "release_path": str(release),
                },
                indent=2,
            )
            + "\n",
        )
    console.ok(f"quiet-hour timer :: {timer_name}")


def _backup(console: Console, args: argparse.Namespace, root: Path) -> None:
    console.phase(1, "FREEZE THE RECORD", "Checking queues, snapshot boundaries, and encrypted recovery storage")
    tool = _backup_tool(root)
    config = root / "config" / "backup.json"
    if args.repository is not None or args.recovery_key_output is not None:
        if args.repository is None or args.recovery_key_output is None:
            raise RuntimeError("backup initialization needs both --repository and --recovery-key-output")
        command = [
            sys.executable,
            str(tool),
            "initialize",
            "--node-root",
            str(root),
            "--repository",
            str(args.repository.expanduser().resolve(strict=False)),
            "--recovery-key-output",
            str(args.recovery_key_output.expanduser().resolve(strict=False)),
            "--retention",
            args.retention,
        ]
        if args.allow_local_backup:
            command.append("--allow-local-repository")
        commands._run(console, command, dry_run=args.dry_run)
    elif not config.is_file():
        raise RuntimeError(
            "backup is not initialized; provide --repository and --recovery-key-output"
        )
    console.phase(2, "BACKUP", "Running the backup command for this node")
    command = [sys.executable, str(tool), "backup", "--node-root", str(root)]
    if args.dry_run:
        command.append("--dry-run")
    commands._run(console, command, dry_run=args.dry_run)
    console.ok("Backup sequence completed or safely deferred by active work")
    if args.schedule_backups:
        console.phase(3, "ARM QUIET-HOUR DAEMON", "Scheduling the daily snapshot and one automatic retry")
        _schedule_backup(console, root, dry_run=args.dry_run)


def _restore(console: Console, args: argparse.Namespace, root: Path) -> None:
    if args.restore_target is None:
        raise RuntimeError("restore requires --restore-target with a new exact directory")
    console.phase(1, "RECOVERY SIMULATION", "Restoring encrypted evidence into an isolated, never-live target")
    tool = _backup_tool(root)
    commands._run(
        console,
        [
            sys.executable,
            str(tool),
            "restore",
            "--node-root",
            str(root),
            "--target",
            str(args.restore_target.expanduser().resolve(strict=False)),
            "--snapshot",
            args.snapshot,
        ],
        dry_run=args.dry_run,
    )
    console.ok("Restore drill cryptographic and database checks passed")
