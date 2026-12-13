#!/usr/bin/env python3
"""Synthetic browser acceptance for explicit all-text review and coverage."""
from browser_acceptance.runtime import By, arguments, downloads_in, scratch, serve, synthetic_app
from tests.review_scenarios import SyntheticGenerator, bicycle_review
from browser_navigation import evidence_passage
import argparse
import json
from browser_acceptance.inspection import CONTRAST
from pathlib import Path

def measure_ledger_contrast(driver, output: Path) -> dict:
    """Measure the populated ledger, compositing actual ancestor backgrounds."""
    original_accent = driver.execute_script('return document.documentElement.dataset.accent')
    original_theme = driver.execute_script('return document.documentElement.dataset.theme')
    report = {'synthetic_only': True, 'passed': False, 'minimum_text_ratio': 4.5, 'themes': {}}
    driver.viewport(1440, 1000)
    try:
        from browser_appearance import APPEARANCES
        for mode, accent in APPEARANCES:
            theme = f'{mode}-{accent}'
            driver.execute_script("document.documentElement.dataset.theme=arguments[0];document.querySelectorAll('[data-theme-picker]').forEach(select=>select.value=arguments[0])", mode)
            driver.execute_script("document.documentElement.dataset.accent=arguments[0]", accent)
            cells = driver.all_css('.text-review-ledger th, .text-review-ledger td, .text-review-ledger td a')
            assert len(driver.all_css('.text-review-ledger tbody tr')) == 15
            measurements = []
            for cell in cells:
                pair = driver.execute_script(CONTRAST, cell, None, 'color', False)
                measurements.append({'element': cell.tag_name, 'text': cell.text[:160], **pair})
            report['themes'][theme] = {'minimum_ratio': min(item['ratio'] for item in measurements), 'cells': measurements}
            driver.execute_script("arguments[0].scrollIntoView({block:'center',behavior:'instant'})", cells[0])
            driver.screenshot(f'text-ledger-{theme}.png')
        report['passed'] = all(theme['minimum_ratio'] >= report['minimum_text_ratio'] for theme in report['themes'].values())
        (output / 'text-ledger-contrast.json').write_text(json.dumps(report, indent=2) + '\n')
        return report
    finally:
        driver.execute_script("document.documentElement.dataset.accent=arguments[0]", original_accent)
        driver.execute_script("document.documentElement.dataset.theme=arguments[0];document.querySelectorAll('[data-theme-picker]').forEach(select=>select.value=arguments[0])", original_theme)
        driver.execute_cdp_cmd('Emulation.clearDeviceMetricsOverride', {})

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--ledger-contrast-only', action='store_true', help='Stop after measuring the populated synthetic text ledger in both themes.')
    args = arguments(parser=parser)
    with scratch() as root:
        downloads = downloads_in(root)
        app = synthetic_app(root / 'runtime', generator=SyntheticGenerator())
        with serve(app, args) as host, host.record({}) as outcome:
            driver = host.browser(downloads=downloads, timeout=30)
            wait = driver.wait
            driver.go('/')
            bench = app.state.workbench
            actor = 'development-taylor-morgan'
            matter, document, criterion = bicycle_review(bench)
            driver.go(f'/matters/{matter.slug}/full-review?criterion={criterion.criterion_id}')
            assert 'Check selected passages' in driver.page_source
            button = driver.css('button[value="full_text"]')
            driver.click(button)
            wait.until(lambda d: 'run=' in d.current_url)
            run = bench.workspace.review_runs(matter.matter_id, actor)[0]
            wait.until(lambda _: bench.workspace.review_run(matter.matter_id, actor, run.run_id).state == 'succeeded')
            driver.go(f'/matters/{matter.slug}/full-review?criterion={criterion.criterion_id}&run={run.run_id}&source={document.document_id}')
            assert 'Coverage gaps remain' in driver.by_id('review-coverage').text
            assert '1 unit with failed ranges' in driver.by_id('review-coverage').text
            for width in (1440, 390):
                driver.check_layout(width)
                assert driver.execute_script("return document.querySelector('#review-controls').getBoundingClientRect().top < document.querySelector('#decision-ledger').getBoundingClientRect().top")
                assert driver.execute_script("return document.querySelector('#review-coverage').getBoundingClientRect().top < document.querySelector('#decision-ledger').getBoundingClientRect().top")
                driver.execute_script("document.querySelector('#review-controls').scrollIntoView({block:'start',behavior:'instant'})")
                driver.screenshot(f'full-review-controls-{width}.png')
            driver.execute_cdp_cmd('Emulation.clearDeviceMetricsOverride', {})
            support = driver.css('#decision-inspector .decision-citations p')
            assert support.text == 'The amber bicycle arrived at noon.'
            retained = bench.workspace.review_decision(matter.matter_id, actor, run.run_id, document.document_id)
            assert 'excerpt' not in retained.citations[0]
            for width, label in ((1440, 'desktop'), (390, 'mobile')):
                driver.check_layout(width)
                driver.centered(support)
                driver.screenshot(f'full-text-inspector-{label}.png')
            driver.execute_cdp_cmd('Emulation.clearDeviceMetricsOverride', {})
            driver.go(f'/matters/{matter.slug}/full-review/{run.run_id}/text')
            assert '14</strong> units fully processed' in driver.page_source and '1</strong> unit with failed ranges' in driver.page_source
            assert 'The amber bicycle arrived at noon.' in driver.page_source
            collapse = driver.all_css('[data-assistant-collapse]')
            if collapse and collapse[0].is_displayed():
                collapse[0].click()
            ledger_contrast = measure_ledger_contrast(driver, args.output)
            assert ledger_contrast['passed'], {theme: result['minimum_ratio'] for theme, result in ledger_contrast['themes'].items()}
            if args.ledger_contrast_only:
                print(json.dumps({'passed': True, 'synthetic_only': True, 'checks': ['Populated full-text ledger text meets 4.5:1 in all six mode/accent combinations']}))
                return
            for width, label in ((1440, 'desktop'), (390, 'mobile')):
                driver.check_layout(width)
                wait.until(lambda d: d.execute_script('return document.documentElement.scrollWidth <= window.innerWidth'))
                driver.screenshot(f'full-text-{label}.png')
            driver.execute_cdp_cmd('Emulation.clearDeviceMetricsOverride', {})
            driver.click('a[href$="format=json"]')
            wait.until(lambda _: bool(list(downloads.glob('*.json'))))
            records = json.loads(next(downloads.glob('*.json')).read_text())['records']
            assert len([row for row in records if row['record_type'] == 'range']) == 15
            driver.go(f'/matters/{matter.slug}/full-review?criterion={criterion.criterion_id}&run={run.run_id}')
            copy_form = driver.css(f'form[action$="/{run.run_id}/report"]')
            details = copy_form.find_element(By.XPATH, 'ancestor::details')
            summary = details.find_element(By.TAG_NAME, 'summary')
            driver.click(summary)
            copy_form.find_element(By.CSS_SELECTOR, 'button[type="submit"]').click()
            wait.until(lambda d: '/reports?report=' in d.current_url)
            page = driver.css('.report-reading-page')
            assert 'not the complete range ledger' in page.text
            assert 'selected passages. This is not an all-page read' not in page.text
            source_link = driver.css('.report-reading-sources a')
            assert 'synthetic-ledger.txt' in source_link.text
            report_url = driver.current_url
            driver.click(source_link)
            evidence_passage(driver, 'The amber bicycle arrived at noon.')
            driver.css('[data-evidence-close]').click()
            assert driver.current_url == report_url and page.is_displayed()
            assert driver.switch_to.active_element == source_link
            for width, label in ((1440, 'desktop'), (390, 'mobile')):
                driver.check_layout(width)
                wait.until(lambda d: d.execute_script('return document.documentElement.scrollWidth <= window.innerWidth'))
                driver.execute_script('window.scrollTo(0,0)')
                driver.screenshot(f'full-text-report-{label}.png')
            driver.execute_cdp_cmd('Emulation.clearDeviceMetricsOverride', {})
            driver.click('a[href$="format=markdown"]')
            wait.until(lambda _: bool(list(downloads.glob('*.md'))))
            report_text = next(downloads.glob('*.md')).read_text()
            assert 'The amber bicycle arrived at noon.' in report_text and 'not the complete range ledger' in report_text
            bench.full_review.close()
            # Stop the worker so cancellation/resume state is deterministic.
            saved = bench.workspace.review_run(matter.matter_id, actor, run.run_id)
            queued = bench.workspace.queue_review_run(matter.matter_id, actor, saved.criterion_version_id, run_kind='full', review_mode='full_text')
            driver.go(f'/matters/{matter.slug}/full-review/{queued.run_id}/text')
            driver.click(f'form[action$="/{queued.run_id}/cancel"] button')
            wait.until(lambda _: bench.workspace.review_run(matter.matter_id, actor, queued.run_id).state == 'cancelled')
            driver.go(f'/matters/{matter.slug}/full-review/{queued.run_id}/text')
            resume = driver.css(f'form[action$="/{queued.run_id}/retry"] button')
            driver.centered(resume)
            driver.screenshot('full-review-resume.png')
            resume.click()
            wait.until(lambda _: bench.workspace.review_run(matter.matter_id, actor, queued.run_id).state == 'queued')
            receipt = {'provenance': 'synthetic', 'checks': ['launch and coverage precede decision lists at desktop and mobile widths', 'text ledger safe cancellation and resume preserve the same run', 'explicit full-text launch', 'populated text-ledger text meets 4.5:1 in all six mode/accent combinations', 'decision inspector shows exact support without persisting excerpts', 'late fifteenth-unit finding', 'separate failed-unit coverage', 'desktop and mobile without page overflow', 'complete JSON download', 'saved full-text run copied to readable Report', 'bounded full-text scope and source citation retained', 'Report desktop and mobile without overflow', 'Report Markdown download']}
            outcome.update(receipt, passed=True)
            print(json.dumps(outcome))

if __name__ == '__main__':
    main()
