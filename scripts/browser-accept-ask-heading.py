#!/usr/bin/env python3
"""Measure Ask and Review readability with the offline Harbor Street demo."""
from browser_acceptance.runtime import By, arguments, scratch, serve
from browser_acceptance.runtime import enter_action
from browser_acceptance.inspection import CONTRAST
from urllib.parse import urlsplit
from demo import require_response, seed_demo

def main():
    args = arguments()
    report = {'synthetic_only': True, 'passed': False, 'checks': [], 'measurements': []}
    with scratch() as temporary:
        print('Preparing isolated synthetic Harbor Street demo', flush=True)
        with seed_demo(temporary) as demo:
            with serve(demo.app, args, lifespan="off") as host:
                prefix = f'/matters/{demo.matter.slug}'
                with host.record(report):
                    driver = host.browser(flags=('--disable-gpu',), timeout=30)
                    report['browser_version'] = driver.capabilities['browserVersion']
                    wait, one = driver.wait, driver.css

                    def navigate(element):
                        enter_action(driver, wait, driver.centered(element))

                    def current_section(label):
                        selected = one('.matter-section-tabs [aria-current="page"] > span')
                        assert selected.get_attribute('textContent') == label

                    driver.go(demo.home_path)
                    navigate(one('button[name="identity_subject"][value="taylor-morgan"]'))
                    wait.until(lambda _: urlsplit(driver.current_url).path == demo.home_path)
                    for width, height in ((1440, 1000), (390, 844)):
                        # CDP sets an exact CSS viewport, including below desktop window minimums.
                        driver.viewport(width, height)
                        driver.go(demo.home_path)
                        navigate(one(f'.recent-work a[href="{prefix}#evidence-conversation"]'))
                        current_section('Workspace')
                        assert one('.matter-switcher span').get_attribute('textContent') == 'Harbor Street'
                        report['checks'].append(f'{width}px: Home → Ask navigation')
                        from browser_appearance import APPEARANCES, select_appearance
                        for mode, accent in (*APPEARANCES, ('light', 'cyan')):
                            appearance = f'{mode}-{accent}'
                            print(f'Measuring {width}px {appearance} heading', flush=True)
                            select_appearance(driver, wait, mode, accent)
                            driver.execute_script('window.scrollTo(0, 0)')
                            heading = one('#conversation-heading')
                            assert heading.is_displayed()
                            assert driver.execute_script('''const r=arguments[0].getBoundingClientRect();
                                return innerWidth === arguments[1] && r.left >= 0 && r.right <= innerWidth
                                    && r.top >= 0 && r.bottom <= innerHeight
                                    && document.documentElement.scrollWidth <= innerWidth;''', heading, width)
                            measured = driver.execute_script(CONTRAST, heading, None, 'color', False)
                            report['measurements'].append({'width': width, 'theme': appearance, **measured})
                            if mode == 'light':
                                # Light headings use the shared readable text token, including after round trip.
                                assert measured['fg'] == [11, 13, 16, 1], measured
                            driver.screenshot(f'ask-heading-{appearance}-{width}.png')
                            report['checks'].append(f'{width}px {appearance}: heading visible without overflow')
                        navigate(one(f'.matter-section-tabs a[href="{prefix}/home"]'))
                        one('.tool-menu > summary').click()
                        navigate(one(f'.tool-menu a[href="{prefix}/exact-search"]'))
                        assert urlsplit(driver.current_url).path == prefix + '/exact-search'
                        current_section('Workspace')
                        assert one('.find-sources-heading h1').text == "Search"
                        navigate(one(f'.matter-section-tabs a[href="{prefix}/home"]'))
                        navigate(one(f'.recent-work a[href="{prefix}#evidence-conversation"]'))
                        current_section('Workspace')
                        report['checks'].append(f'{width}px: Ask → Search → Ask navigation')
                    # Reproduce the remaining Review/selected-conversation contrast gaps
                    # at the reported viewport, using saved empty conversations (no inference).
                    driver.viewport(1920, 1080)
                    conversations = []
                    for title in ('Harbor Street timeline', 'Harbor Street records'):
                        response = require_response(demo.client.post(prefix + '/conversations',
                            headers={'Accept': 'application/json'}), 201).json()
                        conversations.append(response['conversation_id'])
                        require_response(demo.client.post(
                            prefix + '/conversations/' + response['conversation_id'] + '/rename',
                            data={'title': title, 'expected_updated_at': response['updated_at']}), 303)
                    light_before = None
                    for mode, accent in (('light', 'cyan'), *APPEARANCES, ('light', 'cyan')):
                        appearance = f'{mode}-{accent}'
                        select_appearance(driver, wait, mode, accent)
                        driver.go(prefix + '/setup')
                        assert one('.source-library-title-row h1').text == 'Sources'
                        assert one('#source-intake').get_attribute('aria-label') == 'Add sources'
                        assert one('[data-file-chooser]').is_displayed()
                        review = one('.source-library-title-row h1')
                        assert review.is_displayed()
                        measured = driver.execute_script(CONTRAST, review, None, 'color', False)
                        report['measurements'].append({
                            'width': 1920, 'theme': appearance, 'target': 'review-heading', **measured})
                        driver.screenshot(f'ask-heading-review-{appearance}-1920.png')
                        report['checks'].append(f'1920px {appearance}: Review / Add sources heading visible')

                        driver.go(prefix + '?conversation=' + conversations[0])
                        one('.conversation-history > summary').click()
                        selected = one('.conversation-history-item[aria-current]')
                        assert selected.get_attribute('aria-current') == 'true'
                        assert selected.find_element(By.CSS_SELECTOR, 'span').text == 'Harbor Street timeline'
                        colors = {'ask-heading': driver.execute_script(
                            CONTRAST, one('#conversation-heading'), None, 'color', False)}
                        report['measurements'].append({'width': 1920, 'theme': appearance,
                            'target': 'ask-heading', **colors['ask-heading']})
                        driver.execute_script(
                            'arguments[0].scrollIntoView({block:"center",behavior:"instant"})', selected)
                        for target, selector in (
                            ('selected-title', '.conversation-history-item[aria-current] > span'),
                            ('selected-metadata', '.conversation-history-item[aria-current] small'),
                            ('unselected-title', '.conversation-history-item:not([aria-current]) > span'),
                            ('unselected-metadata', '.conversation-history-item:not([aria-current]) small'),
                        ):
                            element = one(selector)
                            assert element.is_displayed()
                            assert driver.execute_script('''const r=arguments[0].getBoundingClientRect();
                                return innerWidth === 1920 && innerHeight === 1080 && r.left >= 0
                                    && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight
                                    && document.documentElement.scrollWidth <= innerWidth;''', element)
                            measured = driver.execute_script(CONTRAST, element, None, 'color', False)
                            colors[target] = measured
                            report['measurements'].append({
                                'width': 1920, 'theme': appearance, 'target': target, **measured})
                        if mode == 'light':
                            # Light selected cards use raised surfaces and the shared text tokens.
                            assert colors['selected-title']['fg'] == [11, 13, 16, 1]
                            assert colors['selected-metadata']['fg'] == [90, 96, 105, 1]
                            assert colors['selected-title']['bg'] == [255, 255, 255, 1]
                            assert colors['selected-metadata']['bg'] == [255, 255, 255, 1]
                            if accent == 'cyan':
                                if light_before is not None:
                                    assert colors == light_before
                                light_before = colors
                        driver.screenshot(f'ask-heading-conversation-{appearance}-1920.png')
                        report['checks'].append(f'1920px {appearance}: selected and unselected conversation labels visible')
                    report['checks'].append('1920px: Light selected-card token colors preserved through six-palette round trip')
                    # Capture every state even when the original dark contrast fails.
                    for measured in report['measurements']:
                        assert measured['ratio'] >= 4.5, measured
                    report['checks'].append('All measured heading colors meet 4.5:1 against the painted background')
                    report['passed'] = True
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
