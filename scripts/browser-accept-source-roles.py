#!/usr/bin/env python3
"""Synthetic C2 reader navigation, keyboard editing and conflict recovery."""
from browser_acceptance.runtime import ACTOR, Keys, arguments, record_into, scratch, serve, synthetic_app, enter_action as activate_role_action
from browser_navigation import navigate_to, refresh_page
import io
import json
from case_intelligence.source_roles import SourceRoleService

def main():
    args = arguments()
    report = dict(synthetic_only=True, passed=False, checks=[])
    with scratch() as temporary:
        app = synthetic_app(temporary / 'runtime', isolated=True)
        bench = app.state.workbench
        matter = bench.create_matter('Synthetic charging paper roles', '', ACTOR)
        store = bench.source_store(matter)
        document, _ = store.store_stream('synthetic-charge.txt', 'text/plain', io.BytesIO(b'Synthetic charging paper: copper arrived at noon.'))
        bench._ensure_source_organizations(matter, store)
        bench.index_document(matter, document.document_id)
        token = store.action_token(document)
        service = SourceRoleService(bench.workspace)
        with serve(app, args, shutdown_timeout=20) as host, host.record(report):
            base = host.base
            driver = host.browser(size='1440,1100', timeout=30)
            wait = driver.wait
            reader = base + f'/matters/{matter.slug}/sources/{token}'
            find, focus = driver.css, driver.keyboard_to
            def submit():
                activate_role_action(driver, wait, focus(find('#source-role-form button')))
            def save(value):
                choice = focus(find('#source-role'))
                choice.send_keys(value[0])
                assert choice.get_attribute('value') == value
                submit()
                wait.until(lambda _: driver.current_url == reader)
                assert service.read(matter.matter_id, ACTOR, token)['source_role'] == value
            check = record_into(report["checks"])
            navigate_to(driver, reader, diagnostics=args.output)
            focus(find('.review-source-details summary')).send_keys(Keys.ENTER)
            assert 'Role: Unclassified' in find('[data-source-role]').text
            activate_role_action(driver, wait, focus(find('[data-source-role] a')))
            wait.until(lambda _: driver.current_url.split('?')[0].endswith('/role'))
            save('background')
            check('Native keyboard reaches editor from source details and marks background')
            refresh_page(driver, wait)
            navigate_to(driver, reader + '/role', diagnostics=args.output)
            assert find('#source-role').get_attribute('value') == 'background'
            check('Designation survives reader navigation and reload')
            for width in (1440, 390, 320):
                driver.viewport(width, 1100)
                assert driver.execute_script('return innerWidth') == width
                assert driver.execute_script('return document.documentElement.scrollWidth <= innerWidth')
                driver.screenshot(f'source-role-{width}.png')
            check('Desktop and exact 390/320 pixel editors have no horizontal overflow')
            service.update(matter.matter_id, ACTOR, token, expected_revision=1, source_role='unclassified', request_id='synthetic-browser-competing-edit')
            submit()
            wait.until(lambda _: 'source role changed' in find('main').text)
            assert 'Current role: Unclassified' in find('#saved-source-role').text
            assert find('#source-role').get_attribute('value') == 'background'
            assert service.read(matter.matter_id, ACTOR, token)['source_role'] == 'unclassified'
            driver.screenshot('source-role-conflict-320.png')
            check('Stale save retains the proposed choice and shows the competing saved role')
            submit()
            wait.until(lambda _: driver.current_url == reader)
            navigate_to(driver, reader + '/role', diagnostics=args.output)
            save('unclassified')
            check('Reviewer deliberately reconciles the conflict and clears the role')
            assert not bench.workspace.answer_jobs(matter.matter_id, ACTOR)
            assert not bench.workspace.research_jobs(matter.matter_id, ACTOR)
            check('Role changes create no answer or research jobs')
            report['passed'] = True
    print(json.dumps(report))

if __name__ == '__main__':
    main()
