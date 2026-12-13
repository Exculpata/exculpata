#!/usr/bin/env python3
"""Evidence-connection browser acceptance in a disposable synthetic app."""
from browser_acceptance.runtime import By, EC, Keys, arguments, inspect_saved, scratch
from browser_navigation import navigate_to, wait_for_replacement
from urllib.parse import parse_qs, urlparse
from tests.assertion_scenarios import ORIGINALS, EVENT_TITLE, DATE_UNCERTAINTY, app_at, seed
from browser_acceptance.inspection import CONTRAST, click_navigation

def main():
    args = arguments(fresh=True)
    with scratch() as temporary:
        runtime = temporary / 'runtime'
        context, app = seed(runtime, graph=True), app_at(runtime)
        def journey(driver, record):
            base, prefix = driver.base, f'/matters/{context["slug"]}'
            wait, body = driver.wait, driver.body

            def click(element):
                click_navigation(driver, wait, driver.centered(element), whole=True)

            def graph_ready(identity):
                wait.until(EC.text_to_be_present_in_element((By.TAG_NAME, 'h1'), 'Evidence connections'))
                assert parse_qs(urlparse(driver.current_url).query)['entity_id'] == [identity]
                assert EVENT_TITLE in body() and DATE_UNCERTAINTY in body() and '03/04/2026' in body()
                assert "Human review: Disputed" in driver.css(".graph-evidence-record .eyebrow").get_property("textContent")
                assert "human review: disputed" in body().casefold()

            def keyboard_link(predicate):
                for _ in range(100):
                    active = driver.switch_to.active_element
                    if active.tag_name == 'a' and predicate(active):
                        active.send_keys(Keys.ENTER)
                        wait_for_replacement(driver, wait, active)
                        return
                    active.send_keys(Keys.TAB)
                raise AssertionError('Keyboard traversal did not reach the expected link')

            def open_accounts():
                for details in driver.all_css('details.graph-account'):
                    if not details.get_attribute('open'):
                        summary = details.find_element(By.TAG_NAME, 'summary')
                        driver.click(summary)

            def readable_cards():
                for selector in ('.graph-focus h2', '.graph-focus p', '.graph-evidence-record > p',
                                 '.graph-account blockquote'):
                    for element in driver.all_css(selector):
                        if element.is_displayed():
                            ratio = driver.execute_script(CONTRAST, element, None, 'color', False)['ratio']
                            assert ratio >= 4.5, f'{selector}: contrast {ratio:.2f}:1'

            driver.go(prefix + '/entities/' + context['person'])
            keyboard_link(lambda element: element.text == 'Explore connections')
            graph_ready(context['person'])
            # Entry omits the default page; original links expose the canonical
            # current context including page=1 and its prior-review destination.
            original_href = driver.css('a.graph-original-link').get_attribute('href')
            graph_url = base + parse_qs(urlparse(original_href).query)['entity_return_to'][0]
            assert context['unrelated'] not in driver.page_source
            record('Keyboard entry from the entity opens source-backed connections, with disputed review status and the raw uncertain date')

            navigate_to(driver, graph_url, diagnostics=args.output)
            keyboard_link(lambda element: '/connections?' in (element.get_attribute('href') or '')
                and parse_qs(urlparse(element.get_attribute('href')).query).get('entity_id') == [context['place']])
            graph_ready(context['place'])
            assert 'Cedar Depot' in driver.by_id('focus-heading').text
            record('A neighboring graph link is reachable with Tab and Enter and refocuses the same evidence neighborhood')

            for stance, expected in (('supporting', ORIGINALS['Generated supporting account.txt']),
                                     ('competing', ORIGINALS['Generated competing account.txt'])):
                navigate_to(driver, graph_url, diagnostics=args.output)
                account = driver.css('.graph-account-' + stance)
                summary = account.find_element(By.TAG_NAME, 'summary')
                driver.click(summary)
                assert expected in account.text
                click(account.find_element(By.LINK_TEXT, 'Open original passage'))
                pane = driver.visible('#support-pane')
                assert expected in pane.text
                if stance == 'competing':
                    click(driver.css('a.support-header-open'))
                    assert expected in body()
                    return_link = driver.find_element(By.LINK_TEXT, 'Return to review context')
                else:
                    return_link = pane.find_element(By.CSS_SELECTOR, 'a.support-return-context')
                click(return_link)
                graph_ready(context['person'])
                assert driver.current_url == graph_url
            record('Supporting and competing accounts open exact original passages; the source pane and full reader return to the same graph context')

            click(driver.find_element(By.LINK_TEXT, 'Find more originals'))
            query = parse_qs(urlparse(driver.current_url).query)
            assert query.get('phrase') == ['Alex Example'] and query.get('search') == ['true']
            assert 'Alex Example' in body()
            record('Find more originals opens the selected name through the literal phrase search control')

            from browser_appearance import APPEARANCES, select_appearance
            for theme, accent in APPEARANCES:
                label = f'{theme}-{accent}'
                navigate_to(driver, graph_url, diagnostics=args.output)
                select_appearance(driver, wait, theme, accent)
                graph_ready(context['person'])
                driver.no_overflow()
                driver.execute_script('window.scrollTo(0,0)')
                driver.screenshot(f'connections-{label}-desktop.png')
                driver.css('.graph-diagram-panel').screenshot(str(args.output / f'connections-{label}-diagram.png'))
                open_accounts()
                driver.by_id('connection-evidence').screenshot(str(args.output / f'connections-{label}-evidence.png'))
                readable_cards()
                diagram_size = driver.css('svg.evidence-graph').rect
                assert diagram_size['width'] >= 1000 and diagram_size['height'] >= 200, diagram_size
            record('All six mode/accent combinations preserve the diagram, labeled roles, competing accounts, and original-source actions')

            driver.viewport()
            navigate_to(driver, graph_url, diagnostics=args.output)
            graph_ready(context['person'])
            driver.no_overflow()
            diagram = driver.css('.graph-diagram-scroll')
            assert driver.execute_script('return arguments[0].scrollWidth > arguments[0].clientWidth', diagram)
            driver.execute_script('window.scrollTo(0,0)')
            driver.screenshot('connections-light-amber-mobile.png')
            open_accounts()
            evidence = driver.by_id('connection-evidence')
            driver.execute_script("arguments[0].scrollIntoView({block:'start',behavior:'instant'})", evidence)
            driver.no_overflow()
            driver.screenshot('connections-light-amber-mobile-evidence.png')
            click(driver.css('.graph-account-competing a.graph-original-link'))
            pane = driver.visible('#support-pane')
            assert ORIGINALS['Generated competing account.txt'] in pane.text
            driver.no_overflow()
            return_link = driver.visible('#support-pane a.support-return-context')
            driver.screenshot('connections-mobile-source-return.png')
            click(return_link)
            graph_ready(context['person'])
            assert driver.current_url == graph_url
            record('At 390 pixels only the diagram scrolls horizontally; evidence and original-source return remain usable without document overflow')
        inspect_saved(app, args, journey, graph=True,
                           scope='Read-only connections over generated saved records. No model, installed node, external source, or private deployment used.')

if __name__ == '__main__':
    main()
