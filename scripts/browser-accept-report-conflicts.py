#!/usr/bin/env python3
"""Synthetic two-reviewer Report conflicts, source support, export, and close in Chrome."""
from browser_navigation import evidence_passage, wait_for_replacement
import json
from browser_acceptance.production import work_product
from browser_acceptance.conflicts import OWNER, SharedReview, run_review
from browser_acceptance.runtime import Browser, By, EC, Select, WebDriverWait

def enter_editor(driver: Browser):
    links = driver.all_css(".report-reading-page a[href*='edit=true']")
    if links:
        driver.submit_and_wait(links[0])

def go(driver: Browser, path):
    driver.go(path)
    enter_editor(driver)

def click(driver: Browser, selector):
    if selector != '[data-assistant-collapse]' and 'assistant-collapsed' not in driver.find_element(By.TAG_NAME, 'body').get_attribute('class').split():
        toggles = driver.all_css('[data-assistant-collapse]')
        if toggles and toggles[0].is_displayed():
            toggles[0].click()
    return driver.click(selector)

def submit(driver: Browser, selector):
    button = click(driver, selector)
    wait_for_replacement(driver, WebDriverWait(driver, 20), button)
    enter_editor(driver)

def review(team: SharedReview, owner: Browser, reviewer: Browser, matter, support, checks):
    bench = team.app.state.workbench
    prefix, owner_id = f"/matters/{matter.slug}", team.principal(OWNER)
    team.enroll(reviewer, matter, owner_id)
    note = bench.workspace.all_notebook_items(matter.matter_id, owner_id)[0]
    go(owner, prefix + '/reports')
    click(owner, '.report-create-card summary')
    owner.fill('.report-create-card input[name=title]', 'Generated shared Report')
    owner.fill('.report-create-card textarea[name=purpose]', 'Original purpose')
    submit(owner, '.report-create-card button[type=submit]')
    report = bench.workspace.reports(matter.matter_id, owner_id)[0]
    report_path = prefix + '/reports?report=' + report.report_id

    def open_both_editors():
        go(owner, report_path)
        go(reviewer, report_path)

    owner.css('.report-add-material details:nth-child(2)')
    click(owner, '.report-add-material details:nth-child(2) summary')
    submit(owner, f'form[action$="/from-notebook/{note.item_id}"] button')
    section = bench.workspace.report_sections(matter.matter_id, report.report_id)[0]
    edit = f'#{section.section_id} .report-section-content form:first-child '
    header = '.report-settings form:first-child '
    recovery = '.report-recovery-panel form '
    def add_section(driver, heading, text):
        if not driver.css('.report-add-material details:first-child').get_attribute('open'):
            click(driver, '.report-add-material details:first-child summary')
        driver.fill('.report-add-material details:first-child input[name=heading]', heading)
        driver.fill('.report-add-material details:first-child textarea[name=body]', text)
        submit(driver, '.report-add-material details:first-child button[type=submit]')
    add_section(owner, 'Generated second section', 'Original second section')
    second = bench.workspace.report_sections(matter.matter_id, report.report_id)[1]
    second_edit = f'#{second.section_id} .report-section-content form:first-child '
    go(reviewer, report_path)
    owner.fill(header + 'textarea[name=purpose]', 'Owner saved purpose')
    submit(owner, header + 'button[type=submit]')
    reviewer.fill(header + 'input[name=title]', 'Member proposed title')
    reviewer.fill(header + 'textarea[name=purpose]', 'Member unsaved purpose')
    Select(reviewer.css(header + 'select[name=status]')).select_by_value('final')
    submit(reviewer, header + 'button[type=submit]')
    assert 'changed since the page was opened' in reviewer.body() and 'Owner saved purpose' in reviewer.body()
    assert reviewer.css(recovery + 'textarea[name=purpose]').get_attribute('value') == 'Member unsaved purpose'
    assert Select(reviewer.css(recovery + 'select[name=status]')).first_selected_option.get_attribute('value') == 'final'
    # Resolve metadata deliberately as Draft before testing Final below.
    Select(reviewer.css(recovery + 'select[name=status]')).select_by_value('draft')
    reviewer.fill(recovery + 'textarea[name=purpose]', 'Reviewed combined purpose')
    submit(reviewer, recovery + 'button[type=submit]')
    checks.append('Two reviewers discover the same Report; stale title, purpose and status survive comparison and resolution')

    open_both_editors()
    owner.fill(edit + 'textarea[name=body]', 'Owner saved section')
    submit(owner, edit + 'button[type=submit]')
    reviewer.fill(edit + 'input[name=heading]', 'Member proposed heading')
    reviewer.fill(edit + 'textarea[name=body]', 'Member unsaved section')
    submit(reviewer, edit + 'button[type=submit]')
    assert 'Owner saved section' in reviewer.body()
    assert reviewer.css(recovery + 'textarea[name=body]').get_attribute('value') == 'Member unsaved section'
    assert reviewer.css('.report-citations a').get_attribute('href') == team.host.base + support
    reviewer.screenshot('report-conflict-desktop.png')
    reviewer.set_window_size(390, 844)
    assert not reviewer.by_id('matter-rail').is_displayed()
    assert reviewer.execute_script('return document.documentElement.scrollWidth <= innerWidth')
    reviewer.execute_script("arguments[0].scrollIntoView({block: 'start', behavior: 'instant'})", reviewer.by_id('unsaved-report-heading'))
    reviewer.screenshot('report-conflict-mobile.png')
    owner.fill(edit + 'textarea[name=body]', 'Owner intervening section')
    submit(owner, edit + 'button[type=submit]')
    submit(reviewer, recovery + 'button[type=submit]')
    assert 'Owner intervening section' in reviewer.body()
    reviewer.fill(recovery + 'textarea[name=body]', 'Combined reviewed Report section for export.')
    submit(reviewer, recovery + 'button[type=submit]')
    reviewer.set_window_size(1440, 1000)
    go(reviewer, support)
    evidence_passage(reviewer, 'the blue vehicle arrived at noon')
    checks.append('Section conflict preserves heading, body and exact support; another intervening edit conflicts again and mobile resolution saves')

    open_both_editors()
    owner.fill(edit + 'input[name=heading]', 'Reviewed source section')
    submit(owner, edit + 'button[type=submit]')
    reviewer.fill(second_edit + 'textarea[name=body]', 'Member independently reviewed second section')
    submit(reviewer, second_edit + 'button[type=submit]')
    assert reviewer.css(second_edit + 'textarea[name=body]').get_attribute('value') == 'Member independently reviewed second section'
    add_section(owner, 'Owner independent addition', 'Owner appended text')
    add_section(reviewer, 'Member independent addition', 'Member appended text')
    assert len(bench.workspace.report_sections(matter.matter_id, report.report_id)) == 4
    checks.append('Independent section edits and additions from older pages both succeed without losing teammate work')

    open_both_editors()
    owner.fill(second_edit + 'textarea[name=body]', 'Later section requiring review before Final')
    submit(owner, second_edit + 'button[type=submit]')
    Select(reviewer.css(header + 'select[name=status]')).select_by_value('final')
    submit(reviewer, header + 'button[type=submit]')
    assert 'changed since the page was opened' in reviewer.body()
    assert bench.workspace.report(matter.matter_id, report.report_id).status == 'draft'
    go(reviewer, report_path)
    assert reviewer.css(second_edit + 'textarea[name=body]').get_attribute('value') == 'Later section requiring review before Final'
    Select(reviewer.css(header + 'select[name=status]')).select_by_value('final')
    submit(reviewer, header + 'button[type=submit]')
    owner.fill(edit + 'textarea[name=body]', 'Older Draft form text')
    submit(owner, edit + 'button[type=submit]')
    assert 'changed since the page was opened' in owner.body() and 'currently Final' in owner.body()
    assert owner.css(recovery + 'textarea[name=body]').get_attribute('value') == 'Older Draft form text'
    go(owner, report_path)
    owner.fill(second_edit + 'textarea[name=body]', 'Deliberate edit of current Final')
    submit(owner, second_edit + 'button[type=submit]')
    assert bench.workspace.report(matter.matter_id, report.report_id).status == 'final'
    checks.append('Final refuses unseen edits; old Draft actions preserve text after Final and current Final remains deliberately editable')

    open_both_editors()
    submit(owner, f'#{second.section_id} .report-section-order form:first-of-type button')
    submit(reviewer, f'#{second.section_id} .report-section-order form:first-of-type button')
    assert 'changed since the page was opened' in reviewer.body()
    go(reviewer, report_path)
    owner.fill(edit + 'input[name=heading]', 'Reviewed source section for export')
    submit(owner, edit + 'button[type=submit]')
    def delete(driver, selector):
        button = click(driver, selector)
        WebDriverWait(driver, 10).until(EC.alert_is_present()).accept()
        wait_for_replacement(driver, WebDriverWait(driver, 20), button)
    delete(reviewer, f'#{section.section_id} .danger-link')
    assert 'changed since the page was opened' in reviewer.body()
    go(reviewer, report_path)
    owner.fill(second_edit + 'input[name=heading]', 'Current Final second section')
    submit(owner, second_edit + 'button[type=submit]')
    delete(reviewer, '.report-settings .danger-link')
    assert 'changed since the page was opened' in reviewer.body()
    assert len(bench.workspace.report_sections(matter.matter_id, report.report_id)) == 4
    checks.append('Stale movement, section removal and whole-Report deletion require review and retain newer work')

    open_both_editors()
    removable = bench.workspace.report_sections(matter.matter_id, report.report_id)[-1]
    removable_edit = f'#{removable.section_id} .report-section-content form:first-child '
    reviewer.fill(removable_edit + 'textarea[name=body]', 'Unsaved text after section deletion')
    delete(owner, f'#{removable.section_id} .danger-link')
    submit(reviewer, removable_edit + 'button[type=submit]')
    assert 'was deleted' in reviewer.body()
    assert reviewer.css(recovery + 'textarea[name=body]').get_attribute('value') == 'Unsaved text after section deletion'
    assert not reviewer.all_css(recovery + 'button[type=submit]')
    checks.append('Deleted-section recovery retains the unsaved text without recreating the section')

    with work_product(owner, prefix, team.downloads) as archive:
        texts = [archive.read(name).decode('utf-8') for name in archive.namelist() if name.endswith(('.md', '.json'))]
        assert any('Combined reviewed Report section for export.' in text for text in texts)
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['report_count'] == 1
        entry = manifest['reports'][0]
        assert entry['status'] == 'final' and entry['section_count'] == 3
        assert entry['markdown'] in archive.namelist() and entry['docx'] in archive.namelist()
        assert any('the blue vehicle arrived at noon' in text for text in texts)
        assert not any(name.endswith('generated-source.txt') for name in archive.namelist())
    team.exit(owner, matter).complete()
    checks.append('Export contains the reviewed Final Report in both formats and exact source support; normal closure preserves external original')

if __name__ == "__main__":
    run_review(review, 'Generated shared Report review', "Synthetic report-conflicts collection")
