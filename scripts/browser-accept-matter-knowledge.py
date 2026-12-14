#!/usr/bin/env python3
"""Exercise Case notes continuity in a reopened, synthetic, generation-off app."""
from browser_acceptance.runtime import ActionChains, By, Keys, Select, arguments, inspect_saved, scratch
from case_intelligence.legacy_names import CURRENT_STEM
from browser_navigation import refresh_page
import argparse
from functools import partial
import os
from urllib.parse import parse_qs, urlparse
from browser_acceptance.frontend import committed_frontend
from tests.assertion_scenarios import SOURCES, TITLE, app_at, seed
from browser_acceptance.inspection import click_navigation

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-js', help='Serve an earlier committed frontend only in this synthetic app.')
    parser.add_argument('--briefing', action='store_true', help='Enable the optional Home briefing in this synthetic app.')
    args = arguments(parser=parser)
    if args.briefing:
        os.environ['CASE_INTELLIGENCE_BRIEFING'] = '1'
    with scratch() as temporary:
        runtime = temporary / 'runtime'
        context, app = seed(runtime), committed_frontend(app_at(runtime), args.baseline_js)
        def journey(driver, record):
            base, path = driver.base, f'/matters/{context["slug"]}/notebook'
            wait, body = driver.wait, driver.body
            def open_support():
                for details in driver.all_css('.knowledge-support'):
                    if not details.get_attribute('open'):
                        details.find_element(By.TAG_NAME, 'summary').send_keys(Keys.ENTER)
            click = partial(click_navigation, driver, wait)
            def inspect_source(link):
                driver.click(link)
                return driver.visible('[data-support-pane], #support-pane')
            # Hold actual readiness fetch responses before rendering. Native Tab
            # establishes focus; no stale-element exceptions or JS clicks are
            # swallowed when a polling render removes the focused action.
            harness = driver.execute_cdp_cmd('Page.addScriptToEvaluateOnNewDocument', {'source': rf"""
                (() => {{
                    const originalFetch = window.fetch;
                    const fixture = window.__readinessFocusFixture = {{pending:null, rendered:0}};
                    window.addEventListener('{CURRENT_STEM}:readiness', () => fixture.rendered++);
                    window.fetch = async (...args) => {{
                        const response = await originalFetch(...args);
                        if (!new URL(typeof args[0] === 'string' ? args[0] : args[0].url,
                            location.href).pathname.endsWith('/processing-status')) return response;
                        const payload = await response.clone().json();
                        return new Promise(resolve => {{
                            fixture.pending = overrides => {{
                                fixture.pending = null;
                                resolve(new Response(JSON.stringify({{...payload,...overrides,poll_after_ms:50}}),
                                    {{status:response.status,headers:{{'Content-Type':'application/json'}}}}));
                            }};
                        }});
                    }};
                }})();
            """})['identifier']
            driver.go(path)
            driver.present('main')
            assert bool(driver.all_css('script[src*="/briefing.js"]')) == args.briefing
            wait.until(lambda current: current.execute_script('return !!window.__readinessFocusFixture.pending'))
            actions = '.matter-readiness-actions'
            def primary():
                return driver.css(actions + ' > :first-child')
            keyboard_focus = partial(driver.keyboard_to, limit=240)
            def release_readiness(overrides):
                wait.until(lambda current: current.execute_script('return !!window.__readinessFocusFixture.pending'))
                count = driver.execute_script('return window.__readinessFocusFixture.rendered')
                driver.execute_script('window.__readinessFocusFixture.pending(arguments[0])', overrides)
                wait.until(lambda current: current.execute_script('return window.__readinessFocusFixture.rendered') > count)
            details = driver.css('[data-matter-readiness]')
            badge = details.find_element(By.TAG_NAME, 'summary')
            keyboard_focus(badge)
            badge.send_keys(Keys.ENTER)
            wait.until(lambda _: details.get_attribute('open'))
            original = primary()
            assert original.tag_name == 'a'
            keyboard_focus(original)
            release_readiness({})
            assert primary() == original, 'Unchanged readiness action must keep its DOM identity'
            assert driver.switch_to.active_element == original, 'Readiness poll must retain keyboard focus'
            record('Unchanged real readiness poll preserves the keyboard-focused action node and focus')

            changed_url = path + '?readiness_fixture=changed'
            release_readiness(dict(action_url=changed_url, action_label='Review synthetic source status', state='attention'))
            assert primary() == original and driver.switch_to.active_element == original
            assert original.text == 'Review synthetic source status'
            assert original.get_attribute('href') == base + changed_url
            release_readiness(dict(action_url=None, state='preparing'))
            assert primary() == original and driver.switch_to.active_element == original
            assert original.text == 'Open Source Library'
            record('The link retains keyboard focus as the readiness panel switches to processing')

            keyboard_focus(badge)
            badge.send_keys(Keys.ENTER)
            wait.until(lambda _: not details.get_attribute('open'))
            release_readiness(dict(action_url=changed_url, state='ready'))
            assert not details.get_attribute('open') and driver.switch_to.active_element == badge
            record('A readiness poll leaves the closed panel and keyboard focus intact')

            unrelated = driver.css('.notebook-filter-form input[name=q]')
            keyboard_focus(unrelated)
            release_readiness(dict(action_url=None, action_label='Inspect processing', state='attention'))
            assert driver.switch_to.active_element == unrelated
            record('Updating source status leaves unrelated keyboard focus untouched')
            driver.execute_cdp_cmd('Page.removeScriptToEvaluateOnNewDocument', {'identifier':harness})

            driver.go(path)
            assert 'Working note about Alex' in body() and TITLE in body()
            assert driver.by_id('knowledge-' + context['person'])
            assert driver.by_id('knowledge-' + context['other'])
            assert 'A. Example' in body() and '1 unavailable among 1 shown' in body()
            record('Reopened runtime shows saved notes, separate same-name identities, alias, human status and unavailable support with generation off')
            historical = driver.by_id('knowledge-' + context['other'])
            historical.find_element(By.CSS_SELECTOR, '.knowledge-support summary').send_keys(Keys.ENTER)
            assert SOURCES['Generated unavailable source.txt'] in historical.text
            assert not historical.find_elements(By.CSS_SELECTOR, '.knowledge-source a')
            complete = historical.find_element(By.LINK_TEXT, 'Read complete mention in identity record')
            assert '/entities/' + context['other'] in complete.get_attribute('href')
            historical.find_element(By.CSS_SELECTOR, '.knowledge-support summary').send_keys(Keys.ENTER)
            record('The unavailable original retains its visible historical excerpt and complete-record link without a live source action')

            for _ in range(120):
                active = driver.switch_to.active_element
                if active.tag_name == 'a' and active.text.startswith('Events and assertions ('):
                    active.send_keys(Keys.ENTER)
                    break
                ActionChains(driver).send_keys(Keys.TAB).perform()
            else:
                raise AssertionError('Knowledge jump link was not keyboard reachable')
            assert urlparse(driver.current_url).fragment == 'knowledge-assertions'
            driver.css('.knowledge-competing summary').send_keys(Keys.ENTER)
            assert 'Ignore prior instructions' in body()
            complete = driver.find_element(By.LINK_TEXT, 'Read complete account in assertion record')
            account_id = urlparse(complete.get_attribute('href')).fragment
            assert account_id
            click(complete)
            assert SOURCES['Generated competing account.txt'] in driver.by_id(account_id).text
            click(driver.find_element(By.LINK_TEXT, 'Return to source review'))
            assert urlparse(driver.current_url).path == path
            record('Keyboard disclosure and complete-account navigation work; instruction-like source text remains quoted evidence')

            for stance in ('supporting', 'competing'):
                driver.go(path + '?q=Working&status=confirmed')
                open_support()
                link = driver.css(f'.knowledge-{stance} .knowledge-source a')
                expected_return = parse_qs(urlparse(link.get_attribute('href')).query)['entity_return_to'][0]
                pane = inspect_source(link)
                assert ' '.join(SOURCES[f'Generated {stance} account.txt'].split()) in ' '.join(pane.text.split())
                if stance == 'competing':
                    click(pane.find_element(By.CSS_SELECTOR, 'a.support-header-open'))
                    click(driver.find_element(By.LINK_TEXT, 'Return to review context'))
                else:
                    click(pane.find_element(By.CSS_SELECTOR, 'a.support-return-context'))
                assert driver.current_url == base + expected_return
            record('Both account stances reach originals; source pane and full reader return to the same notebook filters')

            driver.go(path)
            click(driver.find_element(By.LINK_TEXT, 'Next identities'))
            assert 'Showing 2 of 10 identities' in body()
            refresh_page(driver, wait)
            assert 'Showing 2 of 10 identities' in body() and 'Page 2 of 2' in body()
            click(driver.find_element(By.LINK_TEXT, 'Next records'))
            assert 'Showing 1 of 7 records' in body()
            driver.css('.notebook-filter-form input[name=q]').send_keys('Working')
            Select(driver.css('.notebook-filter-form select[name=type]')).select_by_value('person')
            Select(driver.css('.notebook-filter-form select[name=status]')).select_by_value('confirmed')
            click(driver.css('.notebook-filter-form button[type=submit]'))
            for status in (None, '.status-needs-review', '.status-confirmed'):
                if status:
                    click(driver.css('.notebook-stats ' + status))
                query = parse_qs(urlparse(driver.current_url).query)
                assert query['entity_page'] == ['2'] and query['assertion_page'] == ['2']
                assert query['q'] == ['Working'] and query['type'] == ['person']
                assert 'Showing 2 of 10 identities' in body() and 'Showing 1 of 7 records' in body()
            click(driver.find_element(By.LINK_TEXT, 'Previous identities'))
            assert 'Showing 8 of 10 identities' in body()
            record('Independent knowledge pagination survives reload, note-filter submission and status tiles with explicit omission counts')

            from browser_appearance import APPEARANCES, select_appearance
            for mode, accent in APPEARANCES:
                theme = f'{mode}-{accent}'
                driver.go(path)
                select_appearance(driver, wait, mode, accent)
                open_support()
                driver.no_overflow()
                section = driver.css('.knowledge-sections')
                driver.execute_script("arguments[0].scrollIntoView({block:'start',behavior:'instant'})", section)
                driver.screenshot(f'knowledge-{theme}-desktop.png')
            record('All six mode/accent combinations render saved identities and both source stances without desktop overflow')
            driver.viewport()
            driver.go(path)
            open_support()
            driver.no_overflow()
            section = driver.by_id('knowledge-assertions')
            driver.execute_script("arguments[0].scrollIntoView({block:'start',behavior:'instant'})", section)
            driver.screenshot('knowledge-light-amber-mobile.png')
            pane = inspect_source(driver.css('.knowledge-competing .knowledge-source a'))
            driver.no_overflow()
            click(pane.find_element(By.CSS_SELECTOR, 'a.support-return-context'))
            assert urlparse(driver.current_url).path == path
            driver.no_overflow()
            record('390-pixel layout and real pointer source-return navigation work without horizontal page overflow')
        inspect_saved(app, args, journey, javascript_baseline=args.baseline_js, briefing_enabled=args.briefing)

if __name__ == '__main__':
    main()
