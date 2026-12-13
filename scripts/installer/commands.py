"""Compose isolation, private command logs and bounded process supervision."""
from __future__ import annotations

import codecs
import os
import re
import secrets
import shutil
import stat
import subprocess
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Iterable, Mapping, Sequence
from installer_terminal import Console, DockerActivity, format_elapsed, terminal_text
from case_intelligence.compat_env import env as _env
from case_intelligence.legacy_names import CURRENT_ENV_PREFIX, LEGACY_ENV_PREFIX, LEGACY_STEM, name_value
from case_intelligence.generator_config import bundled_generator, generator_pins, validate_generator_url
from installer import PROJECT, node_paths, private_files


def _media_relay_environment(application: Mapping[str, str], *, maintenance: bool) -> dict[str, str]:
    from case_intelligence.retrieval_endpoint_config import configured_endpoint
    result = {}
    for role, capability in (("ASR", "transcription"), ("ALIGNMENT", "alignment"),
                             ("TRANSLATION", "translation"), ("DIARIZATION", "speaker labeling")):
        try:
            endpoint = configured_endpoint(role, application)
        except ValueError:
            if not maintenance:
                raise RuntimeError(f"Invalid saved {capability} settings. Check CASE_INTELLIGENCE_{role}_ configuration.") from None
            endpoint = None
        result[role + "_EGRESS_URL"] = endpoint.url if endpoint else ""
        result[role + "_EGRESS_PINS"] = application.get(f"CASE_INTELLIGENCE_{role}_EGRESS_PINS", "") if endpoint else ""
    return result


def _compose_environment(command: Sequence[str], environment: Mapping[str, str] | None = None) -> dict[str, str] | None:
    """Saved node coordinates must beat unrelated shell naming overrides."""
    if list(command[:2]) != ["docker", "compose"] or "--env-file" not in command:
        return dict(environment) if environment is not None else None
    saved = private_files._dotenv(Path(command[command.index("--env-file") + 1]))
    for suffix in ("OIDC_ISSUER", "OIDC_EGRESS_PINS"):
        _env(suffix, environ=saved)
    result = dict(os.environ if environment is None else environment)
    for key in tuple(result):
        if key.startswith((f"{LEGACY_ENV_PREFIX}", CURRENT_ENV_PREFIX)) or key in {"COMPOSE_PROJECT_NAME", "COMPOSE_PROFILES"}:
            result.pop(key)
    result.pop("CASE_INTELLIGENCE_RETRIEVAL_WORKER_URL", None)
    # Compose defaults changed for new checkouts; older nodes may omit these.
    for suffix in ("COMPOSE_PROJECT", "IMAGE_NAMESPACE"):
        result = dict(result, **{name_value("environment", suffix=suffix): _env(f"{LEGACY_ENV_PREFIX}{suffix}", f"{LEGACY_STEM}", environ=saved)})
    # Select one complete application file; never merge old and new settings.
    # Explicit saved names remain authoritative, including a missing file (which
    # Compose must report). Unrelated shell values were removed above.
    config = Path(_env(f"{LEGACY_ENV_PREFIX}CONFIG_ROOT", "", environ=saved))
    result = dict(result, **{name_value("environment", suffix="APP_ENV_FILE"): node_paths._selected_app_env(config, saved).name})
    # Share only destination URLs and pins. Never give the relay the application's
    # env_file, CA, client secret or secrets mount; TLS stays end-to-end.
    selected = node_paths._selected_app_env(config, saved)
    application = private_files._dotenv(selected, literal_keys={
        "CASE_INTELLIGENCE_AUTH_MODE", "CASE_INTELLIGENCE_OIDC_ISSUER",
        "CASE_INTELLIGENCE_OIDC_EGRESS_PINS",
    }) if selected.is_file() else {}
    result = dict(result, OIDC_EGRESS_ISSUER=(
        application.get("CASE_INTELLIGENCE_OIDC_ISSUER", "")
        if application.get("CASE_INTELLIGENCE_AUTH_MODE", "").strip().lower() == "oidc" else ""
    ))
    result = dict(result, OIDC_EGRESS_PINS=(
        application.get("CASE_INTELLIGENCE_OIDC_EGRESS_PINS", "")
        if application.get("CASE_INTELLIGENCE_AUTH_MODE", "").strip().lower() == "oidc" else ""
    ))
    from case_intelligence.retrieval_endpoints import relay_environment
    maintenance = _compose_action(command) in {"ps", "logs", "stop", "down"}
    try:
        retrieval = relay_environment(application)
    except ValueError as exc:
        if not maintenance:
            raise RuntimeError(f"Invalid saved retrieval egress configuration: {exc}") from None
        retrieval = relay_environment({})
    result = dict(result, **retrieval)
    media = _media_relay_environment(application, maintenance=maintenance)
    result = dict(result, **media)
    allowed_generator_hosts = application.get("CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS", "").strip()
    if allowed_generator_hosts:
        if "$" in allowed_generator_hosts or any(ord(c) < 32 for c in allowed_generator_hosts):
            if not maintenance:
                raise RuntimeError("Invalid saved generator allowed hosts configuration")
        else:
            result = dict(result, **{name_value("environment", suffix="GENERATOR_ALLOWED_HOSTS"): allowed_generator_hosts})
    generator = application.get("CASE_INTELLIGENCE_GENERATOR_URL", "")
    pins = application.get("CASE_INTELLIGENCE_GENERATOR_EGRESS_PINS", "")
    try:
        if generator:
            generator = validate_generator_url(generator.strip())
        if generator and not bundled_generator(generator):
            generator_pins(pins, generator)
            result = dict(result, GENERATOR_EGRESS_URL=generator, GENERATOR_EGRESS_PINS=pins)
        else:
            if pins:
                raise RuntimeError("Generator pins require an external HTTPS URL")
            result = dict(result, GENERATOR_EGRESS_URL="", GENERATOR_EGRESS_PINS="")
    except (ValueError, RuntimeError) as exc:
        if not maintenance:
            if isinstance(exc, RuntimeError):
                raise
            raise RuntimeError(f"Invalid saved generator egress configuration: {exc}") from exc
        result = dict(result, GENERATOR_EGRESS_URL="", GENERATOR_EGRESS_PINS="")
    return result


def _compose_action(command: Sequence[str]) -> str | None:
    if list(command[:2]) != ["docker", "compose"]:
        return None
    index = 2
    while index < len(command) and command[index] in {"--env-file", "-f", "--profile"}:
        index += 2
    return command[index] if index < len(command) else None


def _compose_output_action(command: Sequence[str]) -> str | None:
    action = _compose_action(command)
    # Credential consumers, model license plans, and diagnostic query output
    # retain their existing stream/capture contract and never enter build logs.
    return action if action in {"build", "up", "stop", "start"} else None


@contextmanager
def _build_log(root: Path, action: str):
    """Open a new owner-only log through validated, held directory descriptors."""
    state = root / "state"
    if (not state.is_absolute() or not node_paths._storage_path_text_valid(state)
            or state.resolve().is_relative_to(PROJECT.resolve())):
        raise RuntimeError("Build logs require a node state directory outside the checkout")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    directory = os.open("/", flags)
    try:
        for component in state.parts[1:]:
            parent = os.fstat(directory)
            if parent.st_uid not in {0, os.geteuid()} or (
                    parent.st_mode & 0o022 and not parent.st_mode & stat.S_ISVTX):
                raise RuntimeError("Build log directory ancestry is unsafe")
            child = os.open(component, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        metadata = os.fstat(directory)
        if metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) != 0o700:
            raise RuntimeError("Build log state directory must be owner-only mode 0700")
        filename = f"installer-{action}-{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}-{secrets.token_hex(4)}.log"
        descriptor = os.open(filename, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=directory)
        with os.fdopen(descriptor, "w+b") as stream:
            os.fchmod(stream.fileno(), 0o600)
            yield state / filename, stream
    finally:
        os.close(directory)


def _compose_build_targets(command: Sequence[str]) -> tuple[str, ...]:
    """Service names after `docker compose build`. Empty when the set is unknown."""
    if _compose_output_action(command) != "build":
        return ()
    index = 2
    while index < len(command) and command[index] in {"--env-file", "-f", "--profile"}:
        index += 2
    if index >= len(command) or command[index] != "build":
        return ()
    targets: list[str] = []
    pending_value = False
    valued = {"--build-arg", "--progress", "--ssh", "--secret", "--builder"}
    for token in command[index + 1:]:
        if pending_value:
            pending_value = False
            continue
        if token in valued:
            pending_value = True
            continue
        if token.startswith("-"):
            continue
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", token):
            targets.append(token)
    return tuple({target: None for target in targets})


def _progress_counts(activity: DockerActivity) -> tuple[object, ...]:
    """Image and build-step totals. Layer text is not part of this count."""
    return (tuple(activity.built), activity.build_current, activity.build_total)


def _follow_docker_log(path: Path, stop: threading.Event, console: Console,
                       status: dict[str, str], targets: tuple[str, ...]) -> None:
    """Read the private log as Docker writes it and publish an honest summary."""
    activity = DockerActivity(targets)
    started = time.monotonic()
    last_emit: float | None = None
    last_counts = _progress_counts(activity)
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    pending = ""

    def publish(text: str, now: float) -> None:
        nonlocal last_emit, last_counts
        if console.animation:
            return
        console.progress_event(text)
        last_emit = now
        last_counts = _progress_counts(activity)

    try:
        with open(path, "rb", buffering=0) as reader:
            while True:
                chunk = reader.read(65536)
                if chunk:
                    pending += decoder.decode(chunk)
                elif stop.is_set():
                    pending += decoder.decode(b"", final=True)
                pieces = re.split(r"[\r\n]+", pending)
                pending = pieces.pop() if pieces else ""
                if len(pending) > 65536:
                    pending = pending[-4096:]
                for piece in pieces:
                    updated = activity.observe(piece)
                    if not updated:
                        continue
                    now = time.monotonic()
                    elapsed = format_elapsed(now - started)
                    status["elapsed"] = elapsed
                    status["detail"] = updated
                    counts = _progress_counts(activity)
                    # Layer and container lines can arrive in a burst. Counts stay visible.
                    if counts != last_counts or last_emit is None or now - last_emit >= 5:
                        publish(f"{elapsed} {updated}", now)
                now = time.monotonic()
                elapsed = format_elapsed(now - started)
                status["elapsed"] = elapsed
                status["detail"] = activity.summary()
                due = (last_emit is None and now - started >= 5) or (
                    last_emit is not None and now - last_emit >= 5
                )
                if due:
                    publish(f"{elapsed} {status['detail']}", now)
                if not chunk:
                    if stop.is_set():
                        break
                    stop.wait(0.2)
    except OSError:
        return


def _run_logged(console: Console, command: Sequence[str], action: str,
                environment: Mapping[str, str] | None, check: bool) -> subprocess.CompletedProcess[str]:
    root = Path(command[command.index("--env-file") + 1]).parent
    with ExitStack() as cleanup:
        try:
            path, stream = cleanup.enter_context(_build_log(root, action))
        except (OSError, RuntimeError) as exc:
            # Only setup is guarded: never retry a child that has already run.
            # Keep the old inherited-FD contract; no pipe or insecure log file.
            reason = exc.strerror if isinstance(exc, OSError) else str(exc)
            console.note(f"Private Docker log unavailable ({terminal_text(reason or 'filesystem error')}); "
                         "streaming output directly without a retained log", force=True)
            result = subprocess.run(command, cwd=PROJECT, env=environment, text=True, check=False)
            if result.returncode:
                console.warn(f"Docker {action} failed (exit {result.returncode}); "
                             "output streamed above; no log was retained", force=True)
                if check:
                    raise subprocess.CalledProcessError(result.returncode, command)
            return result
        console.note(f"Full Docker output :: {path}")
        status = {"elapsed": "0s", "detail": DockerActivity(_compose_build_targets(command)).summary()}
        stop = threading.Event()
        follower = threading.Thread(
            target=_follow_docker_log,
            args=(path, stop, console, status, _compose_build_targets(command)),
            daemon=True,
        )
        follower.start()
        try:
            with console.progress(f"Docker {action}; full output stays in the private log", status):
                result = subprocess.run(command, cwd=PROJECT, env=environment,
                                        stdout=stream, stderr=subprocess.STDOUT, text=True, check=False)
        finally:
            stop.set()
            follower.join(timeout=5)
        if result.returncode:
            console.warn(f"Docker {action} failed (exit {result.returncode}); log tail :: {path}", force=True)
            try:
                # Bound memory even when a tool emits an enormous unterminated line.
                stream.seek(0, os.SEEK_END)
                length = stream.tell()
                stream.seek(max(0, length - 65536))
                tail = stream.read().decode("utf-8", errors="replace").splitlines()[-40:]
                for line in tail:
                    console.line("    " + terminal_text(line), force=True)
            except OSError:
                console.warn("Could not read the retained log tail; inspect the private log directly", force=True)
            console.note(f"Full Docker output :: {path}", force=True)
            if check:
                raise subprocess.CalledProcessError(result.returncode, command)
        else:
            console.ok(f"Docker {action} complete :: {path}")
        return result


def _run(
    console: Console,
    command: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    input_value: str | None = None,
    check: bool = True,
    capture: bool = False,
    dry_run: bool = False,
) -> subprocess.CompletedProcess[str]:
    safe = " ".join(command)
    console.note(f"exec :: {safe}")
    if dry_run:
        return subprocess.CompletedProcess(command, 0, "", "")
    environment = _compose_environment(command, env)
    action = _compose_output_action(command)
    if list(command[:2]) == ["docker", "compose"] and (not console.color or action):
        # Plain mode also governs Compose's own terminal effects, including
        # credential consumers whose output must never enter the build log.
        # Logged commands need plain child output even on an animated console.
        environment = dict(os.environ if environment is None else environment)
        environment.update(NO_COLOR="1", COMPOSE_ANSI="never",
                           COMPOSE_PROGRESS="plain", BUILDKIT_PROGRESS="plain")
    if action and not capture and input_value is None and "--env-file" in command:
        return _run_logged(console, command, action, environment, check)
    return subprocess.run(
        command,
        cwd=PROJECT,
        env=environment,
        input=input_value,
        text=True,
        check=check,
        capture_output=capture,
    )


def _require(command: str) -> str:
    value = shutil.which(command)
    if value is None:
        raise RuntimeError(f"required command is unavailable: {command}")
    return value


def _compose(
    root: Path,
    profiles: Iterable[str],
    *,
    release: Path | None = None,
    auth: str | None = None,
    local_accounts: bool | None = None,
) -> list[str]:
    if local_accounts is None:
        try:
            record, _ = node_paths._installed_release(root)
            local_accounts = bool(record.get("local_account_management", False))
        except RuntimeError:
            local_accounts = False
    if release is None:
        try:
            installation, release = node_paths._installed_release(root)
            auth = auth or str(installation.get("auth", ""))
        except RuntimeError:
            release = PROJECT
    command = [
        "docker",
        "compose",
        "--env-file",
        str(root / "compose.env"),
        "-f",
        str(release / "compose.yaml"),
    ]
    if auth == "kerberos":
        command.extend(("-f", str(release / "compose.kerberos.yaml")))
    if local_accounts:
        command.extend(("-f", str(release / "compose.local-accounts.yaml")))
    for profile in profiles:
        command.extend(("--profile", profile))
    return command
