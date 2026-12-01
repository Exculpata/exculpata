"""Synthetic regressions for Track 2: 60-Second Solo Local Install (`exculpata up` & `./install --solo`)."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from case_intelligence.admin_cli import _parser as admin_parser
from case_intelligence.solo_runtime import (
    SOLO_SCHEMA_VERSION,
    SoloCapabilities,
    SoloConfig,
    build_solo_app,
    initialize_solo_workspace,
    run_solo,
    verify_native_solo_dependencies,
    verify_no_ambient_postgres,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "kwargs,expected_flag",
    [
        ({"postgres": True}, "--postgres"),
        ({"clamav": True}, "--clamav"),
        ({"transcription": True}, "--transcription"),
        ({"multi_user": True}, "--multi-user"),
    ],
)
def test_solo_capabilities_fail_closed_for_docker_only_flags_without_docker(kwargs, expected_flag):
    caps = SoloCapabilities(docker=False, **kwargs)
    with pytest.raises(ValueError, match=expected_flag):
        caps.validate()


def test_solo_config_enforces_loopback_only_and_secure_cookie_boundary(tmp_path):
    with pytest.raises(ValueError, match="127.0.0.1"):
        SoloConfig(data_dir=tmp_path, host="0.0.0.0").validate()
    with pytest.raises(ValueError, match="Port"):
        SoloConfig(data_dir=tmp_path, port=70000).validate()
    with pytest.raises(ValueError, match="HTTPS"):
        SoloConfig(data_dir=tmp_path, auth_mode="local").validate()
    with pytest.raises(ValueError, match="HTTPS"):
        SoloConfig(data_dir=tmp_path, auth_mode="oidc").validate()


def test_solo_rejects_ambient_postgres_dsn_and_missing_native_deps(monkeypatch, tmp_path):
    monkeypatch.setenv("CASE_INTELLIGENCE_POSTGRES_DSN", "postgresql://synthetic@127.0.0.1/db")
    with pytest.raises(ValueError, match="CASE_INTELLIGENCE_POSTGRES_DSN"):
        verify_no_ambient_postgres()
    with pytest.raises(ValueError, match="CASE_INTELLIGENCE_POSTGRES_DSN"):
        run_solo(SoloConfig(data_dir=tmp_path / "pg"), dry_run=True)

    monkeypatch.delenv("CASE_INTELLIGENCE_POSTGRES_DSN", raising=False)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None if name == "uvicorn" else object())
    with pytest.raises(RuntimeError, match="uvicorn"):
        verify_native_solo_dependencies()


def test_initialize_solo_workspace_and_boot_native_sqlite_app(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    data_dir = tmp_path / "solo-node"
    config = SoloConfig(data_dir=data_dir, port=8786, auth_mode="preview")
    profile_path = initialize_solo_workspace(config)
    assert profile_path.is_file()
    payload = json.loads(profile_path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == SOLO_SCHEMA_VERSION
    assert payload["sqlite_only"] is True
    assert payload["loopback_only"] is True
    assert payload["host"] == "127.0.0.1"
    assert "password" not in profile_path.read_text(encoding="utf-8").lower()

    app = build_solo_app(config)
    with TestClient(app) as client:
        login_page = client.get("/login")
        assert login_page.status_code == 200
        assert (data_dir / "workbench.sqlite").is_file()


def test_exculpata_up_cli_dry_run_and_fail_closed(tmp_path, capsys):
    parser = admin_parser()
    args = parser.parse_args(["up", "--data-dir", str(tmp_path / "up-dry"), "--port", "8790", "--dry-run"])
    args.handler(args)
    out = capsys.readouterr().out
    assert "http://127.0.0.1:8790" in out
    assert "sqlite_only=true" in out
    assert not (tmp_path / "up-dry").exists()

    bad_args = parser.parse_args(["up", "--clamav", "--dry-run"])
    with pytest.raises(ValueError, match="--clamav"):
        bad_args.handler(bad_args)


def test_install_script_solo_dry_run_and_maintenance_command_rejection(tmp_path):
    ok = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "exculpata_install.py"), "--solo", "--root", str(tmp_path / "solo"), "--dry-run"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "http://127.0.0.1:8786" in ok.stdout

    blocked = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "exculpata_install.py"), "--solo", "--postgres", "--dry-run"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert blocked.returncode == 1
    assert "--postgres" in (blocked.stdout + blocked.stderr)

    maintenance = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "exculpata_install.py"), "backup", "--solo", "--dry-run"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert maintenance.returncode != 0
    assert "install" in (maintenance.stdout + maintenance.stderr)


def test_run_solo_dry_run_returns_zero(tmp_path):
    assert run_solo(SoloConfig(data_dir=tmp_path / "s"), capabilities=SoloCapabilities(), dry_run=True) == 0
