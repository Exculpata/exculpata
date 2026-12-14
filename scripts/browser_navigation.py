"""Bounded navigation for synthetic browser acceptance journeys."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from urllib.parse import urldefrag

from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

DIAGNOSTIC_NAME = 'navigation-timeouts.json'
MAX_DIAGNOSTIC_BYTES = 64 * 1024
MAX_EVENTS = 64


def wait_for_replacement(driver, wait, element):
    """Observe the retiring document before checking its replacement's readiness."""
    def detached(current):
        try:
            return EC.staleness_of(element)(current)
        except WebDriverException as exc:
            if 'Node with given id does not belong to the document' not in (exc.msg or ''):
                raise
            return True
    wait.until(detached)
    wait.until(lambda _: driver.execute_script('return document.readyState') == 'complete')


def allow_downloads_to(driver, directory):
    """Confine headless Chrome downloads to this synthetic run's temporary directory."""
    driver.execute_cdp_cmd("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(directory)})


def evidence_passage(driver, excerpt):
    """Wait for the supporting source pane (inline or Evidence Studio drawer) to show the excerpt."""
    def ready(current):
        for pane in current.find_elements(By.CSS_SELECTOR, '[data-support-pane], #support-pane'):
            if pane.is_displayed() and excerpt in pane.text:
                return pane
        return False
    return WebDriverWait(driver, 20).until(ready)


def pin_evidence(driver, wait, excerpt):
    """Save the current supporting passage to Case Notes."""
    pane = evidence_passage(driver, excerpt)
    button = pane.find_element(By.CSS_SELECTOR, '.support-save-button')
    button.click()
    wait_for_replacement(driver, wait, button)
    wait.until(lambda d: '/notebook' in d.current_url)


def refresh_page(driver, wait):
    """Reload once and wait for replacement before observing readiness."""
    previous_document = driver.find_element(By.TAG_NAME, 'html')
    driver.refresh()
    wait_for_replacement(driver, wait, previous_document)


def _readiness_condition(driver, url):
    """With nonblocking navigation, distinguish the old complete document."""
    previous_document = None
    same_document_target = None
    if driver.capabilities.get('pageLoadStrategy') == 'none':
        previous_document, previous_url, target = driver.execute_script(
            'return [document.documentElement, location.href, '
            'new URL(arguments[0], location.href).href]', url)
        if previous_document is None:
            # A newly created tab can report a complete blank page before
            # Chrome attaches its root. No replacement can be observed yet.
            return False
        # Fragment navigations may retain the document, including an unchanged
        # fragment. A same-URL navigation without a fragment must still reload.
        if '#' in target and urldefrag(previous_url)[0] == urldefrag(target)[0]:
            same_document_target = target
    transitioned = previous_document is None

    def ready(current):
        nonlocal transitioned
        if not transitioned:
            try:
                transitioned = EC.staleness_of(previous_document)(current)
            except WebDriverException as exc:
                if 'Node with given id does not belong to the document' not in (exc.msg or ''):
                    raise
                transitioned = True
            if not transitioned and not (
                    same_document_target is not None and current.current_url == same_document_target):
                return False
        return current.execute_script('return document.readyState') == 'complete'
    return ready


def _record_timeout(output, url, attempt, phase, page_load_timeout, readiness_timeout):
    """Keep bounded, content-free evidence before attempting recovery."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    path = output / DIAGNOSTIC_NAME
    events = []
    if path.exists():
        if path.stat().st_size > MAX_DIAGNOSTIC_BYTES:
            raise ValueError('Navigation diagnostic exceeds its byte limit')
        events = json.loads(path.read_text())['events']
    if len(events) >= MAX_EVENTS:
        raise ValueError('Navigation diagnostic exceeds its event limit')
    events.append(dict(attempt=attempt, phase=phase, retry=attempt == 1,
                       reason='renderer-timeout', url_sha256=hashlib.sha256(url.encode()).hexdigest(),
                       page_load_timeout=page_load_timeout, readiness_timeout=readiness_timeout))
    payload = json.dumps(dict(synthetic_only=True, events=events), indent=2) + '\n'
    if len(payload.encode()) > MAX_DIAGNOSTIC_BYTES:
        raise ValueError('Navigation diagnostic exceeds its byte limit')
    path.write_text(payload)
    print(f'Renderer navigation timeout: attempt {attempt}/2; diagnostic {DIAGNOSTIC_NAME}', flush=True)


def navigate_to(driver, url, *, diagnostics, page_load_timeout=30, readiness_timeout=30):
    """Navigate and await readiness; retry one renderer timeout, recording both attempts."""
    if page_load_timeout <= 0 or readiness_timeout <= 0:
        raise ValueError('Navigation timeouts must be positive')
    driver.set_page_load_timeout(page_load_timeout)
    for attempt in (1, 2):
        # Snapshot each attempt separately: a timed-out attempt may have
        # replaced the document before the one permitted recovery navigation.
        phase = 'snapshot'
        try:
            ready = WebDriverWait(driver, readiness_timeout).until(lambda d: _readiness_condition(d, url))
            phase = 'navigation'
            driver.get(url)
            phase = 'readiness'
            WebDriverWait(driver, readiness_timeout).until(ready)
            return
        except TimeoutException as exc:
            if 'timed out receiving message from renderer' not in (exc.msg or '').casefold():
                raise
            _record_timeout(diagnostics, url, attempt, phase, page_load_timeout, readiness_timeout)
            if attempt == 2:
                raise
