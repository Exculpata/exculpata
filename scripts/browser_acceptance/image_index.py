"""Actual file and folder selectors for LFP, DII, DAT and OPT."""
from browser_acceptance.runtime import ACTOR, By, Keys, Select, scratch
from browser_navigation import navigate_to
from tests.selection_scenarios import CountingScanner
import hashlib
import json
import os
from browser_acceptance.upload_probe import CONFIRM, UploadProbe
from browser_acceptance.selections import (check, wait_until, select_files, dispatch_files)

def _image_index_selection(driver, input_element, fixtures, *, folder):
    """Dispatch actual File bytes through the existing file/folder change handler."""
    dispatch_files(driver, input_element, (
        (name, f"Generated/{name}" if folder else "", body, "text/plain") for name, body in fixtures))

def verify_reference_qc(driver, wait, bench):
    """Compare a late DAT reference and confirm the untouched selection through the UI."""
    from case_intelligence.intake_receipts import IntakeReceipts

    matter = bench.create_matter("Synthetic reference inspection", "Generated folder selection", ACTOR)
    driver.go(f"/matters/{matter.slug}/setup", page_load_timeout=20, readiness_timeout=20)
    def inspect_for(basis):
        driver.css("[data-inspect-production]").send_keys(Keys.ENTER)
        wait.until(lambda d: d.all_css(f'[data-reference-mapping="{basis}"]'))

    def choose_dat(name):
        chooser = Select(driver.css("exculpata-production-inspection select"))
        option = next(item for item in chooser.options if item.text.endswith("/" + name))
        chooser.select_by_value(option.get_attribute("value"))

    def mapping_editor():
        editor = driver.css("exculpata-dat-mapping")
        details = editor.find_element(By.TAG_NAME, "details")
        if details.get_dom_attribute("open") is None:
            details.find_element(By.TAG_NAME, "summary").send_keys(Keys.ENTER)
        return editor

    with scratch() as tmp:
        folder = tmp / "Delivery"
        folder.mkdir()
        # The suite's 128-byte file limit also applies to this real upload.
        data = b"PATH\x14SIDE\ncase note.txt\x14case note.txt\n" + b"\x14\n" * 20 + b"missing note.txt\x14missing copy.txt\n"
        (folder / "main index.dat").write_bytes(data)
        (folder / "case note.txt").write_bytes(b"Generated companion text.")
        select_files(driver.by_id("source-folder"), [folder])
        inspect = wait.until(lambda d: (
            button if (button := d.css('[data-inspect-production]')).is_displayed() and button.is_enabled() else False))
        inspect.send_keys(Keys.ENTER)
        wait.until(lambda d: "Showing 20 of 22 documents" in d.css("[data-production-inspection-status]").text)
        for status, expected in (("matched", "1"), ("missing", "1"), ("ambiguous", "0")):
            element = driver.css(f'[data-reference-count="{status}"]')
            check(element.text == expected, f"incorrect complete reference count for {status}")
        findings = driver.css("[data-reference-findings]").text
        check('Record 22' in findings and 'line 23' in findings and ('missing note.txt' in findings),
              'the path after the record sample has no cited finding')
        sample = driver.css("[data-production-inspection-rows]").text
        check('case note.txt' in sample and 'Exact path match' in sample and ('missing note.txt' not in sample),
              'the sample did not show its exact match separately from the late finding')
        editor = mapping_editor()
        editor.find_element(By.CSS_SELECTOR, "[data-profile-producer]").send_keys("Generated inspection producer")
        editor.find_element(By.CSS_SELECTOR, '[data-role="native_path"]').send_keys("SIDE")
        inspect_for("custom")
        custom = driver.css("[data-reference-findings]").text
        check('missing copy.txt' in custom and 'missing note.txt' not in custom,
              'custom DAT paths did not replace the default role')
        receipts = IntakeReceipts(bench.workspace)
        check(not receipts.recent(matter.matter_id, ACTOR)
              and not bench.workspace.recent_upload_sessions(matter.matter_id, ACTOR)
              and not bench.source_store(matter).documents,
              'temporary inspection admitted the selection')
        driver.css(CONFIRM).send_keys(Keys.ENTER)
        wait_until(lambda: len(bench.source_store(matter).documents) == 2, "confirmed originals did not arrive")
        check(len(receipts.recent(matter.matter_id, ACTOR)) == 1, "confirmation did not save one receipt")

        driver.go(f"/matters/{matter.slug}/setup", page_load_timeout=20, readiness_timeout=20)
        second = folder.rename(tmp / "Second livraison α")
        (second / "alternate index.dat").write_bytes(b"PATH\x14SIDE\ncase note.txt\x14missing copy.txt\n")
        select_files(driver.by_id("source-folder"), [second])
        wait.until(lambda d: d.css("[data-inspect-production]").is_displayed())
        choose_dat("main index.dat")
        inspect_for("standard")
        editor = mapping_editor()
        editor.find_element(By.CSS_SELECTOR, "[data-profile-producer]").send_keys("Generated inspection producer")
        editor.find_element(By.CSS_SELECTOR, "[data-load-profile]").send_keys(Keys.ENTER)
        wait.until(lambda _driver: editor.find_element(By.CSS_SELECTOR, '[data-role="native_path"]').get_attribute("value") == "SIDE")
        inspect_for("custom")
        check('missing copy.txt' in driver.css('[data-reference-findings]').text,
              'reused producer mapping was not used in the selection check')
        choose_dat("alternate index.dat")
        inspect_for("standard")
        mapping_editor().find_element(By.CSS_SELECTOR, "[data-profile-producer]").send_keys("Incomplete producer")
        choose_dat("main index.dat")
        inspect_for("custom")
        check('missing copy.txt' in driver.css('[data-reference-findings]').text,
              "switching DATs lost the selected mapping or applied the other DAT's draft")
        choose_dat("alternate index.dat")
        inspect_for("standard")
        editor = mapping_editor()
        check(editor.find_element(By.CSS_SELECTOR, '[data-profile-producer]').get_attribute('value') == 'Incomplete producer',
              'the unfinished mapping could not be reopened')
        editor.find_element(By.CSS_SELECTOR, "[data-clear-profile]").send_keys(Keys.ENTER)
        choose_dat("main index.dat")
        # Check the UTF-8 wire boundary with real Unicode folder paths and a saved mapping.
        chooser = driver.css("exculpata-production-inspection select")
        manifest = {
            "index": int(chooser.get_attribute("value")),
            "dat_profile": {"sha256": hashlib.sha256(data).hexdigest(), "fields": {"SIDE": "native_path"}},
            "files": [[f"{second.name}/{path.name}", True] for path in second.iterdir()],
        }
        size = len(json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        set_limit = "document.querySelector('[data-upload-form]').dataset.maxPreflightRequestBytes = arguments[0]"
        driver.execute_script(set_limit, size)
        inspect_for("custom")
        driver.execute_script(set_limit, size - 1)
        driver.css("[data-inspect-production]").send_keys(Keys.ENTER)
        wait.until(lambda d: "Only the index was inspected." in d.css("[data-production-inspection-details]").text)
        check(not driver.all_css('[data-reference-count]'), 'index-only inspection claimed selection-wide coverage')
        check(driver.css(CONFIRM).is_enabled(), 'index-only preview blocked normal confirmation')
        check(len(receipts.recent(matter.matter_id, ACTOR)) == 1, 'inspecting a second selection created a receipt')

def review_image_indexes(driver, wait, bench):
    """Both pickers reach real confirmation; every safety control remains active."""
    from tests.fixtures.load_files.generate_image_indexes import minimal_image_index

    scanner, original_scanner = CountingScanner(), bench.malware_scanner
    bench.malware_scanner = scanner
    fixtures = [
        ("generated_index.LFP", minimal_image_index(".lfp")),
        ("generated_index.DII", minimal_image_index(".dii")),
        ("control_file.DAT", "þAþ\x14þBþ\nþoneþ\x14þtwoþ\n".encode()),
        ("control_file.OPT", b"SYN7,VOL,red.png,Y,,,1\n"),
    ]
    check(all(0 < len(body) <= 128 for _, body in fixtures), "generated fixtures exceed the existing document limit")
    completed = []

    def opened(selector, label, *, ready=True, outcome="clean"):
        scanner.ready, scanner.outcome = ready, outcome
        matter = bench.create_matter(f"Synthetic image index {label}", "Generated intake acceptance", ACTOR)
        driver.go(f"/matters/{matter.slug}/setup", page_load_timeout=20, readiness_timeout=20)
        for input_id in ("source-files", "source-folder"):
            element = wait.until(lambda d, input_id=input_id: d.by_id(input_id))
            accepted = set(element.get_attribute("accept").split(","))
            check({'.dat', '.opt', '.lfp', '.dii'} <= accepted,
                  f'{input_id} does not offer all supported load-file types')
        return matter, driver.by_id(selector)

    reviewed = UploadProbe(driver).rows

    def mapping_form():
        button = driver.css("[data-inspect-production]")
        button.send_keys(Keys.SPACE)
        mapping = wait.until(lambda d: (
            element if (element := d.find_element(By.TAG_NAME, "exculpata-dat-mapping")).is_displayed() else None))
        details = mapping.find_element(By.TAG_NAME, "details")
        if not details.get_property("open"):
            details.find_element(By.TAG_NAME, "summary").click()
        return mapping

    def confirmed(matter, expected):
        confirm = driver.css(CONFIRM)
        check(confirm.is_enabled(), "eligible image-index selection cannot be confirmed")
        confirm.send_keys(Keys.ENTER)
        wait_until(lambda: bench.workspace.recent_upload_sessions(matter.matter_id, ACTOR),
                    "image-index confirmation did not create an upload session")
        session = wait_until(lambda: (
            candidate if (candidate := bench.workspace.recent_upload_sessions(matter.matter_id, ACTOR)[0]).state
            in {"complete", "partial"} else None), "image-index upload did not finish", seconds=30)
        _, items = bench.workspace.upload_session(matter.matter_id, ACTOR, session.upload_session_id)
        check(session.item_count == expected and len(items) == expected,
              'post-preflight validation lost an eligible file')
        return items

    original_reserve = os.environ.get("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB")
    os.environ["CASE_INTELLIGENCE_STORAGE_RESERVE_GIB"] = "0"
    try:
        driver.set_window_size(1536, 1024)
        verify_reference_qc(driver, wait, bench)
        completed.append("Whole-index reference counts and late findings precede receipt confirmation")
        for selector in ("source-files", "source-folder"):
            folder = selector == "source-folder"
            matter, element = opened(selector, f"{selector} clean")
            before_scans = scanner.scan_calls
            _image_index_selection(driver, element, fixtures, folder=folder)
            rows = reviewed(len(fixtures))
            check(all((row.get_attribute('data-state') == 'valid' for row in rows)),
                  'a supported image index or DAT/OPT control was not eligible')
            check(all(('Security scan required and not run yet for upload' in driver.open_selection(row) for row in rows)),
                  'preflight claimed completed scanning or lost the required policy')
            check(scanner.scan_calls == before_scans, "preflight scanned image-index contents")
            check(not bench.workspace.recent_upload_sessions(matter.matter_id, ACTOR),
                  'selection created an upload session before confirmation')
            check(not bench.source_store(matter).documents, "selection saved originals before confirmation")
            if folder:
                options = driver.by_id("production-index").find_elements(By.TAG_NAME, "option")
                check(len(options) == len(fixtures), "inspection did not offer every eligible load file")
                for option, (name, _) in zip(options, fixtures, strict=True):
                    option.click()
                    driver.css("[data-inspect-production]").send_keys(Keys.ENTER)
                    result = wait.until(lambda d, name=name: (
                        summary if name in (summary := d.css("[data-production-inspection-status]").text)
                        and "Showing" in summary else False))
                    check(name.rsplit(".", 1)[1] in result, "inspection omitted the detected format")
                    check(driver.all_css('[data-production-inspection-rows] > li'),
                          'inspection returned no sample records')
                check(scanner.scan_calls == before_scans + len(fixtures), "inspection skipped required scans")
                check(not bench.workspace.recent_upload_sessions(matter.matter_id, ACTOR)
                      and not bench.source_store(matter).documents,
                      'inspection started an upload')
                options[2].click()
                mapping = mapping_form()
                mapping.find_element(By.CSS_SELECTOR, "[data-profile-producer]").send_keys("Generated producer")
                mapping.find_element(By.CSS_SELECTOR, '[data-role="begin_bates"]').send_keys("A")
                mapping.find_element(By.CSS_SELECTOR, '[data-role="text_path"]').send_keys("B")
            driver.screenshot(f'lfp-dii-{selector}-preflight.png')
            items = confirmed(matter, len(fixtures))
            check(all(item.state != "failed" for item in items), "supported image-index admission failed")
            store = bench.source_store(matter)
            wait_until(lambda store=store: len(store.documents) == len(fixtures)
                        and all(document.state == "ready" for document in store.documents.values()),
                        "stored-only image indexes did not become ready", seconds=30)
            expected = {f"Generated/{name}" if folder else name: body for name, body in fixtures}
            check({document.relative_path for document in store.documents.values()} == set(expected),
                  'saved image-index paths differ from the selected file/folder descriptors')
            for document in store.documents.values():
                body = expected[document.relative_path]
                check(store.source_path(document.document_id, verify_digest=True).read_bytes() == body,
                      'image-index original bytes changed')
                check(document.digest == hashlib.sha256(body).hexdigest(), "image-index digest changed")
                check(not tuple(document.iter_parsed_units()) and document.page_count == 0,
                      'image-index admission invented searchable text or pages')
            check(scanner.scan_calls > before_scans, "confirmation bypassed the required content scan")
            completed.append(f"{selector}:LFP,DII,DAT,OPT saved through real confirmation")
            if folder:
                from case_intelligence.intake_receipts import IntakeReceipts

                receipts = IntakeReceipts(bench.workspace)
                saved = receipts.producer_profile(matter.matter_id, ACTOR, "Generated producer")
                check(saved and saved['fields'] == {'A': 'begin_bates', 'B': 'text_path'},
                      'producer mapping did not reach receipt')
                driver.go(f"/matters/{matter.slug}/setup", page_load_timeout=20, readiness_timeout=20)
                element = wait.until(lambda d, selector=selector: d.by_id(selector))
                _image_index_selection(driver, element, [("Second production.DAT", fixtures[2][1])], folder=True)
                reviewed(1)
                mapping = mapping_form()
                mapping.find_element(By.CSS_SELECTOR, "[data-profile-producer]").send_keys("Generated producer")
                mapping.find_element(By.CSS_SELECTOR, "[data-load-profile]").click()
                wait.until(lambda _, mapping=mapping: mapping.find_element(By.CSS_SELECTOR, '[data-role="begin_bates"]').get_property("value") == "A")
                check(mapping.find_element(By.CSS_SELECTOR, '[data-role="text_path"]').get_property('value') == 'B',
                      'produced text path was lost when reusing a mapping')
                check(len(receipts.recent(matter.matter_id, ACTOR)) == 1, "looking up a mapping created a receipt")
                check('Generated producer' not in driver.execute_script('return JSON.stringify(localStorage);'),
                      'producer name persisted in browser storage')
                _image_index_selection(driver, element, [("Changed headings.DAT", "X\x14B\none\x14two\n".encode())], folder=True)
                reviewed(1)
                mapping = mapping_form()
                mapping.find_element(By.CSS_SELECTOR, "[data-profile-producer]").send_keys("Generated producer")
                mapping.find_element(By.CSS_SELECTOR, "[data-load-profile]").click()
                wait.until(lambda _, mapping=mapping: "Unavailable headings: A" in mapping.text)
                confirm = driver.css(CONFIRM)
                confirm.send_keys(Keys.SPACE)
                wait.until(lambda _, mapping=mapping: "Choose exact headings" in mapping.text)
                check(len(receipts.recent(matter.matter_id, ACTOR)) == 1, "a missing mapped heading reached a receipt")
                completed.append("producer DAT mapping reaches the receipt, can be reused and detects missing headings")

            matter, element = opened(selector, f"{selector} blocked types")
            rejected = [("blocked_type.unsupported", b"generated"), ("oversize_index.LFP", b"x" * 129),
                        ("empty_index.DII", b""), fixtures[0], fixtures[0]]
            _image_index_selection(driver, element, rejected, folder=folder)
            rows = reviewed(len(rejected))
            check([row.get_attribute("data-state") for row in rows] ==
                     ["unsupported", "over_limit", "failed", "valid", "duplicate_candidate"],
                     "unsupported, size, empty or duplicate-path controls changed")
            check(not bench.workspace.recent_upload_sessions(matter.matter_id, ACTOR),
                  'blocked selection created an upload session')
            maximum = int(driver.css("[data-upload-form]").get_attribute("data-max-upload-items"))
            _image_index_selection(driver, element,
                [(f"count-{number:05d}.LFP", fixtures[0][1]) for number in range(maximum + 1)], folder=folder)
            wait.until(lambda d: "Choose no more than" in d.css("[data-upload-preflight-status]").text)
            check(not driver.css(CONFIRM).is_enabled(), 'excessive selection count became eligible')

            matter, element = opened(selector, f"{selector} scanner unavailable", ready=False)
            before_scans = scanner.scan_calls
            _image_index_selection(driver, element, fixtures[:2], folder=folder)
            rows = reviewed(2)
            check(all((row.get_attribute('data-state') == 'needs_attention' for row in rows)),
                  'unavailable required scanner allowed image-index eligibility')
            confirm = driver.css(CONFIRM)
            check(confirm.is_enabled() and confirm.text == 'Save selection receipt',
                  'an all-skipped selection did not offer a receipt')
            confirm.send_keys(Keys.ENTER)
            wait.until(lambda d: "No file bytes were uploaded." in d.css("[data-upload-preflight-status]").text)
            receipt_url = driver.css("[data-intake-receipt-open]").get_attribute("href")
            navigate_to(driver, receipt_url, diagnostics=driver.output, page_load_timeout=20, readiness_timeout=20)
            receipt_rows = driver.all_css("[data-intake-row]")
            check(len(receipt_rows) == 2 and all(
                row.get_attribute("data-disposition") == "skipped"
                and row.get_attribute("data-transfer") == "not_received" for row in receipt_rows),
                "the receipt did not account for both scanner-blocked selections")
            check(not bench.workspace.recent_upload_sessions(matter.matter_id, ACTOR)
                  and not bench.source_store(matter).documents
                  and scanner.scan_calls == before_scans,
                  'saving the scanner-unavailable receipt transferred or scanned a file')

            for outcome in ("infected", "indeterminate"):
                matter, element = opened(selector, f"{selector} {outcome}", outcome=outcome)
                before_scans = scanner.scan_calls
                _image_index_selection(driver, element, fixtures[:2], folder=folder)
                check(all((row.get_attribute('data-state') == 'valid' for row in reviewed(2))),
                      'ready scanner did not permit metadata-only selection')
                check(scanner.scan_calls == before_scans, "preflight falsely performed a content scan")
                items = confirmed(matter, 2)
                check(all(item.state == "failed" for item in items), "non-clean scan admitted image-index bytes")
                check(not bench.source_store(matter).documents and scanner.scan_calls > before_scans,
                      'non-clean image index escaped the real scan decision')
            completed.append(f"{selector}:type,size,empty,count,duplicate and scanner controls retained")
    finally:
        bench.malware_scanner = original_scanner
        if original_reserve is None:
            os.environ.pop("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", None)
        else:
            os.environ["CASE_INTELLIGENCE_STORAGE_RESERVE_GIB"] = original_reserve
    return {"checks": completed, "scan_calls": scanner.scan_calls}
