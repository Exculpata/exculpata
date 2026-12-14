"""Controlled selection and batch faults plus live confirmation."""
from browser_acceptance.runtime import ACTOR, Browser, By, Keys
from browser_navigation import refresh_page
import json
from browser_acceptance.upload_probe import CONFIRM, PANEL, ITEMS, FILES, STATE, COUNTS, UploadProbe
from browser_acceptance.selections import (check, wait_until, replace_selection, synthetic_selection, states, dispatch_files)

def _network_urls(driver: Browser) -> list[str]:
    urls: list[str] = []
    for entry in driver.get_log("performance"):
        try:
            message = json.loads(entry["message"])["message"]
        except (KeyError, TypeError, json.JSONDecodeError):
            continue
        if message.get("method") != "Network.requestWillBeSent":
            continue
        url = message.get("params", {}).get("request", {}).get("url")
        if isinstance(url, str):
            urls.append(url)
    return urls

def check_folder_controls(driver: Browser):
    wait = driver.wait
    def controls(enabled):
        refresh_page(driver, wait)
        picker, chooser = driver.by_id("source-folder"), driver.css("[data-folder-chooser]")
        check(picker.is_enabled() == enabled and picker.get_attribute('tabindex') == '-1',
              'Unexpected folder input availability or tab order')
        for attribute in ('hidden', 'disabled'):
            check((picker.get_attribute(attribute) is None) == enabled, f"Unexpected {attribute} on file input")
        if enabled:
            wait.until(lambda _: chooser.is_displayed())
            check(chooser.tag_name == 'button' and chooser.is_enabled() and chooser.get_property('tabIndex') == 0,
                  'JavaScript did not expose an accessible folder chooser')
        else:
            check(not picker.is_displayed() and not chooser.is_displayed(), 'Folder selection visible without JavaScript')
        return picker, chooser
    driver.execute_cdp_cmd('Emulation.setScriptExecutionDisabled', {'value': True})
    try:
        controls(False)
        driver.screenshot('no-javascript-folder.png')
    finally:
        driver.execute_cdp_cmd('Emulation.setScriptExecutionDisabled', {'value': False})
    folder_input, folder_chooser = controls(True)
    driver.execute_script("window.syntheticFolderClick=false; arguments[0].click=() => {window.syntheticFolderClick=true;};", folder_input)
    folder_chooser.send_keys(Keys.ENTER)
    check(driver.execute_script('return window.syntheticFolderClick'),
          'Keyboard folder action did not open its picker')
    driver.execute_script("delete arguments[0].click;", folder_input)

def check_response_safety(driver: Browser, scanner, files, temporary_root):
    probe, wait = UploadProbe(driver), driver.wait
    file_input, panel = driver.css(FILES), driver.css(PANEL)
    modes = ("omitted-required", "invalid-capability", "invalid-result", "unavailable-valid")
    scanner.scripted_statuses = ["ready"] * len(modes)
    for fault in (*modes, "quota", "inconsistent", "attestation", "false-valid"):
        probe.observe("alter-" + fault)
        if fault in modes:
            synthetic_selection(driver, file_input, 1, suffix='png', media_type='image/png')
        else:
            replace_selection(driver, file_input, [files[0]])
        wait.until(lambda _: panel.get_attribute("aria-busy") is None)
        check(probe.read("altered"), f"Failed to inject {fault}")
        check(driver.css(STATE).text == 'Selection review paused'
              and not driver.all_css(ITEMS)
              and not driver.css(CONFIRM).is_enabled(),
              f'Invalid preview remained eligible ({fault})')
        probe.release()
    probe.observe("alter-path")
    replace_selection(driver, file_input, [files[0]])
    row, = probe.rows(1)
    check(probe.read('altered') and row.find_element(By.TAG_NAME, 'strong').text == 'incident-notes.txt',
          'Response-controlled absolute path appeared instead of selected leaf name')
    probe.release()

    scanner.scripted_statuses = ["ready", "unavailable"]
    scanner_snapshot_calls = scanner.status_calls
    synthetic_selection(driver, file_input, 2001, suffix='png', media_type='image/png')
    rows = probe.rows(2001, timeout=60)
    check(set(states(driver)) == {'valid'} and driver.css(CONFIRM).text == 'Upload 2,001 ready files',
          'One logical selection displayed mixed scanner availability')
    for row in (rows[0], rows[-1]):
        row.find_element(By.TAG_NAME, "summary").send_keys(Keys.ENTER)
        check("Security scan required and not run yet" in row.text, "Pending scan was not disclosed")
    check(scanner.status_calls == scanner_snapshot_calls + 2 and (not scanner.scripted_statuses),
          'A scanner availability snapshot must cover each logical selection')

    probe.observe("missing-size")
    folders = ("Folder Alpha", "Folder Beta")
    def verify(items, expected):
        dispatch_files(driver, file_input, (
            (path.split('/')[-1], path, body.encode(), mime) for path, body, mime in items),
            stamp=1700000100000 if len(items) == 2 else 1700000200000)
        rows = probe.rows(len(expected), timeout=30)
        for row, (name, state) in zip(rows, expected, strict=True):
            label = row.find_element(By.TAG_NAME, "strong").text
            check(label == name
                  and '../' not in label
                  and not label.startswith(('/', '\\'))
                  and ':' not in label
                  and str(temporary_root) not in label,
                  'Ambiguous or unsafe folder label')
            check(row.get_attribute("data-state") == state, f"Wrong folder selection state for {name}")
    verify([(f"{f}/same-name.txt", f"synthetic-{i}", "text/plain") for i,f in enumerate(folders)],
           [(f"{f}/same-name.txt", "valid") for f in folders])
    blocked, expected = [], []
    for first, second, size, mime, state in (
        ("Folder Alpha/archive.zip", "Folder Beta/archive.zip", 4, "application/zip", "unsupported"),
        ("Folder Alpha/empty.txt", "Folder Beta/empty.txt", 0, "text/plain", "failed"),
        ("Folder Alpha/missing-size.txt", "Folder Beta/missing-size.txt", 1, "text/plain", "failed"),
        ("Folder Alpha/oversize.txt", "Folder Beta/oversize.txt", 129, "text/plain", "over_limit"),
    ):
        for path in (first, second):
            blocked.append((path, "x" * size, mime))
            expected.append((path, state))
    verify([*blocked, ("../private/absolute/evidence.txt", "x", "text/plain")], [*expected, ("Selected file 9","failed")])
    probe.release()

def check_batches(driver: Browser, scanner, bench, matter, files):
    probe, wait = UploadProbe(driver), driver.wait
    workspace = bench.workspace
    file_input = driver.css(FILES)
    probe.observe("measure")
    scale_status_calls = scanner.status_calls
    scale_selection = synthetic_selection(driver, file_input, 10000, long_paths=True, capacity_gap=True, cross_boundary_duplicate=True)
    check(scale_selection['serialized_bytes'] > 6 * 1024 * 1024,
          'ten-thousand-row fixture did not exceed the one-request cap')
    scale_rows = probe.rows(10000, label="Upload 4,096 ready files", timeout=120)
    batches = probe.read("requests")
    counts = [r["count"] for r in batches]
    check(len(batches) > 1 and sum(counts) == 10000, "Large selection did not account for 10,000 rows")
    check(max(counts) <= 2000, "A preflight request exceeded the two-thousand-row cap")
    check(max(r['bytes'] for r in batches) <= 6 * 1024 * 1024, "A request exceeded the six-MiB cap")
    check(len({r['nonce'] for r in batches}) == 1, "Selection nonce changed between batches")
    results = states(driver)
    check(results[1999:2001] == ['valid', 'duplicate_candidate'], 'Cross-batch duplicate was lost')
    check(scale_rows[4096].get_attribute('data-state') == 'over_limit'
          and 'matter has 1 B of upload capacity remaining' in scale_rows[4096].text
          and scale_rows[4097].get_attribute('data-state') == 'valid',
          'a capacity-blocked path suppressed its smaller canonical duplicate')
    check(sum((2 if index == 4096 else 1 for index, state in enumerate(results) if state == 'valid')) <= 4096,
          'preflight marked more ready bytes than matter capacity')
    check(scale_rows[0].find_element(By.TAG_NAME, 'strong').text.endswith('/record-00000.txt')
          and scale_rows[-1].find_element(By.TAG_NAME, 'strong').text.endswith('/record-09999.txt'),
          'consolidated preview did not preserve global selection order')
    check('1 repeated path' in driver.css(COUNTS).text,
          'consolidated preview did not report the cross-batch duplicate')
    check(scanner.status_calls == scale_status_calls + len(batches),
          'large preview did not perform one scanner-status check per bounded request')
    check(workspace.source_collections(matter.matter_id) == ()
          and workspace.recent_upload_sessions(matter.matter_id, ACTOR) == ()
          and workspace.pending_upload_bytes(matter.matter_id) == 0,
          'large preflight created durable upload state before confirmation')
    probe.release()

    synthetic_selection(driver, file_input, 2001, oversized_first_duplicate=True, cross_boundary_duplicate=True)
    eligible_duplicate_rows = probe.rows(2001, timeout=60)
    check(eligible_duplicate_rows[1999].get_attribute('data-state') == 'over_limit'
          and eligible_duplicate_rows[2000].get_attribute('data-state') == 'valid'
          and driver.css(CONFIRM).text == 'Upload 2,000 ready files'
          and '0 repeated paths' in driver.css(COUNTS).get_attribute('textContent'),
          'an oversized earlier batch suppressed its usable canonical successor')

    oversized_status_calls = scanner.status_calls
    probe.observe("oversize")
    driver.execute_script("""
        const input = arguments[0], transfer = new DataTransfer();
        const file = new File(["x"], "synthetic.txt", {type:"text/plain", lastModified:1700000000000});
        Object.defineProperty(file, "webkitRelativePath", {value:"Synthetic/" + "x".repeat(6 * 1024 * 1024) + ".txt"});
        transfer.items.add(file);
        input.value = "";
        input.files = transfer.files;
        input.dispatchEvent(new Event("change", {bubbles:true}));
    """, file_input)
    oversized_row, = probe.rows(1, label="Save selection receipt")
    check(oversized_row.get_attribute('data-state') == 'failed'
          and oversized_row.text.startswith('Selected file 1')
          and len(probe.read('requests')) == 0
          and scanner.status_calls == oversized_status_calls,
          'one oversized descriptor was not handled locally and content-free')
    probe.release()

    probe.observe("second")
    synthetic_selection(driver, file_input, 2001, cross_boundary_duplicate=True)
    wait.until(lambda _: probe.read("pending"))
    check(not driver.all_css(ITEMS), 'partial first-batch rows became visible before consolidated completion')
    replace_selection(driver, file_input, [files[0]])
    probe.rows(1, label="Upload 1 ready file")
    check(probe.read("aborted"), "The interrupted request was not aborted")
    probe.release()

def check_keyboard_upload(driver: Browser, scanner, bench, matter, files):
    probe, wait = UploadProbe(driver), driver.wait
    workspace = bench.workspace
    driver.go(f'/matters/{matter.slug}/setup', page_load_timeout=20, readiness_timeout=20)
    file_input, panel = wait.until(lambda d: d.css(FILES)), driver.css(PANEL)
    _network_urls(driver)

    status_calls_before_preview = scanner.status_calls
    driver.execute_script("arguments[0].focus({preventScroll: true});", file_input)
    replace_selection(driver, file_input, files)
    panel = wait.until(lambda d: d.css('[data-upload-preflight]:not([hidden])'))
    wait.until(lambda d: '2 of 5 selected files can proceed' in d.css('[data-upload-preflight-status]').text)
    rows = driver.all_css(ITEMS)
    states = [row.get_attribute("data-state") for row in rows]
    check(states == ['valid', 'valid', 'needs_attention', 'unsupported', 'over_limit'],
          f'unexpected preflight states: {states}')
    counts = driver.css(COUNTS)
    count_text = counts.get_attribute("textContent")
    for expected in ("2 ready", "1 need attention", "1 unsupported", "0 repeated paths", "1 over limit", "0 cannot use"):
        check(expected in count_text, f"missing count: {expected}")
        check((expected in counts.text) == (not expected.startswith("0 ")), "only nonzero totals should be shown")
    panel_text = panel.text
    for expected in (
        "Expected from filename",
        "Detected type, readability, source version, and content duplicates pending upload",
        "Security scan required, unavailable, and not run",
    ):
        check(expected in panel_text, f"missing truthful preview text: {expected}")
    confirm = driver.css(CONFIRM)
    check(confirm.text == "Upload 2 ready files", "confirmation count is wrong")
    check(confirm.is_enabled(), "confirmation should be enabled")

    preconfirm_urls = _network_urls(driver)
    check(any("/upload-preflight" in url for url in preconfirm_urls), "browser did not call preflight API")
    check(not any("/upload-sessions" in url for url in preconfirm_urls), "upload session began before confirmation")
    check(workspace.source_collections(matter.matter_id) == (), "preflight created a collection")
    check(workspace.recent_upload_sessions(matter.matter_id, ACTOR) == (), "preflight created a session")
    check(workspace.pending_upload_bytes(matter.matter_id) == 0, "preflight reserved upload bytes")
    check(scanner.status_calls == status_calls_before_preview + 1,
          'preflight did not perform exactly one capability-status check')
    check(scanner.scan_calls == 0, "preflight invoked a content scan")
    wait.until(lambda d: d.execute_script("""
        const r=arguments[0].getBoundingClientRect(), top=document.querySelector('.topbar')?.getBoundingClientRect().bottom || 0;
        return r.top >= top && r.top < innerHeight && r.bottom > top;
    """, panel))
    check(driver.switch_to.active_element == file_input, 'Completed preflight stole focus from the selection control')
    def capture(name, target=None):
        overflow = driver.execute_script("return document.documentElement.scrollWidth-document.documentElement.clientWidth")
        check(overflow <= 0, f'{name} overflows horizontally by {overflow}px')
        if target:
            driver.centered(target)
        driver.screenshot(f'{name}-preflight.png')
    capture('desktop')

    replace_selection(driver, file_input, [files[0]])
    probe.rows(1, label="Upload 1 ready file")
    replace_selection(driver, file_input, files)
    probe.rows(5, label="Upload 2 ready files")

    for fault, expected in (("offline", "Selection review paused"), ("pending", "Waiting for a selection")):
        probe.observe(fault)
        replace_selection(driver, file_input, [files[0]])
        if fault == "pending":
            wait.until(lambda _: probe.read("pending"))
            driver.execute_script("arguments[0].value='';arguments[0].dispatchEvent(new Event('change',{bubbles:true}))", file_input)
        wait.until(lambda d, expected=expected: panel.get_attribute('aria-busy') is None and d.css(STATE).text == expected)
        check(not driver.all_css(ITEMS), f"{fault} left stale rows")
        check(not driver.all_css(COUNTS + ' > span'), f"{fault} left stale totals")
        check(not driver.css(CONFIRM).is_enabled(), f"{fault} left confirmation enabled")
        if fault == "pending":
            check(probe.read("aborted"), "The interrupted request was not aborted")
        probe.release()
    replace_selection(driver, file_input, files)
    probe.rows(5, label="Upload 2 ready files")

    driver.set_window_size(390, 844)
    wait.until(lambda d: d.execute_script("return window.innerWidth") <= 390)
    wait.until(lambda d: d.execute_script("return document.querySelector('.matter-rail').getBoundingClientRect().right<=1"))
    confirm = driver.css(CONFIRM)
    capture('mobile', confirm)
    confirm.send_keys(Keys.ENTER)
    def finished():
        sessions = workspace.recent_upload_sessions(matter.matter_id, ACTOR)
        return sessions and sessions[0].state in {'complete', 'partial'} and sessions[0]
    session = wait_until(finished, "Confirmation did not create a terminal upload session", seconds=30)
    check(session.item_count == 2, "ineligible files entered the upload session")
    check(session.state == "partial", "malformed synthetic PDF did not remain visible as partial")
    _, upload_items = workspace.upload_session(matter.matter_id, ACTOR, session.upload_session_id)
    check([item.state for item in upload_items] == ['queued', 'failed'],
          f'unexpected retained upload states: {[item.state for item in upload_items]}')
    check(scanner.scan_calls == 0, "excluded scanner-gated file received a content scan")
    check(len(driver.all_css(ITEMS)) == 5, 'ineligible preview rows disappeared after confirmation')
    progress = wait.until(lambda d: (el := d.css("[data-upload-progress]")).is_displayed() and el)
    postconfirm_urls = _network_urls(driver)
    check(any("/upload-sessions" in url for url in postconfirm_urls), "browser did not use retained upload API")
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", progress)
    driver.screenshot('mobile-partial-upload.png')

    return session, upload_items
