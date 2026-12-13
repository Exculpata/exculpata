"""Common manual entity review and optional discovery checks."""
from browser_acceptance.runtime import ACTOR, By, Keys, Select, arguments, page_text, record_into, scratch, serve, synthetic_app
from browser_navigation import evidence_passage
from functools import partial
from urllib.parse import urlencode, urlparse
from selenium.common.exceptions import StaleElementReferenceException

def review(*, discovery):
    args, checks = arguments(fresh=True), []
    record = record_into(checks)
    with scratch() as root:
        originals = []
        date = ' on 03/04/2026' if discovery else ''
        for name, text in [('depot', f'Alex Example visited the synthetic depot{date}.'),
                           ('archive', f'Alex Example called the synthetic archive{date}.')]:
            path = root / f'generated-{name}.txt'
            path.write_text(text)
            originals.append(path)
        app = synthetic_app(root / 'runtime', background_ingestion=True)
        result = dict(synthetic=True, success=False, checks=checks)
        with serve(app, args) as host, host.record(result):
            base = host.base
            def browser():
                return host.browser(ignored=(StaleElementReferenceException,) if discovery else None)
            driver = browser()
            wait, go = driver.wait, driver.go
            fill = driver.fill
            click = driver.submit_and_wait
            body = partial(page_text, driver)
            slug = driver.new_matter('Generated entity review')
            prefix = f'/matters/{slug}'
            go(prefix + '/setup')
            label = 'entity-discovery' if discovery else 'entities'
            fill('[data-upload-collection-name]', f'Synthetic {label} collection')
            driver.by_id('source-files').send_keys('\n'.join(str(path) for path in originals))
            wait.until(lambda d: d.css('[data-upload-preflight-confirm]').is_enabled())
            driver.click('[data-upload-preflight-confirm]')
            bench = app.state.workbench
            matter = bench.matter(slug, ACTOR)
            wait.until(lambda _: len([d for d in bench.source_store(matter).documents.values() if d.state == 'ready']) == 2)
            record('Two synthetic originals uploaded and searchable without a model')
            if discovery:
                from case_intelligence.intake_receipts import IntakeReceipts
                receipt = IntakeReceipts(bench.workspace).recent(matter.matter_id, ACTOR)[0]
                go(prefix + '/intake/' + receipt['receipt_id'])
                click('a[href*="/entities?return_to="]')
                assert 'No frozen text-review population yet' in body()
                click('a[href*="/intake/"]')
                assert 'Selected-file receipt' in body()
                record('Intake receipt leads to discovery readiness and preserves the receipt return path')
            go(prefix + '/entities')
            assert 'No entities yet' in body()
            field = driver.css('input[name=display_name]')
            field.send_keys('Alex Example', Keys.TAB, Keys.TAB, Keys.TAB, 'A. Example', Keys.TAB, Keys.ENTER)
            wait.until(lambda _: 'Original-source mentions (0)' in body())
            entity_path = urlparse(driver.current_url).path
            record('Visible empty state and keyboard creation of a person with an alias')
            for term in ('depot', 'archive'):
                go(prefix + '/exact-search?q=' + term)
                page = driver.find_element(By.TAG_NAME, 'html')
                driver.click('.find-document [data-evidence-drawer-link]')
                pane = evidence_passage(driver, term)
                assert page == driver.find_element(By.TAG_NAME, 'html')
                if term == 'archive':
                    click('.support-header-open')
                else:
                    if pane.find_elements(By.CSS_SELECTOR, '.evidence-receipt summary'):
                        pane.find_element(By.CSS_SELECTOR, '.evidence-receipt summary').click()
                click('a[href*="/entities?support="]')
                assert 'Selected original passage' in body()
                click('form:has(input[value="attach"]) button')
                assert 'Original-source mentions' in body()
                back = driver.find_element(By.LINK_TEXT, 'Return to source review')
                assert term not in back.get_attribute('href')
                back.click()
                if term == 'archive':
                    wait.until(lambda d: urlparse(d.current_url).path == prefix + '/exact-search')
                    assert not urlparse(driver.current_url).query
                else:
                    evidence_passage(driver, term)
                go(entity_path)
            assert 'Original-source mentions (2)' in body()
            detail = bench.entity_service(matter).detail(matter.matter_id, ACTOR, entity_path.split('/')[-1])
            assert len(detail[1]) == 2
            driver.screenshot('entity-desktop.png')
            for index in range(2):
                go(entity_path)
                driver.click(driver.find_elements(By.LINK_TEXT, 'Open original passage')[index])
                evidence_passage(driver, 'Alex Example')
                assert urlparse(driver.current_url).path == entity_path
            record('Two exact source passages attached to one identity and both reopened from its detail page')
            go(prefix + '/entities')
            fill('input[name=display_name]', 'Alex Example')
            click('.notebook-item-form button')
            assert 'Original-source mentions (0)' in body()
            assert bench.entity_service(matter).list(matter.matter_id, ACTOR)[1] == 2
            record('Another same-name person remains distinct, with no automatic alias merge')
            go(entity_path)
            other = browser()
            other.go(entity_path)
            other.fill('input[name=display_name]', 'Alex Example — reviewed')
            other.submit_and_wait('.notebook-item-form button')
            fill('input[name=display_name]', 'Unsaved synthetic correction')
            fill('textarea[name=aliases]', 'Unsaved synthetic alias')
            click('.notebook-item-form button')
            assert 'changed since you opened' in body() and 'Alex Example — reviewed' in body()
            assert driver.css('input[name=display_name]').get_attribute('value') == 'Unsaved synthetic correction'
            assert driver.css('textarea[name=aliases]').get_attribute('value') == 'Unsaved synthetic alias'
            driver.screenshot('entity-conflict.png')
            record('Shared-edit conflict preserves the submitted name and aliases alongside the current saved identity')
            driver.viewport()
            assert driver.execute_script('return innerWidth') == 390
            driver.check_reflow()
            driver.screenshot('entity-mobile.png')
            driver.execute_script("arguments[0].scrollIntoView({block:'start',behavior:'instant'})", driver.by_id('entity-form-heading'))
            driver.screenshot('entity-mobile-recovery.png')
            record('390-pixel reflow without horizontal page overflow')
            driver.desktop()
            click('.notebook-item-form button')
            assert 'Unsaved synthetic correction' in body()
            explicit = prefix + '/exact-search?q=depot'
            go(prefix + '/entities?' + urlencode(dict(return_to=explicit)))
            driver.find_element(By.LINK_TEXT, 'Return to source review').click()
            wait.until(lambda d: d.current_url == base + explicit)
            record('Explicit review return keeps its query while the drawer omits it from generated links')
            if discovery:
                # Populate slice-12 durable coverage without making an AI call.
                from case_intelligence.full_text_review import FullTextReviewLedger
                bench.full_review.close()
                _, version = bench.workspace.create_review_criterion(matter.matter_id, ACTOR,
                    title='Generated entity discovery', instructions='Review synthetic people.')
                run = bench.workspace.queue_review_run(matter.matter_id, ACTOR, version.criterion_version_id,
                    run_kind='full', review_mode='full_text')
                run = bench.workspace.claim_review_run('synthetic-browser-coverage')
                decision = bench.workspace.next_review_decision(run.run_id)
                document = bench.source_store(matter).get(decision.document_id)
                FullTextReviewLedger(bench.workspace).inventory(run, decision, document.parsed_units(), current_source=lambda: True)
                bench.workspace.fail_review_run(run.run_id, 'Synthetic inventory fixture finished; no generation requested.')
                go(prefix + '/entities')
                guided = driver.css('details.guided-discovery')
                if guided.get_attribute('open') is None:
                    guided.find_element(By.CSS_SELECTOR, ':scope > summary').click()
                guided.find_element(By.CSS_SELECTOR, ':scope > details > summary').click()
                click('a.button[href*="/entity-discovery/"]')
                assert '1 not yet inventoried' in body()
                click('form:has(input[value="discover"]) button')
                assert '1 units processed' in body()
                record('Discovery processes an inventoried unit without a model and shows remaining uninventoried sources honestly')
                assert '/entity-discovery/' in driver.current_url
                assert 'No runnable units remain' in body()
                driver.screenshot('guided-discovery-desktop.png')
                driver.viewport()
                driver.check_reflow()
                driver.screenshot('guided-discovery-mobile.png')
                driver.desktop()
                assert len(driver.all_css('[data-discovery-unit]')) == 1
                assert 'Showing up to 50 units' in body()
                record('Coverage details use a separate bounded source and unit page')
                rows = bench.entity_service(matter).list(matter.matter_id, ACTOR)[0]
                date = next(row for row in rows if row['entity_type'] == 'date')
                go(prefix + '/entities/' + date['entity_id'])
                assert '03/04/2026' in body() and 'unresolved' in body()
                assert 'Suggested' in body()
                click('a[href*="/assertions/new"][href*="support="]:not([href*="support=&"])')
                assert 'Selected original passage' in body() and '03/04/2026' in body()
                assert 'No events or assertions yet' in (go(prefix + '/chronology') or body())
                record('Suggested date retains ambiguity and cited event handoff; opening the form creates no event')
                discovered = next(row for row in rows if row['extractor_version'] and row['entity_type'] == 'person')
                discovered_path = prefix + '/entities/' + discovered['entity_id']
                go(discovered_path)
                assert 'Machine occurrence:' in body() and 'deterministic-entities-v1' in body()
                driver.screenshot('discovery-desktop.png')
                click('form:has(input[value="merge"]) button')
                assert 'Undo merge' in body()
                click('form:has(input[value="undo"]) button')
                assert 'Original-source mentions (1)' in body()
                record('Reviewer confirms a candidate merge and undoes it without losing the extracted mention')
                driver.viewport()
                driver.check_reflow()
                driver.screenshot('discovery-mobile.png')
                heading = driver.find_element(By.XPATH, "//h2[text()='Reviewer reconciliation']")
                driver.execute_script("arguments[0].scrollIntoView({block:'start',behavior:'instant'})", heading)
                driver.screenshot('reconciliation-mobile.png')
                record('Discovery and reconciliation reflow at 390 pixels with native labeled controls')
                driver.desktop()
                go(prefix + '/entities')
                fill('input[name=display_name]', 'Unrelated synthetic identity')
                click('.notebook-item-form button')
                target = next(row for row in rows if not row['extractor_version'] and row['display_name'] == 'Alex Example')
                target = bench.entity_service(matter).detail(matter.matter_id, ACTOR, target['entity_id'])[0]
                driver.click('details:has(select[name=mention_id]) summary')
                fill('input[name=target_id]', target['entity_id'])
                fill('input[name=target_revision]', str(target['revision']))
                Select(driver.css('select[name=action]')).select_by_value('alias')
                click('form:has(select[name=action]) button')
                assert 'Undo alias' in body() and 'Original-source mentions (0)' in body()
                click('form:has(input[value="undo"]) button')
                record('Dissimilar empty manual identities can confirm and undo an alias without selecting a split mention')
            result.update(success=True, browser=driver.capabilities["browserVersion"])
