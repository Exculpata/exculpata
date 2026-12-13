#!/usr/bin/env python3
"""Synthetic two-session rename, source support, export, and close in Chrome."""
from browser_navigation import evidence_passage
from browser_acceptance.production import work_product
from browser_acceptance.conflicts import MEMBER, OWNER, ORIGINAL, SharedReview, run_review
from browser_acceptance.runtime import Browser, By

def review(team: SharedReview, owner: Browser, admin: Browser, matter, support, checks):
    bench = team.app.state.workbench
    prefix, owner_id = f"/matters/{matter.slug}", team.principal(OWNER)
    owner.go(prefix + '/settings')
    admin.go(prefix + '/settings')
    owner.fill('#matter-name', 'Owner revised name')
    owner.submit_and_wait('#rename-matter-form button')
    assert 'Matter renamed.' in owner.body()
    admin.fill('#matter-name', 'Administrator revised name')
    admin.submit_and_wait('#rename-matter-form button')
    assert 'changed while you were editing' in admin.body()
    assert admin.by_id('matter-name').get_attribute('value') == 'Administrator revised name'
    assert admin.find_element(By.TAG_NAME, 'h1').text == 'Owner revised name'
    admin.screenshot('conflict-desktop.png')
    admin.submit_and_wait('#rename-matter-form button')
    assert 'Matter renamed.' in admin.body()
    checks.append('Separate owner/admin sessions preserve stale proposed name and explicitly resubmit')
    owner.go(prefix + '/home')
    assert 'Administrator revised name' in owner.body()
    owner.go(support)
    evidence_passage(owner, 'the blue vehicle arrived at noon')
    owner.go(prefix + '/notebook')
    assert 'the blue vehicle arrived at noon' in owner.body()
    assert bench.matter(matter.slug, owner_id).matter_id == matter.matter_id
    assert team.original.read_bytes() == ORIGINAL
    checks.append('Team refresh, saved note, unchanged source token/version and external original')

    member = team.browser(MEMBER)
    team.enroll(member, matter, owner_id)
    member.go(prefix + '/settings')
    assert not member.find_elements(By.ID, 'rename-matter-form')
    assert 'Administrator revised name' in member.body()
    owner.set_window_size(390, 844)
    owner.go(prefix + '/settings')
    assert owner.execute_script('return document.documentElement.scrollWidth <= innerWidth')
    assert owner.by_id('matter-name').is_displayed()
    owner.screenshot('settings-mobile.png')
    checks.append('Ordinary member reads updated name; owner form fits mobile viewport')

    owner.set_window_size(1440, 1000)
    with work_product(owner, prefix, team.downloads) as archive:
        texts = [archive.read(name).decode('utf-8') for name in archive.namelist() if name.endswith(('.md', '.json'))]
        assert any('Administrator revised name' in text for text in texts)
        assert any('the blue vehicle arrived at noon' in text for text in texts)
        assert not any(name.endswith('generated-source.txt') for name in archive.namelist())
    exit_flow = team.exit(owner, matter)
    exit_flow.prepare()
    exit_flow.confirm_name('Generated original')
    assert 'exactly as shown' in owner.body()
    assert bench.workspace.matter_lifecycle(matter.matter_id).state == 'closing'
    exit_flow.fresh_confirmation()
    exit_flow.confirm_name('Administrator revised name')
    owner.wait.until(lambda _: bench.workspace.matter_lifecycle(matter.matter_id).state == 'deleted')
    checks.append('Downloaded renamed bundle with citations, old-name closure rejection, current-name deletion')

if __name__ == "__main__":
    run_review(review, 'Generated original', "Synthetic matter-rename collection", administrator=True)
