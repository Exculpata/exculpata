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


def test_solo_generator_config_openai_defaults_and_fail_closed(tmp_path):
    from case_intelligence.solo_runtime import (
        OPENAI_DEFAULT_URL,
        SoloGeneratorConfig,
        resolve_solo_generator_config,
    )

    with pytest.raises(ValueError, match="--confirm-remote-generator"):
        resolve_solo_generator_config(
            external_generator="openai",
            external_generator_model="gpt-4o",
            environ={"OPENAI_API_KEY": "synthetic-key"},
        )

    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        resolve_solo_generator_config(
            external_generator="openai",
            external_generator_model="gpt-4o",
            confirm_remote_generator=True,
            environ={},
        )

    with pytest.raises(ValueError, match="HTTPS"):
        SoloGeneratorConfig(
            server="vllm",
            url="http://answers.example.test:8000",
            model="synthetic-model",
            confirm_remote=True,
        ).validate()

    cfg = resolve_solo_generator_config(
        external_generator="openai",
        external_generator_model="gpt-4o",
        confirm_remote_generator=True,
        environ={"OPENAI_API_KEY": "synthetic-openai-token"},
    )
    assert cfg is not None
    assert cfg.resolved_url == OPENAI_DEFAULT_URL
    assert cfg.backend == "openai"
    assert cfg.allowed_host == "api.openai.com"
    env = cfg.environment("http://127.0.0.1:43128")
    assert env["CASE_INTELLIGENCE_GENERATOR_SERVER"] == "openai"
    assert env["CASE_INTELLIGENCE_GENERATOR_PROXY"] == "http://127.0.0.1:43128"
    assert env["CASE_INTELLIGENCE_GENERATOR_REMOTE_CONFIRMED"] == "1"
    assert env["CASE_INTELLIGENCE_GENERATOR_API_KEY"] == "synthetic-openai-token"

    profile = initialize_solo_workspace(SoloConfig(data_dir=tmp_path / "solo-openai", generator=cfg))
    raw_profile = profile.read_text(encoding="utf-8")
    assert "synthetic-openai-token" not in raw_profile
    parsed = json.loads(raw_profile)
    assert parsed["generator_configured"] is True
    assert parsed["generator_server"] == "openai"
    assert parsed["generator_model"] == "gpt-4o"


def test_solo_egress_relay_binds_loopback_omits_secrets_and_blocks_unlisted_host():
    import socket
    from case_intelligence.solo_runtime import SoloEgressRelay

    relay = SoloEgressRelay("https://api.openai.com")
    relay_env = relay._relay_env(43128)
    assert relay_env["EGRESS_PROXY_BIND_HOST"] == "127.0.0.1"
    assert "OPENAI_API_KEY" not in relay_env
    assert "CASE_INTELLIGENCE_GENERATOR_API_KEY" not in relay_env

    with relay as active:
        assert active.proxy_url.startswith("http://127.0.0.1:")
        with socket.create_connection(("127.0.0.1", active.port), timeout=2.0) as sock:
            sock.sendall(b"CONNECT example.invalid:443 HTTP/1.1\r\nHost: example.invalid:443\r\n\r\n")
            response = sock.recv(256)
        assert b"403" in response
    assert relay._process is None


def test_solo_cli_and_installer_external_generator_dry_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-openai-token")
    parser = admin_parser()
    args = parser.parse_args([
        "up",
        "--data-dir",
        str(tmp_path / "up-openai"),
        "--external-generator",
        "openai",
        "--external-generator-model",
        "gpt-4o",
        "--confirm-remote-generator",
        "--dry-run",
    ])
    args.handler(args)
    out = capsys.readouterr().out
    assert "generator=openai:gpt-4o (https://api.openai.com)" in out
    assert "synthetic-openai-token" not in out

    env = {"OPENAI_API_KEY": "synthetic-openai-token", "PATH": ""}
    ok = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "exculpata_install.py"),
            "--solo",
            "--root",
            str(tmp_path / "inst-openai"),
            "--external-generator",
            "openai",
            "--external-generator-model",
            "gpt-4o",
            "--confirm-remote-generator",
            "--dry-run",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "generator=openai:gpt-4o (https://api.openai.com)" in ok.stdout

    missing_consent = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "exculpata_install.py"),
            "--solo",
            "--root",
            str(tmp_path / "inst-denied"),
            "--external-generator",
            "openai",
            "--external-generator-model",
            "gpt-4o",
            "--dry-run",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing_consent.returncode == 1
    assert "--confirm-remote-generator" in (missing_consent.stdout + missing_consent.stderr)


def test_assistant_max_turns_defaults_and_clamping(monkeypatch):
    from types import SimpleNamespace
    from case_intelligence.workbench_assistant import assistant_max_turns

    monkeypatch.delenv("CASE_INTELLIGENCE_ASSISTANT_MAX_TURNS", raising=False)
    assert assistant_max_turns(SimpleNamespace(schema_server="openai")) == 18
    assert assistant_max_turns(SimpleNamespace(schema_server="vllm")) == 12
    assert assistant_max_turns(None) == 12

    monkeypatch.setenv("CASE_INTELLIGENCE_ASSISTANT_MAX_TURNS", "24")
    assert assistant_max_turns(SimpleNamespace(schema_server="vllm")) == 24
    monkeypatch.setenv("CASE_INTELLIGENCE_ASSISTANT_MAX_TURNS", "1")
    assert assistant_max_turns(SimpleNamespace(schema_server="openai")) == 4
    monkeypatch.setenv("CASE_INTELLIGENCE_ASSISTANT_MAX_TURNS", "32")
    assert assistant_max_turns(SimpleNamespace(schema_server="openai")) == 32
    monkeypatch.setenv("CASE_INTELLIGENCE_ASSISTANT_MAX_TURNS", "99")
    assert assistant_max_turns(SimpleNamespace(schema_server="openai")) == 40


def test_seed_solo_demo_matter_meridian_ledger_and_idempotency(tmp_path, monkeypatch, capsys):
    from case_intelligence.case_assistant_tools import MatterToolRuntime
    from case_intelligence.solo_runtime import seed_solo_demo_matter
    from case_intelligence.workbench_assistant import WorkbenchToolBackend

    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    data_dir = tmp_path / "meridian-solo"
    config = SoloConfig(data_dir=data_dir, port=8786, auth_mode="preview", demo="meridian-ledger")
    slug, count = seed_solo_demo_matter(config)
    assert slug is not None and slug.startswith("m-")
    assert count == 14
    # Second call is idempotent and does not duplicate or overwrite existing matters.
    slug2, count2 = seed_solo_demo_matter(config)
    assert slug2 is None and count2 == 0

    from case_intelligence.solo_runtime import sync_solo_production_index

    app = build_solo_app(config)
    with TestClient(app):
        sync_solo_production_index(app)
        bench = app.state.workbench
        matter = bench.workspace.list_matters("development-taylor-morgan")[0]
        assert matter.display_name == "Meridian Coastal Holdings"
        readiness = bench.workspace.matter_readiness(matter.matter_id)
        assert readiness.total_count == 14
        assert readiness.searchable_count == 12
        assert readiness.stored_only_count == 1
        assert readiness.attention_count == 2

        # Verify registered Bates lookup and missing Bates gap detection (DEF000011–DEF000012).
        backend = WorkbenchToolBackend(bench, "development-taylor-morgan")
        runtime = MatterToolRuntime(matter.matter_id, "development-taylor-morgan", backend)
        bates_read = runtime.invoke("read_source", {"bates": "DEF000001"}, call_id="c-bates")
        assert "DEF-000001_charging_summary.txt" in bates_read["source_name"]
        assert "Dorian Vale" in bates_read["pages"][0]["text"]

        prod_overview = runtime.invoke("inspect_production", {}, call_id="c-prod0")
        dat_id = next(lf["document_id"] for lf in prod_overview["load_files"] if lf["source_name"].endswith(".dat"))
        prod = runtime.invoke(
            "inspect_production",
            {"include_gaps": True, "load_file_document_id": dat_id},
            call_id="c-prod",
        )
        assert prod["bates_gaps"]["computed"] is True
        counts = prod["bates_gaps"]["counts"]
        assert (counts.get("missing", 0) + counts.get("possible", 0)) >= 1
        gaps_text = json.dumps(prod["bates_gaps"])
        assert "DEF000011" in gaps_text
        assert "DEF000012" in gaps_text

    parser = admin_parser()
    args = parser.parse_args(["up", "--data-dir", str(tmp_path / "dry-demo"), "--demo", "meridian-ledger", "--dry-run"])
    args.handler(args)
    assert "demo=meridian-ledger" in capsys.readouterr().out


def test_case_assistant_delivers_twelve_prior_history_messages():
    from case_intelligence.case_assistant import AssistantTurn, CaseAssistant
    from case_intelligence.case_assistant_tools import MatterToolRuntime

    captured: list[list[dict[str, object]]] = []

    class _RecordingClient:
        def complete_turn(self, messages, *, tools):
            captured.append([dict(m) for m in messages])
            return AssistantTurn(
                content=json.dumps({
                    "answerable": False,
                    "summary": "No verified findings.",
                    "findings": [],
                    "gaps": [],
                    "competing_accounts": [],
                }),
                tool_calls=(),
            )

    class _EmptyBackend:
        def authorize(self, matter_id, actor_id):
            return True

    runtime = MatterToolRuntime("m-1", "actor-1", _EmptyBackend())
    history = tuple(("user" if i % 2 == 0 else "assistant", f"prior-{i}") for i in range(14))
    CaseAssistant(_RecordingClient()).investigate("Follow-up check", runtime, history=history)
    delivered = [m["content"] for m in captured[0] if m["role"] != "system"]
    assert delivered == [f"prior-{i}" for i in range(2, 14)] + ["Follow-up check"]


def test_egress_relay_packaged_as_single_source_wheel_data_file():
    import tomllib

    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    data_files = pyproject["tool"]["setuptools"]["data-files"]
    assert data_files["share/exculpata/egress-proxy"] == ["deploy/egress-proxy/proxy.py"]
    assert (ROOT / "deploy" / "egress-proxy" / "proxy.py").is_file()
    assert not list((ROOT / "src" / "case_intelligence").rglob("proxy.py"))
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY deploy/egress-proxy/proxy.py ./deploy/egress-proxy/proxy.py" in dockerfile


class _FakePackagePath:
    def __init__(self, rel: str) -> None:
        self._path = Path(rel)

    @property
    def parts(self) -> tuple[str, ...]:
        return self._path.parts

    @property
    def stem(self) -> str:
        return self._path.stem

    @property
    def suffix(self) -> str:
        return self._path.suffix


class _FakeDist:
    def __init__(self, site_root: Path) -> None:
        self._site_root = site_root
        self.files = [_FakePackagePath("../../../share/exculpata/egress-proxy/proxy.py")]

    def locate_file(self, entry: _FakePackagePath) -> Path:
        return self._site_root / entry._path

    def lookup(self, _name: str) -> _FakeDist:
        return self


def test_proxy_script_path_resolves_non_editable_wheel_install_and_boots_relay(tmp_path, monkeypatch):
    import importlib.metadata
    import shutil
    import socket
    import sysconfig

    from case_intelligence import solo_runtime

    # Simulate a non-editable wheel layout where __file__ lives in site-packages
    # without a sibling deploy/egress-proxy/proxy.py checkout directory.
    fake_site = tmp_path / "venv" / "lib" / "python3.12" / "site-packages" / "case_intelligence"
    fake_site.mkdir(parents=True)
    fake_module = fake_site / "solo_runtime.py"
    fake_module.write_text("# synthetic non-editable layout sentinel\n", encoding="utf-8")

    packaged_dir = tmp_path / "venv" / "share" / "exculpata" / "egress-proxy"
    packaged_dir.mkdir(parents=True)
    packaged_proxy = packaged_dir / "proxy.py"
    shutil.copyfile(ROOT / "deploy" / "egress-proxy" / "proxy.py", packaged_proxy)

    fake_dist = _FakeDist(fake_site.parent)
    monkeypatch.setattr(solo_runtime, "__file__", str(fake_module))
    monkeypatch.setattr(importlib.metadata, "distribution", fake_dist.lookup)
    monkeypatch.setattr(sysconfig, "get_path", lambda name: str(tmp_path / "other-prefix"))

    resolved = solo_runtime._proxy_script_path()
    assert resolved == packaged_proxy.resolve()

    # Verify sysconfig data-path fallback when distribution metadata is absent.
    def _missing_dist(name: str):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "distribution", _missing_dist)
    monkeypatch.setattr(sysconfig, "get_path", lambda name: str(tmp_path / "venv"))
    assert solo_runtime._proxy_script_path() == packaged_proxy

    # Verify fail-closed error when neither checkout nor packaged relay exists.
    monkeypatch.setattr(sysconfig, "get_path", lambda name: str(tmp_path / "empty-prefix"))
    with pytest.raises(RuntimeError, match="Bounded CONNECT egress relay script not found"):
        solo_runtime._proxy_script_path()

    # Boot the actual SoloEgressRelay from the packaged path and verify it enforces CONNECT allowlist.
    monkeypatch.setattr(sysconfig, "get_path", lambda name: str(tmp_path / "venv"))
    monkeypatch.setattr(
        solo_runtime.SoloEgressRelay,
        "_relay_env",
        lambda self, port: {
            "PYTHONPATH": str(ROOT / "src"),
            "GENERATOR_EGRESS_URL": self.target_url,
            "GENERATOR_EGRESS_PINS": self.egress_pins,
            "EGRESS_PROXY_BIND_HOST": solo_runtime.LOOPBACK_HOST,
            "EGRESS_PROXY_BIND_PORT": str(port),
        },
    )
    with solo_runtime.SoloEgressRelay("https://api.openai.com") as relay:
        with socket.create_connection((solo_runtime.LOOPBACK_HOST, relay.port), timeout=2.0) as sock:
            sock.sendall(b"CONNECT example.invalid:443 HTTP/1.1\r\nHost: example.invalid:443\r\n\r\n")
            response = sock.recv(256)
        assert response.startswith(b"HTTP/1.1 403 ")


def test_solo_workspace_fails_closed_when_permissions_cannot_be_secured(tmp_path, monkeypatch):
    import os
    import stat

    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")

    # 1. os.chmod raising PermissionError must fail closed before writing solo-profile.json or workbench.sqlite.
    denied_dir = tmp_path / "unowned-dir"
    denied_dir.mkdir(mode=0o755)
    real_chmod = os.chmod

    def _deny_chmod(path, mode, *args, **kwargs):
        if Path(path).resolve() == denied_dir.resolve():
            raise PermissionError("operation not permitted")
        return real_chmod(path, mode, *args, **kwargs)

    monkeypatch.setattr(os, "chmod", _deny_chmod)
    denied_cfg = SoloConfig(data_dir=denied_dir, port=8786, auth_mode="preview")
    with pytest.raises(PermissionError, match="0700"):
        initialize_solo_workspace(denied_cfg)
    assert not (denied_dir / "solo-profile.json").exists()
    with pytest.raises(PermissionError, match="0700"):
        build_solo_app(denied_cfg)
    assert not (denied_dir / "workbench.sqlite").exists()

    # 2. If chmod silently leaves group/world permission bits open on POSIX, stat verification still fails closed.
    if os.name == "posix":
        leaky_dir = tmp_path / "leaky-dir"
        leaky_dir.mkdir()
        real_chmod(leaky_dir, 0o755)

        def _noop_chmod(path, mode, *args, **kwargs):
            if Path(path).resolve() == leaky_dir.resolve():
                return None
            return real_chmod(path, mode, *args, **kwargs)

        monkeypatch.setattr(os, "chmod", _noop_chmod)
        leaky_cfg = SoloConfig(data_dir=leaky_dir, port=8786, auth_mode="preview")
        with pytest.raises(PermissionError, match="0700"):
            initialize_solo_workspace(leaky_cfg)
        assert not (leaky_dir / "solo-profile.json").exists()

    # 3. Normal owner-owned directory succeeds and enforces mode 0700.
    monkeypatch.setattr(os, "chmod", real_chmod)
    ok_dir = tmp_path / "owner-dir"
    ok_dir.mkdir(mode=0o755)
    real_chmod(ok_dir, 0o755)
    profile = initialize_solo_workspace(SoloConfig(data_dir=ok_dir, port=8786, auth_mode="preview"))
    assert profile.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(ok_dir.stat().st_mode) == 0o700


