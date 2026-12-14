#!/usr/bin/env python3
"""Synthetic receipt recovery through real Chrome and disposable loopback state."""
from browser_acceptance.runtime import ACTOR, By, arguments, page_text, record_into, scratch, serve, synthetic_app
from browser_navigation import navigate_to, refresh_page
import io
import json
import zipfile
from selenium.common.exceptions import StaleElementReferenceException
from case_intelligence.intake_receipts import IntakeReceipts
from case_intelligence.managed_storage import StoragePolicy
from browser_acceptance.selections import check as require, wait_until
from functools import partial

until = partial(wait_until, seconds=25)

def main():
    args = arguments()
    output = args.output
    result_file, downloads = output / 'receipt-browser-result.json', output / 'downloads'
    downloads.mkdir(exist_ok=True)
    report = {'synthetic_only': True, 'passed': False, 'checks': []}
    record_check = record_into(report["checks"])
    with scratch() as root:
        folder = root / 'Generated-selection'
        fixtures = {
            'North/report.txt': b'Synthetic north copper journal passage.\n',
            'South/report.txt': b'Synthetic south amber journal passage.\n',
            'Copies/copy.txt': b'Synthetic north copper journal passage.\n',
            'Attention/damaged.pdf': b'Not a PDF file.\n',
            'Unsupported/opaque.bin': b'Generated unsupported bytes',
            'Empty/empty.txt': b'',
            'Large/large.txt': b'x' * (128 * 1024 + 1),
        }
        for relative, body in fixtures.items():
            path = folder / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        app = synthetic_app(root / 'runtime', background_ingestion=True, ingestion_workers=1,
                  storage_policy=StoragePolicy(matter_quota_bytes=1024 * 1024, upload_session_bytes=256 * 1024, document_file_bytes=128 * 1024, media_file_bytes=128 * 1024, reserve_bytes=0))
        bench = app.state.workbench
        receipts = IntakeReceipts(bench.workspace)
        with serve(app, args, shutdown_timeout=15) as host, host.record(report, result_file, log=True):
            base = host.base
            driver = host.browser(
                flags=('--disable-gpu',),
                strategy="none",
                logs={'browser': 'ALL'},
                downloads=downloads,
                timeout=25,
                ignored=(StaleElementReferenceException,),
            )
            wait = driver.wait
            def create_matter(name):
                slug = driver.new_matter(name, "Generated receipt acceptance", readiness_timeout=25)
                wait.until(lambda x: x.css('[data-folder-input]').is_enabled())
                return bench.matter(slug, ACTOR)

            def confirm(*, name_collection=True):
                field = driver.css('[data-upload-collection-name]')
                if name_collection and not field.get_attribute('value').strip():
                    driver.fill('[data-upload-collection-name]', 'Generated receipt collection')
                driver.activate('[data-upload-preflight-confirm]', navigation=False)

            def choose(path, *, folder_input=False, receipt_only=False, submit=False):
                driver.css('[data-folder-input]' if folder_input else '[data-file-input]').send_keys(str(path))
                caption = 'Upload 4 ready files' if folder_input else 'Upload 1 ready file'
                if receipt_only:
                    caption = 'Save selection receipt'
                wait.until(lambda d: d.css('[data-upload-preflight-confirm]').text == caption)
                if submit:
                    confirm()

            def cancel_selection():
                driver.activate('[data-upload-preflight-cancel]', navigation=False)

            def completed_on_server(matter):
                sessions = bench.workspace.recent_upload_sessions(matter.matter_id, ACTOR)
                return sessions and all(s.state in {'complete', 'partial'} for s in sessions) and not any(bench.workspace.active_matter_work_counts(matter.matter_id).values())

            def completed(matter):
                return completed_on_server(matter) and driver.css('[data-file-chooser]').is_enabled()

            create_matter('Synthetic intake refresh')
            name = driver.css('[data-upload-collection-name]')
            name.send_keys('Synthetic name before selection')
            original = driver.css('.source-table')
            # A second intake changes the queue while the first draft is still open.
            driver.execute_script("""
                    const form = document.querySelector("[data-upload-form]");
                    const body = new FormData();
                    body.set("csrf_token", form.elements.csrf_token.value);
                    body.set("collection_name", "Synthetic parallel upload");
                    body.set("files", new File(["Synthetic source"], "synthetic.txt", {type: "text/plain"}));
                    fetch(form.action, {method: "POST", body});
                """)
            wait.until(lambda x: x.all_css('.source-table-row'))
            require(driver.css('.source-table') != original, 'The source queue did not refresh')
            require(name.get_attribute('value') == 'Synthetic name before selection', 'Entered name was lost')
            record_check('An intake refresh replaces only the queue and keeps a draft collection name')

            matter = create_matter('Synthetic nested receipt')
            require(driver.css('[data-upload-collection-name]').get_attribute('value') == '',
                'Collection name was recommended instead of explicitly chosen')
            for selector in ('[data-file-chooser]', '[data-folder-chooser]'):
                picker = driver.css(selector)
                require(picker.is_displayed() and picker.tag_name == 'button', 'Upload picker is not a visible keyboard-operable button')
            # A late preflight response must not revive a cancelled selection.
            def hold_response(pattern, *, terminal=False):
                driver.execute_script("""
                    const [pattern, terminal] = arguments, original = window.fetch;
                    window.fetch = async (...args) => {
                        const response = await original(...args);
                        if (!window.releaseHeld && new RegExp(pattern).test(String(args[0])) &&
                            (!terminal || ['complete', 'partial'].includes((await response.clone().json()).state))) {
                            await new Promise(resolve => {
                                window.releaseHeld = () => { window.fetch = original; resolve(); };
                            });
                        }
                        return response;
                    };
                """, pattern, terminal)

            hold_response('/upload-preflight$')
            driver.css('[data-file-input]').send_keys(str(folder/'North/report.txt'))
            wait.until(lambda x: x.execute_script('return typeof window.releaseHeld === "function"'))
            cancel_selection()
            driver.execute_script('window.releaseHeld();')
            require(not driver.css('[data-upload-preflight]').is_displayed(), 'Cancellation did not hide preflight')
            require(driver.execute_script('return document.querySelector("[data-file-input]").files.length') == 0, 'Cancellation retained file input')
            choose(folder/'North/report.txt')
            for name in ('', '   '):
                field = driver.fill('[data-upload-collection-name]', name)
                confirm(name_collection=False)
                require(not field.get_attribute('value'), 'Blank name was not trimmed')
                require(not receipts.recent(matter.matter_id, ACTOR), 'Blank name created a receipt')
                require(not bench.workspace.recent_upload_sessions(matter.matter_id, ACTOR), 'Blank name started transfer')
            cancel_selection()
            choose(folder, folder_input=True)
            cancel_selection()
            require(driver.execute_script('return document.querySelector("[data-folder-input]").files.length') == 0, 'Cancellation retained folder input')
            require(not receipts.recent(matter.matter_id, ACTOR), 'Cancelled selections created receipts')
            record_check('Visible file/folder buttons, required collection names, cancellation, stale responses, and same-file reselection work before transfer')
            # Lose an actual successful confirmation response while browser
            # storage is unavailable. Retrying must reuse its in-memory key.
            driver.execute_script(r'''
                    Object.defineProperty(window, 'localStorage', {configurable:true, get() {throw new DOMException('Synthetic storage denied', 'SecurityError');}});
                    window.receiptOriginalFetch = window.fetch;
                    window.receiptLostResponse = false;
                    window.fetch = async (...args) => {
                        const response = await window.receiptOriginalFetch(...args);
                        if (!window.receiptLostResponse && /\/intake-receipts$/.test(String(args[0])) && args[1]?.method === 'POST') {
                            window.receiptLostResponse = true;
                            throw new Error('Synthetic confirmation response lost');
                        }
                        return response;
                    };
                ''')
            choose(folder, folder_input=True, submit=True)
            wait.until(lambda x: x.css('[data-upload-preflight-state]').text == 'Selection receipt paused')
            require(len(receipts.recent(matter.matter_id, ACTOR)) == 1, 'Lost response created extra receipts')
            confirm()
            until(lambda: completed(matter), 'Retried folder upload did not finish')
            saved = receipts.recent(matter.matter_id, ACTOR)
            require(len(saved) == 1, 'Storage-denied retry duplicated selection')
            receipt = saved[0]
            require(receipt['counts']['recorded'] == 7 and receipt['counts']['received'] == 4
                and receipt['counts']['skipped'] == 3 and receipt['counts']['searchable'] == 3
                and receipt['counts']['failed'] == 1, 'Selection/transfer/processing accounting differs')
            record_check('Nested selection and storage-denied lost-response retry preserve every row without duplicate receipts')
            driver.css('[data-intake-receipt-open]').click()
            wait.until(lambda x: len(x.all_css('[data-intake-row]')) == 7)
            refresh_page(driver, wait)
            require(len(driver.all_css('[data-intake-row]')) == 7, 'Reload lost selected rows')
            require('Unsupported/opaque.bin' in driver.body(), 'Reload lost skipped path')
            driver.screenshot('synthetic-nested-receipt.png')
            source_links = [a.get_attribute('href') for a in driver.find_elements(By.LINK_TEXT, 'Open source')]
            require(len(source_links) == 3, 'Exact source links missing')
            receipt_url = driver.current_url
            for source_url in source_links:
                navigate_to(driver, source_url, diagnostics=args.output, readiness_timeout=25)
                require('journal passage' in driver.body(), 'Source link opened wrong content')
            record_check('Reload retains skipped reasons; receipt opens all three exact source passages')
            navigate_to(driver, receipt_url, diagnostics=args.output, readiness_timeout=25)
            driver.find_element(By.LINK_TEXT, 'Structured version').click()
            receipt_file = until(lambda: next(downloads.glob('selected-file-receipt*.json'), None), 'Browser receipt download did not finish')
            data = json.loads(receipt_file.read_text())
            require(len(data['items']) == 7 and data['counts']['received'] == 4, 'Downloaded receipt is incomplete')
            navigate_to(driver, base + f'/matters/{matter.slug}/work-product', diagnostics=args.output, readiness_timeout=25)
            driver.css(f'a[href="/matters/{matter.slug}/export"]').click()
            bundle_file = until(lambda: next(downloads.glob('*.zip'), None), 'Browser bundle download did not finish')
            with zipfile.ZipFile(io.BytesIO(bundle_file.read_bytes())) as archive:
                names = [n for n in archive.namelist() if n.startswith('intake/')]
                require(len(names) == 3, 'Complete bundle omitted receipt formats')
                exported = json.loads(archive.read(next(n for n in names if n.endswith('.json'))))
                require(exported == data, 'Bundle and individual receipt differ')
            record_check('Normal browser receipt and work-product bundle downloads contain a coherent complete selection')

            navigate_to(driver, base + f'/matters/{matter.slug}/setup', diagnostics=args.output, readiness_timeout=25)
            choose(folder/'Unsupported/opaque.bin', receipt_only=True, submit=True)
            wait.until(lambda x: x.css('[data-upload-preflight-state]').text == 'Selection receipt saved')
            saved = receipts.recent(matter.matter_id, ACTOR)
            require(len(saved) == 2 and saved[0]['counts']['skipped'] == 1 and saved[0]['counts']['received'] == 0, 'All-skipped selection was not saved')
            record_check('All-skipped selection creates a useful receipt without transferring bytes')

            interrupted = create_matter('Synthetic interrupted receipt')
            resume_file = root/'resume.txt'
            resume_body = b'Synthetic exact resumed source.\n' * 100
            resume_file.write_bytes(resume_body)
            driver.execute_script('''
                    window.receiptOriginalFetch = window.fetch;
                    window.receiptPartialStored = false;
                    window.fetch = async (url, options) => {
                        if (options?.method === 'PUT' && String(url).includes('/upload-sessions/')) {
                            if (!window.receiptPartialStored) {
                                await window.receiptOriginalFetch(url, {...options, body: options.body.slice(0, 7)});
                                window.receiptPartialStored = true;
                            }
                            throw new Error('Synthetic interrupted transfer');
                        }
                        return window.receiptOriginalFetch(url, options);
                    };
                ''')
            choose(resume_file, submit=True)
            wait.until(lambda x: x.execute_script('return window.receiptPartialStored === true'))
            previous = receipts.recent(interrupted.matter_id, ACTOR)[0]
            require(previous['counts']['partial'] == 1, 'Interrupted bytes were not recorded')
            refresh_page(driver, wait)
            choose(resume_file, submit=True)
            until(lambda: completed(interrupted), 'Reloaded upload did not resume')
            current = receipts.recent(interrupted.matter_id, ACTOR)
            require(len(current) == 1 and current[0]['receipt_id'] == previous['receipt_id'], 'Reload created a second selection receipt')
            require(current[0]['counts']['received'] == current[0]['counts']['searchable'] == 1, 'Resumed receipt did not become searchable')
            require(len(bench.workspace.recent_upload_sessions(interrupted.matter_id, ACTOR)) == 1, 'Reload duplicated the upload session')
            document = next(iter(bench.source_store(interrupted).documents.values()))
            require((bench.source_store(interrupted).files/document.stored_name).read_bytes() == resume_body, 'Resumed bytes differ')
            record_check('Interrupted seven-byte transfer resumes after reload with one receipt/session and exact final bytes')
            cancelled = create_matter('Synthetic cancelled selection')
            driver.execute_script(r'''
                    window.receiptOriginalFetch = window.fetch;
                    window.fetch = (url, options) => {
                        if (options?.method === 'PUT') return new Promise((resolve, reject) => {
                            window.receiptCancellationPutWaiting = true;
                            if (options.signal?.aborted) {
                                reject(new DOMException('Aborted', 'AbortError'));
                                return;
                            }
                            options.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), {once:true});
                        });
                        return window.receiptOriginalFetch(url, options);
                    };
                ''')
            choose(resume_file, submit=True)
            wait.until(lambda x: x.execute_script('return window.receiptCancellationPutWaiting === true'))
            until(lambda: bench.workspace.recent_upload_sessions(cancelled.matter_id, ACTOR), 'Cancellation fixture did not start')
            driver.click('[data-upload-cancel]')
            until(lambda: bench.workspace.recent_upload_sessions(cancelled.matter_id, ACTOR)[0].state == 'cancelled', 'Cancel did not finish')
            wait.until(lambda x: x.css('[data-upload-form]').get_attribute('aria-busy') is None)
            driver.execute_script('window.fetch = window.receiptOriginalFetch; arguments[0].value="";', driver.css('[data-file-input]'))
            choose(resume_file, submit=True)
            until(lambda: len(receipts.recent(cancelled.matter_id, ACTOR)) == 2 and receipts.recent(cancelled.matter_id, ACTOR)[0]['counts']['searchable'] == 1, 'Reselection after cancellation did not finish')
            record_check('Explicit cancellation retains its receipt and permits a later deliberate selection')
            # A valid filename can still be excluded by matter-wide capacity.
            # Its original selection observation must survive a later file check.
            capacity_matter = create_matter('Synthetic capacity receipt')
            reserved_sessions = []
            remaining = bench.storage_policy.matter_quota_bytes - 1024
            while remaining:
                batch = []
                batch_size = min(remaining, bench.storage_policy.upload_session_bytes)
                remaining -= batch_size
                while batch_size:
                    size = min(batch_size, bench.storage_policy.document_file_bytes)
                    batch_size -= size
                    name = f'earlier-{len(reserved_sessions)}-{len(batch)}.txt'
                    batch.append({'display_name': name, 'relative_path': 'Earlier/' + name,
                        'media_type': 'text/plain', 'expected_size': size})
                session, _ = bench.create_upload_session(capacity_matter, ACTOR, 'Earlier generated upload', batch)
                reserved_sessions.append(session)
            capacity_file, capacity_body = root/'capacity-limited.txt', b'Generated capacity fixture.\n' * 100
            capacity_file.write_bytes(capacity_body)
            choose(capacity_file, receipt_only=True)
            require('upload capacity remaining' in driver.css('[data-upload-preflight-items]').text,
                'Synthetic selection was not excluded by actual matter capacity')
            confirm()
            wait.until(lambda x: x.css('[data-upload-preflight-state]').text == 'Selection receipt saved')
            capacity_receipt = receipts.recent(capacity_matter.matter_id, ACTOR)[0]
            snapshot = receipts.snapshot(capacity_matter.matter_id, ACTOR, capacity_receipt['receipt_id'])
            row = snapshot['items'][0]
            require(row['preflight_state'] == 'valid' and row['reviewed_state'] == 'over_limit'
                and 'capacity' in row['reviewed_reason'], 'Capacity reason was replaced by the later file check')
            require(len(bench.workspace.recent_upload_sessions(capacity_matter.matter_id, ACTOR)) == len(reserved_sessions),
                'Capacity-excluded selection unexpectedly created an upload session')
            receipt_path = f"/matters/{capacity_matter.slug}/intake/{capacity_receipt['receipt_id']}"
            navigate_to(driver, base + receipt_path, diagnostics=args.output, readiness_timeout=25)
            require('capacity-limited upload plan' in driver.body(),
                'Reloaded receipt lost the reviewed capacity reason')
            before = set(downloads.glob('*.csv'))
            driver.css('a[data-download][href$="format=csv"]').click()
            exported = until(lambda: next((p for p in downloads.glob('*.csv') if p not in before and p.stat().st_size), None),
                'Capacity receipt download did not finish')
            require('capacity-limited upload plan' in exported.read_text(encoding='utf-8-sig'),
                'CSV lost the reviewed capacity reason')
            for session in reserved_sessions:
                bench.workspace.cancel_upload_session(capacity_matter.matter_id, ACTOR, session.upload_session_id)
            require(capacity_file.read_bytes() == capacity_body, 'Capacity fixture original changed')
            record_check('Actual capacity exclusions retain their selection reason through reload and download, separately from valid filename checks')

            for index, invalid_name in enumerate(('   ', 'Generated\u202e name')):
                correction_matter = create_matter(f'Synthetic collection correction {index + 1}')
                if index == 1:
                    driver.execute_script("Object.defineProperty(window, 'localStorage', {configurable:true, get() {throw new DOMException('Synthetic storage denied', 'SecurityError');}});")
                choose(folder/'North/report.txt')
                field = driver.css('[data-upload-collection-name]')
                field.clear()
                field.send_keys(invalid_name)
                confirm(name_collection=False)
                if invalid_name.strip():
                    wait.until(lambda x: x.css('[data-upload-preflight-state]').text == 'Selection receipt paused')
                else:
                    require(not field.get_attribute('value'), 'Whitespace name was not rejected locally')
                require(not receipts.recent(correction_matter.matter_id, ACTOR), 'Invalid name unexpectedly created a receipt')
                field.clear()
                field.send_keys('Corrected generated collection')
                if index == 0:
                    # Hold the final status response after durable processing has
                    # completed, so server readiness cannot mask browser busy state.
                    hold_response(r'/upload-sessions/[^/?]+\?compact=1$', terminal=True)
                confirm()
                if index == 0:
                    wait.until(lambda x: x.execute_script('return typeof window.releaseHeld === "function"'))
                    until(lambda correction_matter=correction_matter: completed_on_server(correction_matter), 'Held upload did not finish on the server')
                    for selector in ('[data-file-input]', '[data-folder-input]', '[data-file-chooser]', '[data-folder-chooser]', '[data-upload-collection-name]', '[data-upload-preflight-cancel]'):
                        require(not driver.css(selector).is_enabled(), 'Upload control still enabled before browser confirmation finished: ' + selector)
                    driver.execute_script('window.releaseHeld();')

                until(lambda correction_matter=correction_matter: completed(correction_matter), 'Corrected collection name could not confirm the same selected files')
                corrected = receipts.recent(correction_matter.matter_id, ACTOR)
                require(len(corrected) == 1 and corrected[0]['collection_name'] == 'Corrected generated collection',
                    'Retry restored a rejected name or created extra receipts')
                if index == 0:
                    old_link = driver.css('[data-intake-receipt-open]').get_attribute('href')
                    driver.execute_script("document.querySelector('[data-file-input]').value = '';")
                    choose(folder/'Unsupported/opaque.bin', receipt_only=True)
                    require(not driver.css('[data-intake-receipt-link]').is_displayed(),
                        'A new unconfirmed selection still opens the prior receipt')
                    confirm()
                    wait.until(lambda x: x.css('[data-upload-preflight-state]').text == 'Selection receipt saved')
                    require(driver.css('[data-intake-receipt-open]').get_attribute('href') != old_link,
                        'A newly saved selection still points at its predecessor')
                    record_check('Held completion disables intake controls until browser readiness; a subsequent selection opens its own receipt')
            record_check('Rejected collection names can be corrected without reselecting files or clearing storage, including storage-denied retries')

            full_matter = create_matter('Synthetic receipt capacity recovery')
            # Exercise the real default limit with sealed skips and bound empty uploads;
            # the browser then attempts one additional actual selection.
            def full_receipt_count():
                return bench.workspace.connection.execute('SELECT count(*) FROM workbench_intake_receipt WHERE matter_id=?', (full_matter.matter_id,)).fetchone()[0]
            unbound_receipt_id = ''
            for index in range(1_000):
                bound, title = index >= 10, f'Generated pending selection {index + 1}'
                receipt = receipts.create(full_matter.matter_id, ACTOR, selection_key=f'{index:032x}',
                    selection_fingerprint='e' * 64, selected_count=1, eligible_indexes=[0] if bound else [],
                    collection_name=title)
                receipts.append(full_matter.matter_id, ACTOR, receipt['receipt_id'], start=0,
                    files=[{'name': 'record.txt' if bound else 'opaque.bin',
                        'relative_path': 'Generated/record.txt' if bound else 'Generated/opaque.bin',
                        'size': 48, 'media_type': 'text/plain' if bound else ''}],
                    reviewed_states=['valid' if bound else 'unsupported'], document_limit=1024, media_limit=2048,
                    malware_scan_mode='off', scanner_ready=True)
                receipts.seal(full_matter.matter_id, ACTOR, receipt['receipt_id'])
                if bound:
                    latest_session, _ = bench.create_upload_session(full_matter, ACTOR, title,
                        [{'display_name': 'record.txt', 'relative_path': 'Generated/record.txt',
                            'media_type': 'text/plain', 'expected_size': 48}],
                        intake_receipt_id=receipt['receipt_id'], intake_ordinals=[0])
                elif not unbound_receipt_id:
                    unbound_receipt_id = receipt['receipt_id']
            choose(folder/'Unsupported/opaque.bin', receipt_only=True, submit=True)
            wait.until(lambda x: x.css('[data-upload-preflight-state]').text == 'Selection receipt paused')
            require('receipt capacity is full' in driver.body(),
                'The real receipt count limit did not give a recovery message')
            require(full_receipt_count() == 1_000, 'Rejected selection exceeded receipt capacity')
            removable = receipts.recent(full_matter.matter_id, ACTOR)[0]
            def discard_from_browser(receipt_id):
                navigate_to(driver, base + f"/matters/{full_matter.slug}/intake/{receipt_id}", diagnostics=args.output, readiness_timeout=25)
                driver.click('.intake-receipt-discard summary')
                driver.css('.intake-receipt-discard input[name=confirm]').click()
                driver.css('.intake-receipt-discard button').click()
                wait.until(lambda _: 'Receipt discarded.' in page_text(driver))
            discard_from_browser(removable['receipt_id'])
            require(bench.workspace.upload_session_record(full_matter.matter_id, ACTOR,
                latest_session.upload_session_id).state == 'cancelled', 'Empty upload remained active after owner cleanup')
            require(full_receipt_count() == 999, 'Owner discard did not release receipt capacity')
            choose(folder/'Unsupported/opaque.bin', receipt_only=True, submit=True)
            wait.until(lambda x: x.css('[data-upload-preflight-state]').text == 'Selection receipt saved')
            require(full_receipt_count() == 1_000, 'Selection could not recover after owner cleanup')
            discard_from_browser(unbound_receipt_id)
            require(full_receipt_count() == 999, 'Owner cleanup of a sealed all-skipped receipt did not release capacity')
            record_check('Real receipt capacity refuses excess selections; owner cleanup cancels an empty bound upload, admits a new receipt and also removes sealed skips')

            for relative, body in fixtures.items():
                require((folder/relative).read_bytes() == body, 'Original selected fixture changed')
            record_check('All external originals remain byte-identical')
            report['passed'] = True
            print(json.dumps(report, indent=2))
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
