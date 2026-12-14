#!/usr/bin/env python3
"""Synthetic shared source-validation conflicts, support, export and revocation in Chrome."""
from browser_navigation import evidence_passage
from urllib.parse import urlparse
from browser_acceptance.production import work_product
from browser_acceptance.conflicts import OWNER, SharedReview, run_review
from browser_acceptance.runtime import Browser
from tests.source_echo import ReviewEcho

def review(team: SharedReview, owner: Browser, reviewer: Browser, matter, support, checks):
    bench = team.app.state.workbench
    prefix, owner_id = f"/matters/{matter.slug}", team.principal(OWNER)
    document, = bench.source_store(matter).documents.values()
    member_id = team.enroll(reviewer, matter, owner_id)
    owner.go(prefix + '/full-review')
    owner.fill('.criterion-onboarding input[name=title]', 'Generated blue vehicle check')
    owner.fill('.criterion-onboarding textarea[name=instructions]', 'Include sources that describe the blue vehicle arriving at noon.')
    owner.submit_and_wait('.criterion-onboarding button[type=submit]')
    owner.submit_and_wait('.review-launcher button[value=sample]')
    run = owner.wait.until(lambda _: next((item for item in bench.workspace.review_runs(matter.matter_id, owner_id) if item.state in ('succeeded','failed')), None))
    assert run.state == 'succeeded'
    reviewer.go(prefix + '/full-review')
    assert 'Generated blue vehicle check' in reviewer.body() and 'Source check complete' in reviewer.body()
    reviewer.click('.decision-source')
    decision_path = urlparse(reviewer.current_url).path + '?' + urlparse(reviewer.current_url).query
    owner.go(decision_path)
    decision = bench.workspace.review_decision(matter.matter_id, owner_id, run.run_id, document.document_id)
    before_machine = (decision.machine_decision, decision.rationale, decision.citations, decision.source_version_id)
    checks.append('Normal browser criterion/sample run completed; another reviewer discovers the same saved run and source decision')
    form = '#decision-inspector form '
    owner.click(form + 'input[value=include]')
    owner.fill(form + 'textarea[name=note]', 'Owner saved review note')
    owner.submit_and_wait(form + 'button[type=submit]')
    reviewer.click(form + 'input[value=exclude]')
    reviewer.fill(form + 'textarea[name=note]', 'Member old-page review note')
    reviewer.submit_and_wait(form + 'button[type=submit]')
    current = bench.workspace.review_decision(matter.matter_id, owner_id, run.run_id, document.document_id)
    assert current.human_decision == 'include' and current.human_note == 'Owner saved review note'
    assert current.reviewed_by == owner_id and 'changed since the page was opened' in reviewer.body()
    assert 'Saved by Owner' in reviewer.body() and 'Owner saved review note' in reviewer.body()
    assert reviewer.css('textarea[name=note]').get_attribute('value') == 'Member old-page review note'
    assert reviewer.css('input[value=exclude]').is_selected()
    assert reviewer.css('.decision-citations a').get_attribute('href') == team.host.base + support
    reviewer.screenshot('decision-conflict-desktop.png')
    reviewer.set_window_size(390, 844)
    collapse = reviewer.css("[data-assistant-collapse]")
    if collapse.is_displayed():
        reviewer.click("[data-assistant-collapse]")
    assert not reviewer.by_id('matter-rail').is_displayed()
    assert reviewer.execute_script('return document.documentElement.scrollWidth <= innerWidth')
    reviewer.execute_script("arguments[0].scrollIntoView({block: 'start', behavior: 'instant'})", reviewer.by_id('unsaved-review-heading'))
    reviewer.screenshot('decision-conflict-mobile.png')
    checks.append('Stale validation preserves proposed choice and note beside current saved reviewer, decision and exact support on desktop/mobile')
    owner.fill(form + 'textarea[name=note]', 'Owner intervening review note')
    owner.submit_and_wait(form + 'button[type=submit]')
    reviewer.submit_and_wait('.review-decision-form button[type=submit]')
    assert 'Owner intervening review note' in reviewer.body() and 'changed since the page was opened' in reviewer.body()
    reviewer.click('.review-decision-form input[value=uncertain]')
    reviewer.fill('.review-decision-form textarea[name=note]', 'Combined reviewed team note for export')
    reviewer.submit_and_wait('.review-decision-form button[type=submit]')
    reviewer.set_window_size(1440, 1000)
    current = bench.workspace.review_decision(matter.matter_id, owner_id, run.run_id, document.document_id)
    assert current.human_decision == 'uncertain' and current.human_note == 'Combined reviewed team note for export'
    assert (current.machine_decision, current.rationale, current.citations, current.source_version_id) == before_machine
    assert current.reviewed_by == member_id
    owner.go(decision_path)
    assert 'Saved by Member' in owner.by_id('decision-inspector').text
    assert owner.css(form + 'textarea[name=note]').get_attribute('value') == current.human_note
    checks.append('Further intervening edit conflicts again; a deliberate mobile resolution saves with team attribution while machine result remains unchanged')
    # A fresh browser request after ordinary membership revocation must fail.
    reviewer.go(decision_path)
    bench.workspace.revoke_member(matter.matter_id, member_id, owner_id)
    reviewer.fill(form + 'textarea[name=note]', 'Revoked reviewer canary')
    reviewer.submit_and_wait(form + 'button[type=submit]')
    denied = reviewer.body()
    assert 'Combined reviewed team note for export' not in denied and 'Source decision' not in denied
    assert bench.workspace.review_decision(matter.matter_id, owner_id, run.run_id, document.document_id).human_note == current.human_note
    reviewer.go(prefix + '/full-review')
    assert 'Generated blue vehicle check' not in reviewer.body()
    checks.append('Revoked reviewer cannot save an already-open form or reopen shared run; saved machine and human records remain unchanged')
    owner.go(support)
    evidence_passage(owner, 'the blue vehicle arrived at noon')
    with work_product(owner, prefix, team.downloads) as archive:
        texts = [archive.read(name).decode('utf-8') for name in archive.namelist() if name.endswith(('.md', '.json'))]
        assert any('Combined reviewed team note for export' in text for text in texts)
        assert any('uncertain' in text for text in texts)
        assert any('the blue vehicle arrived at noon' in text for text in texts)
        assert not any(name.endswith('generated-source.txt') for name in archive.namelist())
    team.exit(owner, matter).complete()
    checks.append('Complete export preserves the current human review, unchanged machine result and exact source support; normal closure preserves external original')

if __name__ == "__main__":
    run_review(review, 'Generated shared decision review', "Synthetic review-decision-conflicts collection", generator=ReviewEcho())
