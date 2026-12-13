"""Synthetic runner failures must not produce a green browser CI result."""

from __future__ import annotations

from case_intelligence.legacy_names import (
    LEGACY_ENV_PREFIX,
)

from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time
from types import SimpleNamespace
import zipfile
from unittest.mock import Mock, PropertyMock

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_browser_scripts_use_guarded_staleness_wait():
    allowed = {}
    _assert_staleness_exceptions_unexpired(allowed)
    counts = {
        path.name: count
        for path in sorted([*ROOT.glob('scripts/browser*.py'), *ROOT.glob('scripts/browser_acceptance/**/*.py')])
        if path.name != 'browser_navigation.py'
        if (count := path.read_text().count('EC.staleness_of('))
    }
    assert counts == allowed, (
        'Browser staleness counts changed; use browser_navigation.wait_for_replacement. '
        f'Expected {allowed}, found {counts}'
    )


def _assert_staleness_exceptions_unexpired(allowed):
    assert not allowed or datetime.now(timezone.utc) < datetime(2026, 11, 20, tzinfo=timezone.utc), (
        'Browser staleness exceptions expire on 2026-11-20 UTC. '
        'Use browser_navigation.wait_for_replacement. Tracker: '
        'https://github.com/Exculpata/exculpata/issues/353'
    )


@pytest.mark.parametrize('instant, expired', [
    (datetime(2026, 11, 19, 23, 59, 59, 999999, tzinfo=timezone.utc), False),
    (datetime(2026, 11, 20, tzinfo=timezone.utc), True),
    (datetime(2026, 11, 21, tzinfo=timezone.utc), True),
])
def test_browser_staleness_exceptions_expire_at_utc_boundary(monkeypatch, instant, expired):
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is timezone.utc
            return instant

    monkeypatch.setattr(sys.modules[__name__], 'datetime', FrozenDatetime)
    _assert_staleness_exceptions_unexpired({})
    if expired:
        with pytest.raises(AssertionError) as failure:
            _assert_staleness_exceptions_unexpired({'synthetic.py': 1})
        message = str(failure.value)
        assert '2026-11-20 UTC' in message
        assert 'https://github.com/Exculpata/exculpata/issues/353' in message
        assert 'browser_navigation.wait_for_replacement' in message
    else:
        _assert_staleness_exceptions_unexpired({'synthetic.py': 1})


def test_empty_staleness_allowlist_does_not_read_clock(monkeypatch):
    class UnavailableDatetime:
        @classmethod
        def now(cls, tz=None):
            raise AssertionError('Empty allowlist must not read the clock')

    monkeypatch.setattr(sys.modules[__name__], 'datetime', UnavailableDatetime)
    _assert_staleness_exceptions_unexpired({})


@pytest.fixture
def runner():
    spec = importlib.util.spec_from_file_location('browser_acceptance_runner', ROOT / 'scripts/run-browser-acceptance.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_journey_names_keep_chrome_socket_paths_short(runner):
    # Each journey's TMPDIR is <scratch>/<name>/tmp, and Chrome's SingletonSocket
    # path under it must stay within the Unix socket path limit.
    names = [row[0] for row in runner.JOURNEYS]
    assert all(len(name) <= 16 for name in names), names


@pytest.fixture(params=['intake-receipts', 'source-roles'])
def refresh_script(monkeypatch, request):
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    spec = importlib.util.spec_from_file_location('browser_refresh', ROOT / f'scripts/browser-accept-{request.param}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('detachment', ['stale', 'inspector'])
def test_refresh_waits_for_replacement_document_and_complete_load(refresh_script, detachment):
    from selenium.common.exceptions import StaleElementReferenceException, WebDriverException
    from selenium.webdriver.support.ui import WebDriverWait

    driver = Mock()
    previous = driver.find_element.return_value
    error = (StaleElementReferenceException() if detachment == 'stale' else
             WebDriverException('Node with given id does not belong to the document'))
    previous.is_enabled.side_effect = [True, error]
    driver.execute_script.side_effect = ['loading', 'complete']
    refresh_script.refresh_page(driver, WebDriverWait(driver, 1, poll_frequency=.001))
    driver.refresh.assert_called_once_with()
    assert previous.is_enabled.call_count == 2
    assert driver.execute_script.call_count == 2


def test_refresh_preserves_unexpected_driver_failures(refresh_script):
    from selenium.common.exceptions import WebDriverException
    from selenium.webdriver.support.ui import WebDriverWait

    driver = Mock()
    driver.find_element.return_value.is_enabled.side_effect = WebDriverException('Unexpected inspector failure')
    with pytest.raises(WebDriverException, match='Unexpected inspector failure'):
        refresh_script.refresh_page(driver, WebDriverWait(driver, 1, poll_frequency=.001))
    driver.execute_script.assert_not_called()


@pytest.mark.parametrize('stalled_document', ['old', 'new'])
def test_refresh_fails_when_navigation_does_not_finish(refresh_script, stalled_document):
    from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
    from selenium.webdriver.support.ui import WebDriverWait

    driver = Mock()
    if stalled_document == 'new':
        driver.find_element.return_value.is_enabled.side_effect = StaleElementReferenceException()
    driver.execute_script.return_value = 'loading'
    with pytest.raises(TimeoutException):
        refresh_script.refresh_page(driver, WebDriverWait(driver, .01, poll_frequency=.001))
    if stalled_document == 'old':
        driver.execute_script.assert_not_called()


def receipt(path, **values):
    path.write_text(json.dumps({'passed': True, 'synthetic_only': True,
        'checks': ['Generated check'] * 20, **values}))


@pytest.fixture(params=['context', 'source_roles'])
def context_script(monkeypatch, request):
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    filename, action = ('browser-accept-matter-context.py', 'activate_context_action') if request.param == 'context' else (
        'browser-accept-source-roles.py', 'activate_role_action')
    spec = importlib.util.spec_from_file_location('browser_' + request.param, ROOT / 'scripts' / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.activate = getattr(module, action)
    return module


@pytest.mark.parametrize('detachment', ['stale', 'inspector'])
def test_context_activation_waits_for_detachment_and_complete_load(context_script, detachment):
    from selenium.common.exceptions import StaleElementReferenceException, WebDriverException
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.support.ui import WebDriverWait

    driver, element = Mock(), Mock()
    error = (StaleElementReferenceException() if detachment == 'stale' else WebDriverException(
        'unknown error: unhandled inspector error: {"code":-32000,"message":"Node with given id does not belong to the document"}'))
    element.is_enabled.side_effect = [True, error]
    driver.execute_script.side_effect = ['loading', 'complete']
    context_script.activate(driver, WebDriverWait(driver, 1, poll_frequency=.001), element)
    element.send_keys.assert_called_once_with(Keys.ENTER)
    assert element.is_enabled.call_count == 2
    assert driver.execute_script.call_count == 2


@pytest.mark.parametrize('phase', ['activation', 'detachment', 'readiness'])
def test_context_activation_propagates_unexpected_driver_errors(context_script, phase):
    from selenium.common.exceptions import StaleElementReferenceException, WebDriverException
    from selenium.webdriver.support.ui import WebDriverWait

    driver, element = Mock(), Mock()
    element.is_enabled.side_effect = StaleElementReferenceException()
    target = {'activation': element.send_keys, 'detachment': element.is_enabled,
              'readiness': driver.execute_script}[phase]
    target.side_effect = WebDriverException('Unexpected inspector failure')
    with pytest.raises(WebDriverException, match='Unexpected inspector failure'):
        context_script.activate(driver, WebDriverWait(driver, 1, poll_frequency=.001), element)
    assert element.send_keys.call_count == 1
    if phase == 'activation':
        element.is_enabled.assert_not_called()
    if phase != 'readiness':
        driver.execute_script.assert_not_called()


@pytest.mark.parametrize('stalled_document', ['old', 'new'])
def test_context_activation_fails_when_navigation_does_not_finish(context_script, stalled_document):
    from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
    from selenium.webdriver.support.ui import WebDriverWait

    driver, element = Mock(), Mock()
    if stalled_document == 'new':
        element.is_enabled.side_effect = StaleElementReferenceException()
    driver.execute_script.return_value = 'loading'
    with pytest.raises(TimeoutException):
        context_script.activate(driver, WebDriverWait(driver, .01, poll_frequency=.001), element)
    assert element.send_keys.call_count == 1
    if stalled_document == 'old':
        driver.execute_script.assert_not_called()


@pytest.fixture
def one_box_script(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    spec = importlib.util.spec_from_file_location('browser_one_box', ROOT / 'scripts/browser-accept-one-box.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('phase', ['lookup', 'visibility', 'text'])
def test_one_box_destination_refinds_reason_after_replacement(one_box_script, phase):
    from selenium.common.exceptions import StaleElementReferenceException
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait

    driver, retiring, current = Mock(), Mock(), Mock(text='Synthetic route reason')
    # The retiring page looks ready, then completion reloads it during the read.
    driver.execute_script.side_effect = [True, False, True]
    driver.find_element.side_effect = [retiring, current]
    if phase == 'lookup':
        driver.find_element.side_effect = [StaleElementReferenceException(), current]
    elif phase == 'visibility':
        retiring.is_displayed.side_effect = StaleElementReferenceException()
    else:
        type(retiring).text = PropertyMock(side_effect=StaleElementReferenceException())
    one_box_script.wait_for_destination(WebDriverWait(driver, 1, poll_frequency=.001),
        '/matters/synthetic', 'Synthetic route reason')
    assert driver.execute_script.call_count == 3
    assert driver.find_element.call_count == 2
    assert all(call.args == (By.CSS_SELECTOR, '.one-box-route-reason')
        for call in driver.find_element.call_args_list)
    current.is_displayed.assert_called_once_with()


@pytest.mark.parametrize('failure', ['hidden', 'wrong text', 'driver error'])
def test_one_box_destination_preserves_failures(one_box_script, failure):
    from selenium.common.exceptions import WebDriverException
    from selenium.webdriver.support.ui import WebDriverWait

    driver = Mock()
    driver.execute_script.return_value = True
    element = driver.find_element.return_value
    element.is_displayed.return_value = failure != 'hidden'
    element.text = 'Synthetic route reason' if failure == 'hidden' else 'Wrong route reason'
    error = AssertionError
    if failure == 'driver error':
        type(element).text = PropertyMock(side_effect=WebDriverException('invalid session id'))
        error = WebDriverException
    with pytest.raises(error):
        one_box_script.wait_for_destination(WebDriverWait(driver, 1, poll_frequency=.001),
            '/matters/synthetic', 'Synthetic route reason')
    assert driver.find_element.call_count == 1


@pytest.mark.parametrize('failure', ['not ready', 'always stale'])
def test_one_box_destination_retains_wait_deadline(one_box_script, failure, monkeypatch):
    from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
    from selenium.webdriver.support import wait

    elapsed = 0.0

    def advance_clock(seconds):
        nonlocal elapsed
        elapsed += seconds

    monkeypatch.setattr(wait, 'time', SimpleNamespace(monotonic=lambda: elapsed, sleep=advance_clock))

    driver = Mock()
    driver.execute_script.return_value = failure == 'always stale'
    type(driver.find_element.return_value).text = PropertyMock(side_effect=StaleElementReferenceException())
    with pytest.raises(TimeoutException):
        one_box_script.wait_for_destination(wait.WebDriverWait(driver, 3, poll_frequency=2),
            '/matters/synthetic', 'Synthetic route reason')
    assert driver.execute_script.call_count == 3
    if failure == 'not ready':
        driver.find_element.assert_not_called()
    else:
        assert driver.find_element.call_count == 3


def test_pins_match_browser_driver_version_and_official_archives(runner):
    for name in ('linux64', 'mac-arm64'):
        version, pins = runner.browser_pins(name)
        assert set(pins) == {'chrome', 'chromedriver'}
        assert all(f'/{version}/{name}/' in pin['url'] for pin in pins.values())


def test_mismatched_download_is_rejected_before_extraction(runner, tmp_path, monkeypatch):
    archive = tmp_path / 'chrome-linux64.zip'
    archive.write_bytes(b'Generated corrupt browser download')
    monkeypatch.setattr(runner, 'browser_pins', lambda _: ('1.2.3.4', {
        'chrome': {'sha256': '0' * 64}, 'chromedriver': {'sha256': '0' * 64}}))
    monkeypatch.setattr(runner, 'extract_archive', lambda *_: pytest.fail('Unverified archive was extracted'))
    with pytest.raises(ValueError, match='SHA-256 mismatch'):
        runner.install_browser(tmp_path, 'linux64', tmp_path)


def test_archive_verification_also_applies_to_offline_copies(runner, tmp_path):
    archive = tmp_path / 'generated.zip'
    archive.write_bytes(b'Generated fixed archive bytes')
    runner.verify_archive(archive, hashlib.sha256(archive.read_bytes()).hexdigest())
    link = tmp_path / 'linked.zip'
    link.symlink_to(archive)
    with pytest.raises(ValueError, match='regular file'):
        runner.verify_archive(link, hashlib.sha256(archive.read_bytes()).hexdigest())


@pytest.mark.parametrize('name,target', [('../escaped', None), ('/escaped', None), ('link', '../../escaped')])
def test_archive_paths_cannot_escape_scratch(runner, tmp_path, name, target):
    archive = tmp_path / 'generated.zip'
    with zipfile.ZipFile(archive, 'w') as bundle:
        entry = zipfile.ZipInfo(name)
        entry.external_attr = ((stat.S_IFLNK | 0o777) if target else (stat.S_IFREG | 0o644)) << 16
        bundle.writestr(entry, target or 'Generated bytes')
    with pytest.raises(ValueError, match='Unsafe browser archive'):
        runner.extract_archive(archive, tmp_path / 'extracted')
    assert not (tmp_path / 'escaped').exists()


def test_safe_framework_links_and_executable_modes_are_preserved(runner, tmp_path):
    archive = tmp_path / 'generated.zip'
    with zipfile.ZipFile(archive, 'w') as bundle:
        entry = zipfile.ZipInfo('Versions/A/generated')
        entry.external_attr = (stat.S_IFREG | 0o755) << 16
        bundle.writestr(entry, 'Generated executable bytes')
        entry = zipfile.ZipInfo('Versions/Current')
        entry.external_attr = (stat.S_IFLNK | 0o777) << 16
        bundle.writestr(entry, 'A')
    root = tmp_path / 'extracted'
    runner.extract_archive(archive, root)
    assert (root / 'Versions/Current/generated').read_text() == 'Generated executable bytes'
    assert (root / 'Versions/A/generated').stat().st_mode & 0o111


@pytest.mark.parametrize('kind', ['missing', 'malformed', 'failed', 'not_synthetic', 'empty', 'truncated', 'symlink'])
def test_receipt_validation_fails_closed(runner, tmp_path, kind):
    path = tmp_path / 'receipt.json'
    if kind != 'missing':
        receipt(path)
    if kind == 'malformed':
        path.write_text('{')
    elif kind == 'failed':
        receipt(path, passed=False)
    elif kind == 'not_synthetic':
        receipt(path, synthetic_only=False)
    elif kind == 'empty':
        receipt(path, checks=[])
    elif kind == 'truncated':
        receipt(path, checks=['Generated incomplete check'])
    elif kind == 'symlink':
        source = tmp_path / 'real.json'
        path.rename(source)
        path.symlink_to(source)
    with pytest.raises((ValueError, OSError)):
        runner.check_receipt(path, 11)


def test_dusk_receipt_requires_expanded_contrast_coverage(runner, tmp_path):
    minimum = next(row[3] for row in runner.JOURNEYS if row[0] == 'dusk')
    path = tmp_path / 'receipt.json'
    # The complete preceding journey had 73 checks, without the new palette coverage.
    receipt(path, checks=['Synthetic preceding check'] * 73)
    with pytest.raises(ValueError, match='missing required checks'):
        runner.check_receipt(path, minimum)


def test_artifacts_are_bounded_allowlisted_and_exclude_runtime_and_downloads(runner, tmp_path, monkeypatch):
    raw = tmp_path / 'raw'
    raw.mkdir()
    receipt(raw / 'receipt.json')
    (raw / 'runtime.sqlite').write_text('Generated runtime')
    (raw / 'downloads').mkdir()
    (raw / 'downloads/final.zip').write_text('Generated bundle')
    (raw / 'failure.html').symlink_to(raw / 'runtime.sqlite')
    (raw / 'failure.png').write_bytes(b'x' * 1000)
    log = tmp_path / 'raw.log'
    log.write_bytes(b'x' * 2000)
    monkeypatch.setattr(runner, 'MAX_FILE_BYTES', 500)
    monkeypatch.setattr(runner, 'MAX_LOG_BYTES', 100)
    output = tmp_path / 'output'
    remaining, omitted = runner.collect_artifacts(raw, output, log, 900)
    assert set(path.name for path in output.iterdir()) == {'receipt.json', 'journey.log'}
    assert set(omitted) == {'failure.html', 'failure.png'}
    assert (output / 'journey.log').stat().st_size == 100
    assert sum(path.stat().st_size for path in output.iterdir()) == 900 - remaining



def test_zoom_evidence_is_retained_without_collecting_profile_data(runner, tmp_path):
    raw, output = tmp_path / 'raw', tmp_path / 'output'
    raw.mkdir()
    expected = {f'zoom-{percent}-{page}.png' for percent in (125, 150, 200, 400)
        for page in ('notes', 'sources')}
    for name in expected:
        (raw / name).write_bytes(b'Generated synthetic screenshot')
    (raw / 'zoom-profile.json').write_text('Generated profile state must not be collected')
    remaining, omitted = runner.collect_artifacts(raw, output, tmp_path / 'absent.log', 10000)
    assert {path.name for path in output.iterdir()} == expected
    assert omitted == []
    assert remaining == 10000 - sum(path.stat().st_size for path in output.iterdir())


def test_environment_excludes_deployment_and_proxy_settings(runner, tmp_path, monkeypatch):
    for key in ('CASE_INTELLIGENCE_POSTGRES_DSN', 'DATABASE_URL', 'HTTP_PROXY', 'HTTPS_PROXY', 'PYTHONHOME'):
        monkeypatch.setenv(key, 'generated-untrusted-value')
    env = runner.child_environment(tmp_path)
    assert all(value != 'generated-untrusted-value' for value in env.values())
    assert env['HF_HUB_OFFLINE'] == env['TRANSFORMERS_OFFLINE'] == '1'
    assert env['CASE_INTELLIGENCE_STORAGE_RESERVE_GIB'] == '0'
    assert Path(env['TMPDIR']).is_dir()


@pytest.mark.parametrize('launch', ['runner', 'standalone'])
def test_reports_browser_timezone_survives_loss_of_cdp_session(runner, tmp_path, monkeypatch, launch):
    monkeypatch.setenv('TZ', 'UTC')
    if launch == 'runner':
        scratch = tmp_path / 'runner'
        scratch.mkdir()
        for key, value in runner.child_environment(scratch).items():
            monkeypatch.setenv(key, value)
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    spec = importlib.util.spec_from_file_location(
        'reports_timezone', ROOT / 'scripts/browser-accept-reports-bundle.py')
    reports = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reports)
    from browser_acceptance import runtime
    monkeypatch.setattr(reports, 'create_workbench_app', Mock())
    listener = Mock()
    listener.getsockname.return_value = ('127.0.0.1', 12345)
    from contextlib import closing
    monkeypatch.setattr(runtime, 'socket', SimpleNamespace(socket=Mock(return_value=closing(listener))))
    monkeypatch.setattr(runtime.uvicorn, 'Server', Mock())
    thread = Mock()
    thread.is_alive.return_value = False
    monkeypatch.setattr(runtime.threading, 'Thread', Mock(return_value=thread))
    monkeypatch.setattr(sys, 'argv', [
        'reports', '--chrome-binary', '/synthetic/chrome',
        '--chromedriver', '/synthetic/chromedriver', '--output', str(tmp_path / 'output')])
    environments = []

    def capture_launch(self, *, service, options):
        environments.append(dict(service.env))
        raise RuntimeError('Synthetic stop before browser launch')

    monkeypatch.setattr(runtime.webdriver.Chrome, '__init__', capture_launch)
    with pytest.raises(RuntimeError, match='Synthetic stop before browser launch'):
        reports.main()
    assert len(environments) == 1
    assert environments[0]['TZ'] == 'America/New_York'
    assert os.environ['TZ'] == 'UTC'
    thread.join.assert_called_once_with(timeout=10)
    listener.close.assert_called_once_with()


def test_existing_output_is_preserved_and_no_journey_runs(runner, tmp_path, monkeypatch):
    output = tmp_path / 'old'
    output.mkdir()
    marker = output / 'summary.json'
    marker.write_text('Generated old result')
    monkeypatch.setattr(runner, 'install_browser', lambda *_: pytest.fail('Browser ran with stale output'))
    assert runner.main(['--output', str(output)]) == 1
    assert marker.read_text() == 'Generated old result'


@pytest.mark.parametrize('failure_position', [1, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19])
@pytest.mark.parametrize('failure', ['exit', 'timeout', 'missing', 'failed', 'truncated', 'none'])
def test_all_journeys_run_and_failure_cannot_be_hidden_by_receipt(runner, tmp_path, monkeypatch, failure, failure_position):
    scratch, output = tmp_path / 'scratch', tmp_path / 'output'
    scratch.mkdir()
    output.mkdir()
    commands = []

    def run(command, log, environment, timeout):
        commands.append(command)
        raw = Path(command[command.index('--output') + 1])
        log.write_text('Generated child output')
        name = 'receipt-browser-result.json' if len(commands) == 1 else 'receipt.json'
        failing_journey = len(commands) == failure_position
        if failure != 'missing' or not failing_journey:
            values = {'passed': failure != 'failed' or not failing_journey,
                      'checks': ['Generated check'] * runner.JOURNEYS[len(commands) - 1][3]}
            if failure == 'truncated' and failing_journey:
                values['checks'] = ['Generated incomplete check'] * {1: 10, 4: 18, 5: 9, 6: 11, 7: 5, 8: 6, 9: 6, 10: 10, 11: 13, 12: 5, 13: 14, 14: 14, 15: 5, 16: 19, 17: 5, 18: 12, 19: 2}[failure_position]
            receipt(raw / name, **values)
        if failing_journey:
            if failure == 'exit':
                return 9  # A success receipt must not mask a process error.
            if failure == 'timeout':
                raise subprocess.TimeoutExpired(command, timeout)
        return 0

    monkeypatch.setattr(runner, 'run_process', run)
    results = runner.run_journeys(Path('/generated/chrome'), Path('/generated/driver'), scratch, output, 1)
    assert len(commands) == 19
    assert '--verify-readiness' in commands[2]
    assert 'browser-accept-dusk.py' in commands[1][1]
    assert 'browser-accept-workspace-layout.py' in commands[3][1]
    assert 'browser-accept-activity.py' in commands[4][1]
    assert 'browser-accept-zoom.py' in commands[5][1]
    assert 'browser-accept-account-controls.py' in commands[6][1]
    assert 'browser-accept-matter-knowledge.py' in commands[7][1]
    assert 'browser-accept-matter-context.py' in commands[8][1]
    assert 'browser-accept-cited-context.py' in commands[9][1]
    assert 'browser-accept-assertions.py' in commands[10][1]
    assert 'browser-accept-assistant-dock.py' in commands[11][1]
    assert 'browser-accept-one-box.py' in commands[12][1]
    assert 'browser-accept-briefing.py' in commands[13][1]
    assert 'browser-accept-matter-purpose.py' in commands[14][1]
    assert 'browser-accept-ask-heading.py' in commands[15][1]
    assert 'browser-accept-source-roles.py' in commands[16][1]
    assert 'browser-accept-timeline-draft.py' in commands[17][1]
    assert 'browser-accept-assistant-collapse-focus.py' in commands[18][1]
    assert runner.JOURNEYS[18][3] == 3
    assert results[failure_position - 1]['passed'] is (failure == 'none')
    assert all(result['passed'] for index, result in enumerate(results) if index != failure_position - 1)
    assert json.loads((output / 'journeys.json').read_text()) == results


def alive(pid):
    state = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith('Z')


@pytest.mark.parametrize('leader_exits', [True, False])
def test_process_group_cleanup_includes_orphan_descendants(runner, tmp_path, leader_exits):
    marker = tmp_path / 'pid'
    code = """
import os, pathlib, signal, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-c', 'import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(60)'])
pathlib.Path(sys.argv[1]).write_text(str(child.pid))
if sys.argv[2] == 'wait':
    time.sleep(60)
"""
    command = [sys.executable, '-c', code, str(marker), 'exit' if leader_exits else 'wait']
    if leader_exits:
        assert runner.run_process(command, tmp_path / 'log', dict(os.environ), 3) == 0
    else:
        with pytest.raises(subprocess.TimeoutExpired):
            runner.run_process(command, tmp_path / 'log', dict(os.environ), 1)
    child = int(marker.read_text())
    deadline = time.monotonic() + 3
    while alive(child) and time.monotonic() < deadline:
        time.sleep(.05)
    assert not alive(child), 'Generated descendant survived process-group cleanup'


def test_sigterm_interrupt_cleans_active_child_and_returns_failure(runner, tmp_path):
    marker = tmp_path / 'started'
    code = """
import importlib.util, os, pathlib, signal, sys
spec=importlib.util.spec_from_file_location('runner', sys.argv[1]);r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
signal.signal(signal.SIGTERM, r.interrupted)
try:
    r.run_process([sys.executable, '-c', 'import os,pathlib,sys,time;p=pathlib.Path(sys.argv[1]);t=p.with_name(p.name+".partial");t.write_text(str(os.getpid()));t.replace(p);time.sleep(60)', sys.argv[2]], pathlib.Path(sys.argv[3]), dict(os.environ), 30)
except InterruptedError:
    sys.exit(17)
"""
    parent = subprocess.Popen([sys.executable, '-c', code, str(ROOT / 'scripts/run-browser-acceptance.py'),
        str(marker), str(tmp_path / 'log')])
    try:
        deadline = time.monotonic() + 5
        pid = ""
        while time.monotonic() < deadline:
            if marker.is_file():
                pid = marker.read_text().strip()
                if pid.isdigit():
                    break
            time.sleep(.02)
        assert pid.isdigit()
        parent.send_signal(signal.SIGTERM)
        assert parent.wait(timeout=5) == 17
        assert not alive(int(pid))
    finally:
        if parent.poll() is None:
            parent.kill()
        parent.wait()


@pytest.mark.parametrize('kind', ['good', 'oversized', 'redirected'])
def test_download_is_bounded_and_stays_on_pinned_url(runner, tmp_path, monkeypatch, kind):
    import io
    url = 'https://storage.googleapis.com/chrome-for-testing-public/1.2.3.4/linux64/chrome-linux64.zip'
    class Response(io.BytesIO):
        def geturl(self):
            return url if kind != 'redirected' else 'https://example.test/unexpected'
    def open_generated_archive(*args, **kwargs):
        return Response(b'Generated archive')

    monkeypatch.setattr(runner.urllib.request, 'urlopen', open_generated_archive)
    monkeypatch.setattr(runner, 'MAX_ARCHIVE_BYTES', 2 if kind == 'oversized' else 100)
    if kind == 'good':
        runner.download_archive(url, tmp_path / 'archive.zip')
        assert (tmp_path / 'archive.zip').read_bytes() == b'Generated archive'
    else:
        with pytest.raises(ValueError, match='limit|redirect'):
            runner.download_archive(url, tmp_path / 'archive.zip')


def test_mismatched_driver_version_pin_is_rejected(runner, tmp_path, monkeypatch):
    manifest = json.loads((ROOT / 'config/browser-testing.json').read_text())
    manifest['platforms']['linux64']['chromedriver']['url'] = manifest['platforms']['linux64']['chromedriver']['url'].replace(manifest['version'], '1.2.3.4')
    (tmp_path / 'config').mkdir()
    (tmp_path / 'config/browser-testing.json').write_text(json.dumps(manifest))
    monkeypatch.setattr(runner, 'ROOT', tmp_path)
    with pytest.raises(ValueError, match='matching immutable'):
        runner.browser_pins('linux64')


@pytest.mark.parametrize('outcomes,code', [
    ([index != failing for index in range(19)], 1) for failing in range(19)
] + [([True] * 19, 0), ([True] * 18, 1), ([], 1)])
def test_main_requires_all_journeys_to_pass(runner, tmp_path, monkeypatch, outcomes, code):
    monkeypatch.setattr(runner, 'install_browser', lambda *_: (Path('/generated/chrome'), Path('/generated/driver'), '1.2.3.4'))
    monkeypatch.setattr(runner, 'host_platform', lambda: 'linux64')
    monkeypatch.setattr(runner, 'run_journeys', lambda *_: [{'passed': passed} for passed in outcomes])
    output = tmp_path / 'output'
    assert runner.main(['--output', str(output)]) == code
    assert json.loads((output / 'summary.json').read_text())['passed'] is (code == 0)


@pytest.mark.parametrize("suffix", [".zip", ".docx"])
def test_report_download_waits_for_completed_archive(tmp_path, suffix, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    spec = importlib.util.spec_from_file_location("browser_reports", ROOT / "scripts/browser-accept-reports-bundle.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    previous = tmp_path / ("previous" + suffix)
    with zipfile.ZipFile(previous, "w") as archive:
        archive.writestr("synthetic.txt", "Previous synthetic download")
    before = {previous}
    target = tmp_path / ("current" + suffix)
    target.touch()  # Chrome can reserve the final name before finishing transfer.
    assert module.completed_download(tmp_path, before, suffix) is None
    target.write_bytes(b"PK\x03\x04incomplete synthetic archive")
    assert module.completed_download(tmp_path, before, suffix) is None
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("synthetic.txt", "Complete synthetic download")
    pending = tmp_path / "current.crdownload"
    pending.touch()
    assert module.completed_download(tmp_path, before, suffix) is None
    pending.unlink()
    assert module.completed_download(tmp_path, before, suffix) == target


def test_standalone_dusk_clears_deployment_settings_before_app(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    spec = importlib.util.spec_from_file_location('standalone_dusk', ROOT / 'scripts/browser-accept-dusk.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in ('CASE_INTELLIGENCE_POSTGRES_DSN', 'CASE_INTELLIGENCE_POSTGRES_DSN_FILE',
                 'CASE_REVIEW_RUNTIME_ROOT', f"{LEGACY_ENV_PREFIX}RUNTIME_ROOT"):
        monkeypatch.setenv(name, 'synthetic-must-not-be-used')
    monkeypatch.setattr(sys, 'argv', ['browser-accept-dusk.py', '--chrome-binary', '/synthetic/chrome',
        '--chromedriver', '/synthetic/driver', '--output', str(tmp_path / 'screens')])
    class AppBoundary(Exception):
        pass
    def check_app(*args, **kwargs):
        assert 'CASE_INTELLIGENCE_POSTGRES_DSN' not in os.environ
        assert 'CASE_INTELLIGENCE_POSTGRES_DSN_FILE' not in os.environ
        assert 'CASE_REVIEW_RUNTIME_ROOT' not in os.environ
        assert f"{LEGACY_ENV_PREFIX}RUNTIME_ROOT" not in os.environ
        assert os.environ['CASE_INTELLIGENCE_STORAGE_RESERVE_GIB'] == '0'
        raise AppBoundary
    monkeypatch.setattr(module, 'create_workbench_app', check_app)
    with pytest.raises(AppBoundary):
        module.main()


@pytest.fixture
def workspace_layout_script(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    spec = importlib.util.spec_from_file_location('browser_workspace_layout', ROOT / 'scripts/browser-accept-workspace-layout.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('existing', ['receipt', 'directory', 'symlink'])
def test_workspace_layout_preserves_existing_evidence(workspace_layout_script, tmp_path, existing):
    output = tmp_path / 'output'
    original = tmp_path / 'original'
    original.mkdir()
    if existing == 'symlink':
        output.symlink_to(original, target_is_directory=True)
    else:
        output.mkdir()
        if existing == 'receipt':
            (output / 'receipt.json').write_text('Generated previous receipt')
        else:
            (output / 'partial').mkdir()
    with pytest.raises(ValueError, match='existing results were preserved'):
        workspace_layout_script.prepare_output(output)
    if existing == 'receipt':
        assert (output / 'receipt.json').read_text() == 'Generated previous receipt'
    elif existing == 'directory':
        assert (output / 'partial').is_dir()
    else:
        assert output.is_symlink()
        assert list(original.iterdir()) == []


@pytest.mark.parametrize('runner_precreated', [False, True])
def test_workspace_layout_accepts_only_fresh_empty_output(workspace_layout_script, tmp_path, runner_precreated):
    output = tmp_path / 'output'
    if runner_precreated:
        output.mkdir()
    workspace_layout_script.prepare_output(output)
    assert output.is_dir() and list(output.iterdir()) == []


@pytest.mark.parametrize('capture_fails', [False, True])
def test_workspace_failure_receipt_cannot_remain_successful(workspace_layout_script, tmp_path, capture_fails):
    driver = Mock()
    if capture_fails:
        driver.save_screenshot.side_effect = RuntimeError('Synthetic disconnected driver')
    report = {'passed': True, 'synthetic_only': True, 'checks': ['Earlier passing check']}
    workspace_layout_script.failure_evidence(tmp_path, driver, report, AssertionError('Synthetic source filename is clipped'))
    saved = json.loads((tmp_path / 'receipt.json').read_text())
    assert saved['passed'] is False
    assert saved['checks'] == ['Earlier passing check']
    assert saved['error'] == {'type': 'AssertionError', 'message': 'Synthetic source filename is clipped'}
    driver.save_screenshot.assert_called_once_with(str(tmp_path / 'failure.png'))
    assert ('screenshot_error' in saved) is capture_fails


def test_standalone_workspace_layout_clears_deployment_settings_before_app(workspace_layout_script, tmp_path, monkeypatch):
    for name in ('CASE_INTELLIGENCE_POSTGRES_DSN', 'CASE_INTELLIGENCE_POSTGRES_DSN_FILE',
                 'CASE_REVIEW_RUNTIME_ROOT', f"{LEGACY_ENV_PREFIX}RUNTIME_ROOT"):
        monkeypatch.setenv(name, 'synthetic-must-not-be-used')

    class AppBoundary(Exception):
        pass

    def check_app(*args, **kwargs):
        assert all('synthetic-must-not-be-used' != value for value in os.environ.values())
        assert os.environ['CASE_INTELLIGENCE_STORAGE_RESERVE_GIB'] == '0'
        assert os.environ['CASE_INTELLIGENCE_TEST_MODE'] == '1'
        raise AppBoundary

    monkeypatch.setattr(workspace_layout_script, 'create_workbench_app', check_app)
    with pytest.raises(AppBoundary):
        workspace_layout_script.main(['--chrome-binary', '/synthetic/chrome', '--chromedriver', '/synthetic/driver',
            '--output', str(tmp_path / 'screens')])


@pytest.fixture
def zoom_script(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    spec = importlib.util.spec_from_file_location('browser_zoom', ROOT / 'scripts/browser-accept-zoom.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('detachment', ['stale', 'inspector'])
def test_zoom_treats_a_detached_handle_as_a_replaced_page(zoom_script, detachment):
    from selenium.common.exceptions import StaleElementReferenceException, WebDriverException
    from selenium.webdriver.support.ui import WebDriverWait

    element = Mock()
    element.is_enabled.side_effect = (StaleElementReferenceException() if detachment == 'stale' else
                                      WebDriverException('Node with given id does not belong to the document'))

    driver = Mock()
    driver.execute_script.return_value = 'complete'
    zoom_script.wait_for_replacement(driver, WebDriverWait(driver, 1), element)
    driver.execute_script.assert_called_once_with('return document.readyState')


def test_zoom_preserves_unexpected_driver_failures(zoom_script):
    from selenium.common.exceptions import TimeoutException, WebDriverException
    from selenium.webdriver.support.ui import WebDriverWait

    driver, element = Mock(), Mock()
    wait = WebDriverWait(driver, .01, poll_frequency=.001)
    element.is_enabled.side_effect = WebDriverException('invalid session id')
    with pytest.raises(WebDriverException, match='invalid session id'):
        zoom_script.wait_for_replacement(driver, wait, element)
    element.is_enabled.side_effect = None
    element.is_enabled.return_value = True
    with pytest.raises(TimeoutException):
        zoom_script.wait_for_replacement(driver, wait, element)
    driver.execute_script.assert_not_called()


@pytest.fixture
def entities_script(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    spec = importlib.util.spec_from_file_location('browser_entities', ROOT / 'scripts/browser-accept-entities.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('detachment', ['stale', 'inspector'])
def test_entities_rereads_text_when_the_page_is_replaced(entities_script, detachment):
    from selenium.common.exceptions import StaleElementReferenceException, WebDriverException

    driver = Mock()
    replaced = Mock()
    type(replaced).text = property(lambda _self: (_ for _ in ()).throw(
        StaleElementReferenceException() if detachment == 'stale' else
        WebDriverException('Node with given id does not belong to the document')))
    current = Mock(text='Original-source mentions (0)')
    driver.find_element.side_effect = [replaced, current]
    assert entities_script.page_text(driver) == 'Original-source mentions (0)'
    assert driver.find_element.call_count == 2


def test_entities_text_preserves_unexpected_driver_failures(entities_script):
    from selenium.common.exceptions import TimeoutException, WebDriverException

    driver = Mock()
    driver.find_element.side_effect = WebDriverException('invalid session id')
    with pytest.raises(WebDriverException, match='invalid session id'):
        entities_script.page_text(driver)
    assert driver.find_element.call_count == 1
    from selenium.common.exceptions import StaleElementReferenceException
    driver = Mock()
    driver.find_element.side_effect = StaleElementReferenceException()
    with pytest.raises(TimeoutException):
        entities_script.page_text(driver, attempts=3)
    assert driver.find_element.call_count == 3


def test_failed_journey_names_where_it_stopped_in_the_job_log(runner, tmp_path, monkeypatch, capsys):
    scratch, output = tmp_path / 'scratch', tmp_path / 'output'
    scratch.mkdir()
    output.mkdir()

    def run(command, log, environment, timeout):
        failing = 'browser-accept-workspace-layout.py' in command[1]
        raw = Path(command[command.index('--output') + 1])
        if failing:
            frames = ''.join(f'#{index} 0x55aa{index:04x} <unknown>\n' for index in range(30))
            log.write_text('Generated progress\n' * 50 + 'Traceback (most recent call last):\n'
                           '  File "generated-journey.py", line 42, in main\n'
                           '    assert overflow == 0, ' + 'x' * 400 + '\n'
                           'AssertionError: generated layout overflow\nStacktrace:\n' + frames)
            return 1
        log.write_text('Generated child output')
        name = 'receipt-browser-result.json' if 'intake' in command[1] else 'receipt.json'
        receipt(raw / name, passed=True)
        return 0

    monkeypatch.setattr(runner, 'run_process', run)
    runner.run_journeys(Path('/generated/chrome'), Path('/generated/driver'), scratch, output, 1)
    printed = capsys.readouterr().out.splitlines()
    failed = printed.index('workspace-layout: FAILED')
    summary = printed[failed + 1:printed.index('activity: passed')]
    assert summary[-2:] == ['  AssertionError: generated layout overflow', '  Stacktrace:']
    assert '    File "generated-journey.py", line 42, in main' in summary
    assert summary[0] == '  Journey exited with status 1.'
    assert len(summary) == runner.MAX_SUMMARY_LINES + 1 and all(len(line) <= 302 for line in summary)
    assert not any('0x55aa' in line for line in summary)
    # Passing journeys stay one line each.
    assert printed[failed - 1] == 'reports: passed' and printed[failed + len(summary) + 1] == 'activity: passed'


def test_failure_summary_omits_macos_driver_frames_and_names_receipt_errors(runner, tmp_path, monkeypatch, capsys):
    scratch, output = tmp_path / 'scratch', tmp_path / 'output'
    scratch.mkdir()
    output.mkdir()

    def run(command, log, environment, timeout):
        raw = Path(command[command.index('--output') + 1])
        if 'browser-accept-zoom.py' in command[1]:
            frames = ''.join(f'{index}   chromedriver                        0x00000001{index:08x} cxxbridge1$str$ptr + 1\n'
                             for index in range(30))
            log.write_text('Traceback (most recent call last):\n  File "generated-journey.py", line 7, in main\n'
                           'selenium.common.exceptions.NoSuchElementException: generated\nStacktrace:\n' + frames)
            return 1
        log.write_text('Generated child output that looks successful')
        name = 'receipt-browser-result.json' if 'intake' in command[1] else 'receipt.json'
        # The activity journey exits cleanly but leaves an incomplete receipt.
        receipt(raw / name, passed='browser-accept-activity.py' not in command[1])
        return 0

    monkeypatch.setattr(runner, 'run_process', run)
    runner.run_journeys(Path('/generated/chrome'), Path('/generated/driver'), scratch, output, 1)
    printed = capsys.readouterr().out.splitlines()
    activity = printed[printed.index('activity: FAILED') + 1:printed.index('zoom: FAILED')]
    assert activity[0] == '  Journey did not report a successful synthetic receipt.'
    zoom = printed[printed.index('zoom: FAILED') + 1:printed.index('account-controls: passed')]
    assert zoom[0] == '  Journey exited with status 1.'
    assert '  selenium.common.exceptions.NoSuchElementException: generated' in zoom
    assert not any('chromedriver' in line for line in zoom)


@pytest.fixture
def navigation(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / 'scripts'))
    import browser_navigation
    return browser_navigation


def test_navigation_recovers_one_renderer_timeout_with_diagnostic(navigation, tmp_path):
    from selenium.common.exceptions import TimeoutException
    driver = Mock()
    driver.get.side_effect = [TimeoutException('Timed out receiving message from renderer: 30.000'), None]
    driver.execute_script.return_value = 'complete'
    navigation.navigate_to(driver, 'http://example.invalid/reader/role', diagnostics=tmp_path)
    assert driver.get.call_count == 2
    driver.set_page_load_timeout.assert_called_once_with(30)
    driver.execute_script.assert_called_once_with('return document.readyState')
    artifact = tmp_path / navigation.DIAGNOSTIC_NAME
    payload = json.loads(artifact.read_text())
    assert payload['synthetic_only'] is True
    assert len(payload['events']) == 1
    assert payload['events'][0]['retry'] is True
    assert payload['events'][0]['phase'] == 'navigation'
    assert 'example.invalid' not in artifact.read_text()


def test_navigation_second_renderer_timeout_fails_with_both_attempts(navigation, tmp_path):
    from selenium.common.exceptions import TimeoutException
    driver = Mock()
    driver.get.side_effect = TimeoutException('Timed out receiving message from renderer')
    with pytest.raises(TimeoutException):
        navigation.navigate_to(driver, 'http://example.invalid/', diagnostics=tmp_path)
    assert driver.get.call_count == 2
    driver.execute_script.assert_not_called()
    events = json.loads((tmp_path / navigation.DIAGNOSTIC_NAME).read_text())['events']
    assert [(event['attempt'], event['retry']) for event in events] == [(1, True), (2, False)]


@pytest.mark.parametrize('renderer_text', [False, True, None])
def test_navigation_never_retries_unrelated_errors(navigation, tmp_path, renderer_text):
    from selenium.common.exceptions import TimeoutException, WebDriverException
    driver = Mock()
    error = (WebDriverException('Timed out receiving message from renderer') if renderer_text else
             TimeoutException(None if renderer_text is None else 'Another navigation deadline'))
    driver.get.side_effect = error
    with pytest.raises(type(error)):
        navigation.navigate_to(driver, 'http://example.invalid/', diagnostics=tmp_path)
    driver.get.assert_called_once()
    assert not (tmp_path / navigation.DIAGNOSTIC_NAME).exists()


def test_navigation_readiness_stall_fails_without_repeating_get(navigation, tmp_path):
    from selenium.common.exceptions import TimeoutException
    driver = Mock()
    driver.execute_script.return_value = 'loading'
    with pytest.raises(TimeoutException):
        navigation.navigate_to(driver, 'http://example.invalid/', diagnostics=tmp_path, readiness_timeout=.001)
    driver.get.assert_called_once()
    assert not (tmp_path / navigation.DIAGNOSTIC_NAME).exists()


def test_navigation_waits_for_complete_document(navigation, tmp_path):
    driver = Mock()
    driver.execute_script.side_effect = ['interactive', 'complete']
    navigation.navigate_to(driver, 'http://example.invalid/', diagnostics=tmp_path)
    driver.get.assert_called_once()
    assert driver.execute_script.call_count == 2


def test_navigation_none_waits_past_old_complete_document(navigation, tmp_path, monkeypatch):
    from selenium.common.exceptions import StaleElementReferenceException
    from selenium.webdriver.support.ui import WebDriverWait
    monkeypatch.setattr(navigation, 'WebDriverWait',
                        lambda driver, timeout: WebDriverWait(driver, timeout, poll_frequency=.001))
    driver, old_document = Mock(), Mock()
    driver.capabilities = {'pageLoadStrategy': 'none'}
    old_document.is_enabled.side_effect = [True, True, StaleElementReferenceException()]
    readiness = iter(['loading', 'complete'])
    reads = []
    def execute(script, *args):
        if args:
            return [old_document, 'http://example.invalid/old', args[0]]
        # The old page is already complete; the helper must not accept it.
        state = 'complete' if old_document.is_enabled.call_count < 3 else next(readiness)
        reads.append(state)
        return state
    driver.execute_script.side_effect = execute
    navigation.navigate_to(driver, 'http://example.invalid/new', diagnostics=tmp_path)
    assert old_document.is_enabled.call_count == 3
    assert reads == ['loading', 'complete']
    driver.get.assert_called_once()


@pytest.mark.parametrize('target', ['http://example.invalid/page#next',
                                    'http://example.invalid/page#old',
                                    'http://example.invalid/page#'])
def test_navigation_none_preserves_same_document_fragments(navigation, tmp_path, monkeypatch, target):
    from unittest.mock import PropertyMock
    from selenium.webdriver.support.ui import WebDriverWait
    monkeypatch.setattr(navigation, 'WebDriverWait',
                        lambda driver, timeout: WebDriverWait(driver, timeout, poll_frequency=.001))
    driver, old_document = Mock(), Mock()
    driver.capabilities = {'pageLoadStrategy': 'none'}
    old_document.is_enabled.return_value = True
    previous = 'http://example.invalid/page#old'
    driver.execute_script.side_effect = lambda script, *args: (
        [old_document, previous, target] if args else 'complete')
    type(driver).current_url = PropertyMock(side_effect=[previous, target])
    navigation.navigate_to(driver, target, diagnostics=tmp_path)
    assert old_document.is_enabled.call_count == (1 if target == previous else 2)
    driver.get.assert_called_once_with(target)


@pytest.mark.parametrize('target', ['http://example.invalid/page',
                                    'http://example.invalid/page?new=1#anchor',
                                    'http://example.invalid/other#anchor'])
def test_navigation_none_stalled_document_fails_without_retry(navigation, tmp_path, target):
    from selenium.common.exceptions import TimeoutException
    driver, old_document = Mock(), Mock()
    driver.capabilities = {'pageLoadStrategy': 'none'}
    old_document.is_enabled.return_value = True
    driver.current_url = target  # A changed URL alone cannot prove replacement.
    driver.execute_script.side_effect = lambda script, *args: (
        [old_document, 'http://example.invalid/page', target] if args else 'complete')
    with pytest.raises(TimeoutException):
        navigation.navigate_to(driver, target, diagnostics=tmp_path, readiness_timeout=.001)
    driver.get.assert_called_once()
    assert not (tmp_path / navigation.DIAGNOSTIC_NAME).exists()


@pytest.mark.parametrize('error', ['Node with given id does not belong to the document',
                                  'Unexpected inspector failure'])
def test_navigation_none_handles_only_known_detachment_error(navigation, tmp_path, error):
    from selenium.common.exceptions import WebDriverException
    driver, old_document = Mock(), Mock()
    driver.capabilities = {'pageLoadStrategy': 'none'}
    old_document.is_enabled.side_effect = WebDriverException(error)
    driver.execute_script.side_effect = lambda script, *args: (
        [old_document, 'http://example.invalid/old', args[0]] if args else 'complete')
    if error.startswith('Node with given id'):
        navigation.navigate_to(driver, 'http://example.invalid/new', diagnostics=tmp_path)
    else:
        with pytest.raises(WebDriverException, match=error):
            navigation.navigate_to(driver, 'http://example.invalid/new', diagnostics=tmp_path)
    driver.get.assert_called_once()


def test_navigation_none_resnapshots_document_before_renderer_retry(navigation, tmp_path):
    from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
    driver, first_document, retry_document = Mock(), Mock(), Mock()
    driver.capabilities = {'pageLoadStrategy': 'none'}
    driver.get.side_effect = [TimeoutException('Timed out receiving message from renderer'), None]
    retry_document.is_enabled.side_effect = StaleElementReferenceException()
    driver.execute_script.side_effect = [
        [first_document, 'http://example.invalid/old', 'http://example.invalid/new'],
        [retry_document, 'http://example.invalid/new', 'http://example.invalid/new'],
        'complete']
    navigation.navigate_to(driver, 'http://example.invalid/new', diagnostics=tmp_path)
    first_document.is_enabled.assert_not_called()
    retry_document.is_enabled.assert_called_once()
    assert driver.get.call_count == 2


def test_navigation_diagnostic_failure_prevents_retry(navigation, tmp_path):
    from selenium.common.exceptions import TimeoutException
    driver = Mock()
    driver.get.side_effect = TimeoutException('Timed out receiving message from renderer')
    output = tmp_path / 'not-a-directory'
    output.write_text('synthetic')
    with pytest.raises(FileExistsError):
        navigation.navigate_to(driver, 'http://example.invalid/', diagnostics=output)
    driver.get.assert_called_once()


def test_navigation_diagnostic_is_retained_by_runner(navigation, runner, tmp_path):
    from selenium.common.exceptions import TimeoutException
    raw, output = tmp_path / 'raw', tmp_path / 'collected'
    driver = Mock()
    driver.get.side_effect = [TimeoutException('Timed out receiving message from renderer'), None]
    driver.execute_script.return_value = 'complete'
    navigation.navigate_to(driver, 'http://example.invalid/', diagnostics=raw)
    runner.collect_artifacts(raw, output, tmp_path / 'absent.log', 10000)
    assert (output / navigation.DIAGNOSTIC_NAME).read_bytes() == (raw / navigation.DIAGNOSTIC_NAME).read_bytes()


def test_browser_journeys_use_supported_navigation_helper():
    spec = importlib.util.spec_from_file_location('navigation_lint', Path(__file__).resolve().parents[1] / 'scripts/browser_navigation_lint.py')
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    violations = []
    for path in sorted([*ROOT.glob('scripts/browser-accept-*.py'), *ROOT.glob('scripts/browser_case*.py'),
                        *ROOT.glob('scripts/browser_acceptance/**/*.py')]):
        violations.extend(f'{path.name}:{line} .{method}' for line, method in lint.navigation_violations(path.read_text()))
    assert not violations, 'Use browser_navigation.navigate_to / browser_navigation.refresh_page: ' + ', '.join(violations)


@pytest.mark.parametrize('operation', ['get("http://example.invalid/")', 'refresh()'])
def test_navigation_lint_rejects_renamed_driver(tmp_path, monkeypatch, operation):
    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    (scripts / 'browser-accept-generated.py').write_text(
        'from selenium import webdriver\n'
        'session = webdriver.Chrome()\n'
        f'session.{operation}\n')
    monkeypatch.setitem(globals(), 'ROOT', tmp_path)
    with pytest.raises(AssertionError, match='browser_navigation'):
        test_browser_journeys_use_supported_navigation_helper()


@pytest.mark.parametrize('event', ['', 'push', 'schedule', 'merge_group', 'pull_request', 'pull_request_target'])
def test_runner_warns_about_renderer_retry_outside_pr_ci(runner, navigation, tmp_path, monkeypatch, capsys, event):
    from selenium.common.exceptions import TimeoutException
    monkeypatch.setenv('GITHUB_EVENT_NAME', event)
    monkeypatch.setattr(runner, 'JOURNEYS', (('generated', 'generated.py', 'receipt.json', 1, ()),))
    scratch, output = tmp_path / 'scratch', tmp_path / 'output'
    scratch.mkdir(); output.mkdir()
    def run(command, log, environment, timeout):
        raw = Path(command[command.index('--output') + 1])
        browser = Mock()
        browser.get.side_effect = [TimeoutException('Timed out receiving message from renderer'), None]
        browser.execute_script.return_value = 'complete'
        navigation.navigate_to(browser, 'http://example.invalid/', diagnostics=raw)
        receipt(raw / 'receipt.json')
        log.write_text('Synthetic recovery')
        return 0
    monkeypatch.setattr(runner, 'run_process', run)
    result = runner.run_journeys(Path('/generated/chrome'), Path('/generated/driver'), scratch, output, 1)
    assert result[0]['passed'] is True
    printed = capsys.readouterr().out
    warnings = [line for line in printed.splitlines() if line.startswith('::warning')]
    expected = ('::warning title=Renderer navigation retry::generated recorded 1 '
                'renderer navigation retry event(s); inspect navigation-timeouts.json')
    assert warnings == ([] if event in {'pull_request', 'pull_request_target'} else [expected])
    assert 'WARNING:' not in printed
    assert (output / 'generated' / navigation.DIAGNOSTIC_NAME).exists()


@pytest.mark.parametrize(('journey', 'escaped'), [
    ('generated%0A', 'generated%250A'),
    ('generated\r\n::error title=Synthetic::message',
     'generated%0D%0A::error title=Synthetic::message'),
    ('generated\n::stop-commands::synthetic', 'generated%0A::stop-commands::synthetic'),
    ('generated:part,one', 'generated:part,one'),
])
def test_retry_warning_escapes_workflow_command_data(runner, tmp_path, monkeypatch, capsys, journey, escaped):
    monkeypatch.setenv('GITHUB_EVENT_NAME', 'push')
    diagnostic = tmp_path / 'navigation-timeouts.json'
    payload = json.dumps({'events': [{'retry': True}, {'retry': False}, {'retry': True}]})
    diagnostic.write_text(payload)
    assert runner.warn_navigation_retries(tmp_path, journey) is None
    assert capsys.readouterr().out == (
        f'::warning title=Renderer navigation retry::{escaped} recorded 2 '
        'renderer navigation retry event(s); inspect navigation-timeouts.json\n')
    assert diagnostic.read_text() == payload


@pytest.mark.parametrize('source', [
    'from selenium import webdriver as wd\nrenamed = wd.Chrome()\nrenamed.get("url")',
    'from selenium import webdriver\nwebdriver = webdriver.Chrome\nrenamed = webdriver()\nrenamed.refresh()',
    'from selenium.webdriver import Chrome as Browser\nBrowser().refresh()',
    'from selenium import webdriver\none = webdriver.Chrome()\ntwo = one\ntwo.get("url")',
    'from selenium import webdriver\nholder.browser = webdriver.Chrome()\nholder.browser.refresh()',
    'from selenium import webdriver\nsessions[0] = webdriver.Chrome()\nsessions[0].get("url")',
    'from selenium import webdriver\nsessions = [webdriver.Chrome()]\nsessions[0].refresh()',
    'from selenium import webdriver\nsessions = {"active": webdriver.Chrome()}\nsessions["active"].get("url")',
    'from selenium import webdriver\ndef visit(session=webdriver.Chrome()):\n session.refresh()',
    'from selenium import webdriver\nsession = webdriver.Chrome()\ndef visit(session=session):\n session.refresh()',
    'from selenium import webdriver\nclass BrowserPage:\n def __init__(self):\n  self.browser = webdriver.Chrome()\n def load(self):\n  self.browser.get("url")',
    'from selenium import webdriver\nmake_browser = lambda: webdriver.Chrome()\nmake_browser().get("url")',
    'from selenium import webdriver\nfirst, second = webdriver.Chrome(), webdriver.Chrome()\nsecond.refresh()',
    'from selenium import webdriver\ndef make_browser():\n return webdriver.Chrome()\nmake_browser().get("url")',
    'from selenium import webdriver\ndef visit(session):\n session.get("url")\nvisit(webdriver.Chrome())',
    'from selenium import webdriver\ndef visit(*, session):\n session.refresh()\nvisit(session=webdriver.Chrome())',
    'from selenium.webdriver.remote.webdriver import WebDriver\ndef visit(session: WebDriver):\n session.get("url")',
    'from selenium import webdriver\nload = webdriver.Chrome().get\nload("url")',
    'from selenium import webdriver\ngetattr(webdriver.Chrome(), "refresh")()',
    'from selenium import webdriver\nfrom selenium.webdriver.support.ui import WebDriverWait\nwait = WebDriverWait(webdriver.Chrome(), 10)\nwait.until(lambda current: current.get("url"))',
])
def test_navigation_lint_follows_driver_origins(tmp_path, monkeypatch, source):
    scripts = tmp_path / 'scripts'; scripts.mkdir()
    (scripts / 'browser-accept-generated.py').write_text(source + '\n')
    monkeypatch.setitem(globals(), 'ROOT', tmp_path)
    with pytest.raises(AssertionError, match='browser_navigation'):
        test_browser_journeys_use_supported_navigation_helper()


def test_navigation_lint_preserves_non_driver_get_calls(tmp_path, monkeypatch):
    scripts = tmp_path / 'scripts'; scripts.mkdir()
    (scripts / 'browser-accept-generated.py').write_text('''
from selenium import webdriver
from httpx import Client
browser = webdriver.Chrome()
browser.capabilities.get('browserVersion')
client = Client()
client.get('http://example.invalid/')
settings = {'get': 'synthetic'}
settings.get('get')
store.get('synthetic-document')
def unrelated():
    browser = {}
    return browser.get('value')
# browser.get('comment')
text = "browser.refresh()"
''')
    monkeypatch.setitem(globals(), 'ROOT', tmp_path)
    test_browser_journeys_use_supported_navigation_helper()


@pytest.mark.parametrize(('source', 'expected'), [
    ('import collections\nclass Fixture(collections.UserDict):\n pass', []),
    ('settings = {}\nclass Fixture(settings.get("base", object)):\n pass', []),
    ('settings = {}\n'
     '@settings.get("decorator", lambda cls: cls)\nclass Fixture:\n pass', []),
    ('settings = {}\nclass Fixture(metaclass=settings.get("meta", type)):\n pass', []),
    ('from selenium import webdriver\nbrowser = webdriver.Chrome()\n'
     'class Fixture(browser.refresh() or object):\n browser = {}', [(3, 'refresh')]),
    ('from selenium import webdriver\nbrowser = webdriver.Chrome()\n'
     '@(browser.get("url") or (lambda cls: cls))\nclass Fixture:\n browser = {}', [(3, 'get')]),
    ('from selenium import webdriver\nbrowser = webdriver.Chrome()\n'
     'class Fixture(metaclass=browser.refresh() or type):\n browser = {}', [(3, 'refresh')]),
    ('from selenium import webdriver\nbrowser = {}\n'
     '@browser.get("decorator", lambda cls: cls)\nclass Fixture:\n browser = webdriver.Chrome()', []),
    ('from selenium import webdriver\ndef base(session):\n session.refresh()\n return object\n'
     'class Fixture(base(webdriver.Chrome())):\n pass', [(3, 'refresh')]),
    ('from selenium import webdriver\ndef decorate(session):\n session.get("url")\n return lambda cls: cls\n'
     '@decorate(webdriver.Chrome())\nclass Fixture:\n pass', [(3, 'get')]),
])
def test_navigation_lint_indexes_class_expressions_in_enclosing_scope(source, expected):
    spec = importlib.util.spec_from_file_location('navigation_lint', Path(__file__).resolve().parents[1] / 'scripts/browser_navigation_lint.py')
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    assert lint.navigation_violations(source) == expected


def test_navigation_recovers_renderer_timeout_during_snapshot(navigation, tmp_path):
    from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
    browser, document = Mock(), Mock()
    browser.capabilities = {'pageLoadStrategy': 'none'}
    document.is_enabled.side_effect = StaleElementReferenceException()
    browser.execute_script.side_effect = [TimeoutException('Timed out receiving message from renderer'),
        [document, 'http://example.invalid/old', 'http://example.invalid/new'], 'complete']
    navigation.navigate_to(browser, 'http://example.invalid/new', diagnostics=tmp_path)
    browser.get.assert_called_once()
    events = json.loads((tmp_path / navigation.DIAGNOSTIC_NAME).read_text())['events']
    assert [(event['attempt'], event['phase'], event['retry']) for event in events] == [(1, 'snapshot', True)]


def test_navigation_retry_snapshot_failure_exhausts_the_same_bound(navigation, tmp_path):
    from selenium.common.exceptions import TimeoutException
    browser = Mock()
    browser.capabilities = {'pageLoadStrategy': 'none'}
    browser.execute_script.side_effect = [[Mock(), 'http://example.invalid/old', 'http://example.invalid/new'],
        TimeoutException('Timed out receiving message from renderer')]
    browser.get.side_effect = TimeoutException('Timed out receiving message from renderer')
    with pytest.raises(TimeoutException):
        navigation.navigate_to(browser, 'http://example.invalid/new', diagnostics=tmp_path)
    browser.get.assert_called_once()
    events = json.loads((tmp_path / navigation.DIAGNOSTIC_NAME).read_text())['events']
    assert [(event['attempt'], event['phase'], event['retry']) for event in events] == [
        (1, 'navigation', True), (2, 'snapshot', False)]


@pytest.mark.parametrize('journey', ['full-text-synthesis', 'workflow-handoff'])
def test_navigation_preserves_existing_45_second_readiness_budget(journey):
    import ast
    tree = ast.parse((ROOT / 'scripts' / f'browser-accept-{journey}.py').read_text())
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name) and node.func.id == 'navigate_to']
    assert calls
    assert all(any(keyword.arg == 'readiness_timeout' and isinstance(keyword.value, ast.Constant)
                   and keyword.value.value == 45 for keyword in node.keywords) for node in calls)


@pytest.mark.parametrize('kind', ['other-timeout', 'other-driver-error'])
def test_snapshot_recovery_preserves_error_classification(navigation, tmp_path, kind):
    from selenium.common.exceptions import TimeoutException, WebDriverException
    browser = Mock()
    browser.capabilities = {'pageLoadStrategy': 'none'}
    error = (TimeoutException('Unrelated deadline') if kind == 'other-timeout' else
             WebDriverException('Timed out receiving message from renderer'))
    browser.execute_script.side_effect = error
    with pytest.raises(type(error)):
        navigation.navigate_to(browser, 'http://example.invalid/', diagnostics=tmp_path)
    browser.execute_script.assert_called_once()
    browser.get.assert_not_called()
    assert not (tmp_path / navigation.DIAGNOSTIC_NAME).exists()
