#!/usr/bin/env python3
"""Synthetic optional orientation: native keyboard edits, conflict and reload."""
from browser_acceptance.runtime import ACTOR, ActionChains, Keys, arguments, scratch, serve, synthetic_app
from browser_navigation import refresh_page, wait_for_replacement
import json
from selenium.common.exceptions import StaleElementReferenceException

def main():
    args = arguments()
    report = dict(synthetic_only=True, passed=False, checks=[])
    with scratch() as temporary:
        runtime = temporary / 'runtime'
        app = synthetic_app(runtime, isolated=True)
        bench = app.state.workbench
        matter = bench.create_matter('Synthetic matter orientation', '', ACTOR)
        with serve(app, args, shutdown_timeout=20) as host, host.record(report):
            driver = host.browser(size='1440,1100', timeout=30, ignored=(StaleElementReferenceException,))
            wait = driver.wait
            home = f'/matters/{matter.slug}/home'
            find, focus = driver.css, driver.keyboard_to
            def open_editor():
                focus(find('#matter-purpose summary')).send_keys(Keys.ENTER)
                wait.until(lambda _: find('#matter-objective').is_displayed())
            def submit():
                button = focus(find('.matter-purpose-form button'))
                button.send_keys(Keys.ENTER)
                wait_for_replacement(driver, wait, button)
                wait.until(lambda _: '/home' in driver.current_url and not find('#matter-objective').is_displayed())
            driver.go(home)
            assert 'Add an objective.' in find('#matter-purpose').text
            driver.screenshot('purpose-empty-1440.png')
            print('Empty Home rendered', flush=True)
            report['checks'].append('Old/empty matter invites optional objective and background')
            open_editor()
            focus(find('#matter-objective')).send_keys('Understand the synthetic arrival timeline.')
            ActionChains(driver).send_keys(Keys.TAB).perform()
            assert driver.switch_to.active_element == find('#matter-background')
            find('#matter-background').send_keys('Synthetic reviewer background.\nKeep the competing accounts visible.')
            submit()
            assert bench.workspace.matter_purpose(matter.matter_id, ACTOR)['revision'] == 1
            report['checks'].append('Native keyboard edits both optional fields and saves one revision')
            refresh_page(driver, wait)
            assert 'Understand the synthetic arrival timeline.' in find('#matter-purpose').text
            for width in (1440, 390, 320):
                driver.viewport(width, 1100)
                assert driver.execute_script('return innerWidth') == width
                open_editor()
                focus(find('#matter-objective'))
                assert driver.execute_script('return document.documentElement.scrollWidth <= innerWidth')
                driver.screenshot(f'purpose-edit-{width}.png')
                driver.go(home)
            report['checks'].append('Saved values survive reload; desktop and 390/320 pixel editors have no overflow')
            open_editor()
            driver.fill('#matter-objective', 'Unsaved synthetic draft')
            bench.workspace.update_matter_purpose(matter.matter_id, ACTOR, expected_revision=1,
                objective='Synthetic competing tab edit', background='', request_id='synthetic-browser-concurrent')
            button = focus(find('.matter-purpose-form button'))
            button.send_keys(Keys.ENTER)
            wait_for_replacement(driver, wait, button)
            wait.until(lambda _: 'Review your unsaved draft' in find('main').text)
            assert find('#matter-objective').get_attribute('value') == 'Unsaved synthetic draft'
            assert 'Synthetic competing tab edit' in find('main').text
            driver.screenshot('purpose-conflict-320.png')
            report['checks'].append('Stale save shows current values and retains unsaved draft without overwrite')
            driver.go(home)
            open_editor()
            find('#matter-objective').clear()
            find('#matter-background').clear()
            submit()
            saved = bench.workspace.matter_purpose(matter.matter_id, ACTOR)
            assert saved['objective'] == saved['background'] == '' and saved['revision'] == 3
            report['checks'].append('Reviewer clears both fields through the panel')
            assert not bench.workspace.answer_jobs(matter.matter_id, ACTOR)
            assert not bench.workspace.research_jobs(matter.matter_id, ACTOR)
            report['checks'].append('Orientation edits create no answer or research jobs')
            report['passed'] = True
    print(json.dumps(report))

if __name__ == '__main__':
    main()
