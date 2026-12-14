#!/usr/bin/env python3
"""Walk all automatic report types using synthetic saved work in real Chrome."""
from browser_acceptance.runtime import By, EC, arguments, downloads_in, scratch, serve, synthetic_app
import json
from tests.test_report_compilation import SourceEchoClient
from tests.test_report_review_basis import ACTOR, saved_research

def main():
    args = arguments()
    with scratch() as root:
        downloads = downloads_in(root)
        app = synthetic_app(root / 'runtime', generator=SourceEchoClient())
        with serve(app, args) as host:
            with host.record({}, log=True, location=True, tail=3500) as outcome:
                driver = host.browser(downloads=downloads, timeout=25)
                wait = driver.wait
                driver.go('/')
                bench = app.state.workbench; bench.research.close()
                matter = bench.workspace.create_matter('The bicycle delivery', 'Synthetic report acceptance', ACTOR)
                research, document = saved_research(bench, matter)
                bench.workspace.create_notebook_item(matter.matter_id, ACTOR, item_type='event', status='disputed',
                    title='Arrival needs confirmation', body='The arrival time needs comparison with the missing gate log.')
                click, screenshot = driver.click, driver.capture_layout
                for kind in ('timeline', 'entities', 'topic'):
                    driver.go(f'/matters/{matter.slug}/reports/new')
                    driver.clickable(f'input[name="kind"][value="{kind}"]').click()
                    if kind == 'topic':
                        driver.css('textarea[name="topic"]').send_keys('The bicycle arrival')
                    if kind == 'timeline':
                        screenshot('report-composer-desktop', 1440)
                        screenshot('report-composer-mobile', 390)
                    click(driver.css('.report-compose-submit button'))
                    wait.until(lambda d: '/reports?report=' in d.current_url)
                    driver.visible('.report-reading-page')
                    assert driver.all_css('.report-reading-sources a')
                    assert not driver.all_css('.report-section-card textarea[name="body"]')
                    screenshot('compiled-' + kind + '-desktop', 1440)
                    screenshot('compiled-' + kind + '-mobile', 390)
                click(driver.find_element(By.LINK_TEXT, 'Edit this draft'))
                body = driver.visible('.report-section-card textarea[name="body"]')
                marker = 'Reviewer will request the missing gate log.'
                body.send_keys('\n' + marker)
                form = body.find_element(By.XPATH, 'ancestor::form')
                click(form.find_element(By.CSS_SELECTOR, 'button[type="submit"]'))
                driver.visible('.report-reading-page')
                assert marker in driver.css('.report-reading-page').text
                click(driver.css('a[href$="format=markdown"]'))
                wait.until(lambda _: bool(list(downloads.glob('*.md'))))
                assert marker in next(downloads.glob('*.md')).read_text()
                click(driver.css('a[href$="format=docx"]'))
                wait.until(lambda _: bool(list(downloads.glob('*.docx'))))
                # Deleted results stay reachable through the Reports list and can be
                # explicitly recompiled without restoring the deleted document.
                current_report = bench.workspace.reports(matter.matter_id, ACTOR)[0]
                completed = next(job for job in bench.report_compilation.jobs.list(matter.matter_id, ACTOR)
                                 if job.report_id == current_report.report_id)
                bench.workspace.delete_report(matter.matter_id, current_report.report_id, ACTOR,
                                              expected_updated_at=current_report.updated_at)
                driver.go(f'/matters/{matter.slug}/reports')
                recovery = driver.clickable(f'.report-job-list a[href$="job={completed.job_id}"]')
                assert 'This draft was deleted' in recovery.text
                click(recovery)
                click(driver.clickable('form[action$="/retry"] button'))
                wait.until(lambda d: '/reports?report=' in d.current_url)
                assert current_report.report_id not in driver.current_url
                # Hold the worker stopped so the queued cancellation state is
                # deterministic; this uses only this script's synthetic runtime.
                bench.report_compilation.coordinator.close()
                driver.go(f'/matters/{matter.slug}/reports/new')
                click(driver.clickable('.report-compose-submit button'))
                click(driver.clickable('form[action$="/cancel"] button'))
                wait.until(EC.text_to_be_present_in_element((By.TAG_NAME, 'body'), 'Compilation cancelled.'))
                assert 'Cancelling compilation.' not in driver.body()
                screenshot('report-cancelled-mobile', 390)
                receipt = {'provenance': 'synthetic source-echo model; workflow validation, not model quality evaluation', 'checks': [
                    'all three report types compile from saved work', 'durable background completion opens readable document',
                    'source links retained', 'human edit saved', 'deleted draft discoverable and explicitly retried', 'queued cancellation reports terminal state', 'Word and Markdown downloads', 'desktop and 390px mobile without horizontal overflow']}
                outcome.update(receipt, passed=True)
                print(json.dumps(outcome))

if __name__ == '__main__': main()
