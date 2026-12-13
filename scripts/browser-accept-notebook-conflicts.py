#!/usr/bin/env python3
"""Synthetic two-reviewer note conflicts, source support, export, and close in Chrome."""
from browser_navigation import evidence_passage, wait_for_replacement
from browser_acceptance.production import work_product
from browser_acceptance.conflicts import OWNER, SharedReview, run_review
from browser_acceptance.runtime import Browser, EC, Select, WebDriverWait

def review(team: SharedReview, owner: Browser, reviewer: Browser, matter, support, checks):
    bench = team.app.state.workbench
    prefix, owner_id = f"/matters/{matter.slug}", team.principal(OWNER)
    team.enroll(reviewer, matter, owner_id)
    note = bench.workspace.all_notebook_items(matter.matter_id, owner_id)[0]
    note_path = prefix + f'/notebook?edit={note.item_id}'
    editor = '.notebook-edit-panel '
    owner.go(note_path)
    reviewer.go(note_path)
    owner.fill(editor + 'input[name=title]', 'Owner saved title')
    owner.fill(editor + 'textarea[name=body]', 'Owner saved details.')
    owner.submit_and_wait(editor + 'button[type=submit]')
    reviewer.fill(editor + 'input[name=title]', 'Member proposed title')
    reviewer.fill(editor + 'textarea[name=body]', 'Member unsaved details.')
    reviewer.fill(editor + 'input[name=date_label]', 'Date remains uncertain')
    Select(reviewer.css(editor + 'select[name=item_type]')).select_by_value('event')
    Select(reviewer.css(editor + 'select[name=status]')).select_by_value('disputed')
    reviewer.click(editor + 'input[name=pinned]')
    reviewer.submit_and_wait(editor + 'button[type=submit]')
    assert 'changed since the page was opened' in reviewer.body()
    assert 'Owner saved details.' in reviewer.body()
    assert reviewer.css('textarea[name=body]').get_attribute('value') == 'Member unsaved details.'
    assert reviewer.css('input[name=date_label]').get_attribute('value') == 'Date remains uncertain'
    assert reviewer.css('input[name=pinned]').is_selected()
    assert Select(reviewer.css('select[name=item_type]')).first_selected_option.get_attribute('value') == 'event'
    reviewer.screenshot('note-conflict-desktop.png')
    reviewer.set_window_size(390, 844)
    assert not reviewer.by_id('matter-rail').is_displayed()
    assert reviewer.execute_script('return document.documentElement.scrollWidth <= innerWidth')
    reviewer.execute_script("arguments[0].scrollIntoView({block: 'start', behavior: 'instant'})", reviewer.by_id('unsaved-note-heading'))
    reviewer.screenshot('note-conflict-mobile.png')
    checks.append('Two team members see shared notes; stale edits retain all proposed fields with the saved version')

    owner.go(note_path)
    owner.fill(editor + 'textarea[name=body]', 'Owner follow-up details.')
    owner.submit_and_wait(editor + 'button[type=submit]')
    reviewer.submit_and_wait('.notebook-item-form button[type=submit]')
    assert 'Owner follow-up details.' in reviewer.body() and 'changed since the page was opened' in reviewer.body()
    reviewer.fill('textarea[name=body]', 'Combined reviewed note: owner follow-up and member details.')
    Select(reviewer.css('select[name=status]')).select_by_value('needs_review')
    reviewer.submit_and_wait('.notebook-item-form button[type=submit]')
    reviewer.set_window_size(1440, 1000)
    owner.go(prefix + '/notebook')
    assert 'Combined reviewed note' in owner.body()
    assert 'Updated by Member' in owner.body()
    reviewer.go(support)
    evidence_passage(reviewer, 'the blue vehicle arrived at noon')
    checks.append('A second intervening edit conflicts again; reviewed combined edit saves with attribution and original source support')

    owner.go(prefix + '/notebook')
    reviewer.go(note_path)
    reviewer.fill(editor + 'textarea[name=body]', 'Combined reviewed note with a later addition.')
    reviewer.submit_and_wait(editor + 'button[type=submit]')
    owner.submit_and_wait(f'#{note.item_id} .confirm-action')
    assert 'changed since the page was opened' in owner.body()
    current = bench.workspace.notebook_item(matter.matter_id, owner_id, note.item_id)
    assert current.body == 'Combined reviewed note with a later addition.' and current.status == 'needs_review'
    owner.go(prefix + '/notebook')
    owner.submit_and_wait(f'#{note.item_id} .confirm-action')
    reviewed = bench.workspace.notebook_item(matter.matter_id, owner_id, note.item_id)
    assert reviewed.body == current.body and reviewed.status == 'confirmed'
    checks.append('Stale Confirm refuses unseen changed text; refreshed confirmation changes status without rewriting the note')

    reviewer.go(prefix + '/notebook')
    owner.go(note_path)
    owner.fill(editor + 'textarea[name=body]', 'Combined reviewed note for export.')
    owner.submit_and_wait(editor + 'button[type=submit]')
    def delete(driver, identifier):
        button = driver.click(f'#{identifier} .danger-link')
        WebDriverWait(driver, 10).until(EC.alert_is_present()).accept()
        wait_for_replacement(driver, WebDriverWait(driver, 20), button)
    delete(reviewer, note.item_id)
    assert 'changed since the page was opened' in reviewer.body()
    assert bench.workspace.notebook_item(matter.matter_id, owner_id, note.item_id).body == 'Combined reviewed note for export.'
    checks.append('Stale Delete keeps newer teammate work and requires review of the current note')

    owner.go(prefix + '/notebook')
    owner.fill('.notebook-tools input[name=title]', 'Generated removable note')
    owner.fill('.notebook-tools textarea[name=body]', 'Temporary synthetic note.')
    owner.submit_and_wait('.notebook-tools .notebook-item-form button[type=submit]')
    removable = next(item for item in bench.workspace.all_notebook_items(matter.matter_id, owner_id) if item.title == 'Generated removable note')
    reviewer.go(prefix + f'/notebook?edit={removable.item_id}')
    reviewer.fill(editor + 'textarea[name=body]', 'Unsaved text retained after teammate deletion.')
    delete(owner, removable.item_id)
    reviewer.submit_and_wait(editor + 'button[type=submit]')
    assert 'was deleted' in reviewer.body()
    assert reviewer.css('textarea[name=body]').get_attribute('value') == 'Unsaved text retained after teammate deletion.'
    assert not reviewer.all_css('.notebook-item-form button[type=submit]')
    assert len(bench.workspace.all_notebook_items(matter.matter_id, owner_id)) == 1
    checks.append('Deleted-note recovery retains unsaved text without recreating the note or source links')

    with work_product(owner, prefix, team.downloads) as archive:
        texts = [archive.read(name).decode('utf-8') for name in archive.namelist() if name.endswith(('.md', '.json'))]
        assert any('Combined reviewed note for export.' in text for text in texts)
        assert any('the blue vehicle arrived at noon' in text for text in texts)
        assert not any(name.endswith('generated-source.txt') for name in archive.namelist())
    team.exit(owner, matter).complete()
    checks.append('Export contains the reviewed note and exact source support; normal closure preserves external original')

if __name__ == "__main__":
    run_review(review, 'Generated shared note review', "Synthetic notebook-conflicts collection")
