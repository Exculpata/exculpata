#!/usr/bin/env python3
"""Computed contrast on real source controls, using only disposable synthetic data."""
from browser_acceptance.runtime import ActionChains, Keys, Select, arguments, scratch, serve
from tests.workspace_scenarios import paged_library
from selenium.common.exceptions import JavascriptException, TimeoutException
from case_intelligence.generation import UnavailableGenerator
from case_intelligence.workbench import create_workbench_app
from browser_acceptance.inspection import CONTRAST

def verify_contrast_compositing(driver):
    """Exercise the actual browser calculation with independently known colors."""
    cases = (
        ('half opacity on white', 'background:white;color:black', '', 'opacity:.5', None,
         [127.5, 127.5, 127.5], [255, 255, 255]),
        ('inherited dark surface', 'background:rgb(20,20,20);color:white',
         '', '', None, [255, 255, 255], [20, 20, 20]),
        ('alpha foreground', 'background:white', '', 'color:rgba(0,0,0,.5)',
         None, [127.5, 127.5, 127.5], [255, 255, 255]),
        ('translucent nested surface', 'background:black;color:white',
         'background:rgba(255,255,255,.5)', '', None,
         [255, 255, 255], [127.5, 127.5, 127.5]),
        ('nested group opacity', 'background:white', 'background:black;opacity:.5',
         'color:white;opacity:.5', None, [191.25, 191.25, 191.25], [127.5, 127.5, 127.5]),
        ('placeholder alpha and opacity', 'background:white', '',
         'background:transparent;border:0', '::placeholder',
         [191.25, 191.25, 191.25], [255, 255, 255]),
    )
    for label, outer, inner, text, pseudo, foreground, background in cases:
        probe = driver.execute_script("""
            const root=document.createElement('div');
            root.style.cssText=arguments[0];
            const middle=document.createElement('div'); middle.style.cssText=arguments[1];
            const target=document.createElement(arguments[3] ? 'input' : 'span');
            target.style.cssText=arguments[2]; target.id='synthetic-contrast-probe';
            target.placeholder='Synthetic hint'; target.textContent='Synthetic text';
            const style=document.createElement('style');
            style.textContent='#synthetic-contrast-probe::placeholder {color:rgba(0,0,0,.5);opacity:.5}';
            root.append(style,middle); middle.append(target); document.body.append(root);
            return target;
        """, outer, inner, text, pseudo)
        try:
            measured = driver.execute_script(CONTRAST, probe, pseudo, 'color', False)
            if label == 'half opacity on white':
                assert abs(measured['ratio'] - 3.976653) < .001, measured
            for key, expected in (('fg', foreground), ('bg', background)):
                # Compositing onto the opaque canvas returns four channels, including alpha.
                assert all(abs(a - b) < .01 for a, b in zip(measured[key], [*expected, 1], strict=True)), (label, measured)
        finally:
            driver.execute_script('arguments[0].parentElement.parentElement.remove()', probe)
    for style in ('color:color(srgb .5 .5 .5)', 'background-image:linear-gradient(white,black)',
                  'filter:brightness(.5)', 'mix-blend-mode:multiply'):
        probe = driver.execute_script("""
            const target=document.createElement('span'); target.style.cssText=arguments[0];
            target.textContent='Synthetic unsupported paint'; document.body.append(target); return target;
        """, style)
        try:
            try:
                driver.execute_script(CONTRAST, probe, None, 'color', False)
            except JavascriptException as exc:
                assert 'Unsupported contrast' in str(exc), str(exc)
            else:
                raise AssertionError(f'Unsupported paint accepted: {style}')
        finally:
            driver.execute_script('arguments[0].remove()', probe)

def wait_for_light_snapshot(wait, snapshot, light):
    actual = None

    def matches(_):
        nonlocal actual
        actual = snapshot()
        return actual == light

    try:
        wait.until(matches)
    except TimeoutException as exc:
        if len(actual) != len(light):
            difference = f'element count: expected {len(light)}, got {len(actual)}'
        else:
            properties = ('color', 'backgroundColor', 'opacity', 'borderColor')
            difference = next(
                f'element {index} {property}: expected {expected!r}, got {observed!r}'
                for index, (expected_row, actual_row) in enumerate(zip(light, actual, strict=True))
                for property, expected, observed in zip(properties, expected_row, actual_row, strict=True)
                if expected != observed
            )
        raise AssertionError(f'Light computed styles did not settle: {difference}') from exc

def main():
    args = arguments()
    output = args.output
    report = {'synthetic_only': True, 'passed': False, 'checks': []}
    with scratch() as temporary:
        app = create_workbench_app(temporary / 'runtime', generator=UnavailableGenerator(), auth_mode='test')
        matter, _ = paged_library(app.state.workbench)
        with serve(app, args) as host, host.record(report):
            driver = host.browser(size='1440,1100', timeout=30)
            wait = driver.wait
            driver.go(f'/matters/{matter.slug}/setup?view=list&page_size=25&q=synthetic')
            one = driver.css

            def check(selector, pseudo=None, minimum=4.5, property='color', adjacent=False):
                elements = driver.all_css(selector)
                visible = [e for e in elements if e.is_displayed()]
                assert visible, f'Missing visible contrast target: {selector}'
                for element in visible:
                    result = driver.execute_script(CONTRAST, element, pseudo, property, adjacent)
                    assert result['ratio'] >= minimum, f'{selector} {pseudo}: {result}'
                report['checks'].append(f'{selector} {pseudo or property}{' adjacent' if adjacent else ''}: >= {minimum}:1')

            def snapshot():
                return driver.execute_script('''return [...document.querySelectorAll('.source-stat-card, .source-stat-card span, .source-library-filters input[type=search], .source-library-filters select, .source-bulk-toolbar, .button:disabled')].map(e=>{const s=getComputedStyle(e);return [s.color,s.backgroundColor,s.opacity,s.borderColor]})''')

            verify_contrast_compositing(driver)
            report['checks'].append('Contrast calculation composites transparent text and ancestor backgrounds')
            report['checks'].append('Contrast probes preserve inherited surfaces, alpha colors, nested opacity and placeholder opacity')
            if one('[data-assistant-collapse]').is_displayed():
                one('[data-assistant-collapse]').click()
            # Dark is the default appearance. Capture Light only after it is applied.
            Select(one('select[data-theme-picker]')).select_by_value('light')
            wait.until(lambda _: one('html').get_attribute('data-theme') == 'light')
            light = snapshot()
            def outside_disabled_style():
                return driver.execute_script("""
                        const button=document.createElement('button');
                        button.className='button button-danger'; button.disabled=true;
                        button.textContent='Synthetic unrelated disabled action';
                        document.body.append(button);
                        const s=getComputedStyle(button);
                        const result=[s.backgroundColor,s.color,s.opacity,s.borderColor];
                        button.remove(); return result;
                    """)
            from browser_appearance import APPEARANCES, select_appearance
            controls = ('.source-stat-card strong', '.source-stat-card', '.source-library-filters input[type=search]',
                        '.source-library-filters select', '.source-bulk-toolbar strong', '.source-bulk-toolbar select',
                        '[data-source-bulk-submit]:disabled')
            for mode, accent in APPEARANCES:
                select_appearance(driver, wait, mode, accent)
                appearance = f'{mode}/{accent}'
                # Require normal-text AA even for large headings (a stricter target).
                for selector in ('.source-library-title-row h1', '.source-results-heading h3',
                                 '.source-results-heading span', *controls):
                    check(selector)
                search = one('.source-library-filters input[type=search]')
                query = search.get_attribute('value')
                search.clear()
                assert driver.execute_script('return arguments[0].matches(":placeholder-shown")', search)
                check('.source-library-filters input[type=search]', '::placeholder')
                search.send_keys(query)
                selected = one('[data-source-select]')
                driver.click(selected)
                assert selected.is_selected(), f'{appearance}: source row was not selected'
                row = '.source-table-row:has([data-source-select]:checked)'
                for text in ('.source-name-cell strong', '.file-mark', '.source-collection-cell a',
                             '.source-collection-cell small', '.review-badge', '.source-state',
                             '.source-count > span:last-child', '.row-actions a', '.row-actions button'):
                    check(f'{row} {text}')
                Select(one('[data-source-bulk-action]')).select_by_value('create_set')
                placeholder = driver.visible('[data-bulk-set-name]')
                assert driver.execute_script('return arguments[0].matches(":placeholder-shown")', placeholder)
                check('[data-bulk-set-name]', '::placeholder')
                report['checks'].append(f'{appearance}: headings, visible placeholders and selected source-row text meet 4.5:1')
                outside = outside_disabled_style()
                # Disabled actions remain readable on their own theme surface.
                from exculpata_theme_contrast import cr
                def hex_color(value):
                    return '#' + ''.join(f'{int(v):02X}' for v in value.removeprefix('rgb(').removesuffix(')').split(','))
                assert cr(hex_color(outside[0]), hex_color(outside[1])) >= 4.5
                assert float(outside[2]) == 1
            select_appearance(driver, wait, 'dark', 'amber')
            report['checks'].append('All six palettes keep source controls and disabled actions readable')
            one('.source-status-overview').screenshot(str(output / 'accent-status.png'))
            one('.source-library-filters').screenshot(str(output / 'accent-filters.png'))
            one('.source-bulk-toolbar').screenshot(str(output / 'accent-bulk.png'))
            for selector in (*controls, '.source-library-filters > a', '.source-pagination .disabled'):
                check(selector)
            check('.source-library-filters input[type=search]', '::placeholder')
            driver.go(f'/matters/{matter.slug}/setup')
            check('.source-name-cell strong')
            check('.matter-storage-copy')
            driver.go(f'/matters/{matter.slug}/setup?view=list&page_size=25&q=synthetic')
            card = one('.source-stat-card.ready')
            ActionChains(driver).move_to_element(card).perform()
            check('.source-stat-card.ready')
            card.click()
            wait.until(lambda _: one('.source-stat-card.ready').get_attribute('aria-current') == 'page')
            check('.source-stat-card.ready[aria-current="page"]')
            driver.go(f'/matters/{matter.slug}/setup?view=list&page_size=25&q=synthetic')
            # Keyboard focus must be visible on links, inputs, selects and buttons.
            for selector in ('.source-stat-card', '.source-library-filters input[type=search]', '.source-library-filters select', '.source-library-filters button'):
                target = one(selector)
                driver.execute_script('arguments[0].focus()', target)
                target.send_keys(Keys.TAB)
                ActionChains(driver).key_down(Keys.SHIFT).send_keys(Keys.TAB).key_up(Keys.SHIFT).perform()
                assert driver.execute_script('return arguments[0]===document.activeElement && arguments[0].matches(":focus-visible")', target)
                style = driver.execute_script('const s=getComputedStyle(arguments[0]);return [s.outlineStyle,parseFloat(s.outlineWidth)]', target)
                assert style[0] == 'solid' and style[1] >= 2, style
                check(selector, minimum=3, property='outlineColor')
                check(selector, minimum=3, property='outlineColor', adjacent=True)
            one('.source-library-filters').screenshot(str(output / 'accent-focus.png'))
            driver.click(one('[data-source-select-all]'))
            Select(one('[data-source-bulk-action]')).select_by_value('create_set')
            name = one('[data-bulk-set-name]')
            wait.until(lambda _: name.is_displayed())
            check('[data-bulk-set-name]', '::placeholder')
            for control in (name, one('[data-source-bulk-action]')):
                driver.execute_script('arguments[0].disabled=true', control)
                check('[data-bulk-set-name]' if control == name else '[data-source-bulk-action]')
                driver.execute_script('arguments[0].disabled=false', control)
            name.send_keys('Synthetic focused set')
            wait.until(lambda _: one('[data-source-bulk-submit]').is_enabled())
            check('[data-bulk-set-name]')
            check('[data-source-bulk-submit]')
            one('.source-bulk-toolbar').screenshot(str(output / 'accent-bulk-active.png'))
            driver.set_window_size(430, 1000)
            wait.until(lambda _: driver.execute_script('return document.querySelector("[data-matter-rail]").getBoundingClientRect().right <= 0'))
            driver.execute_script('arguments[0].scrollIntoView({block:"center",behavior:"instant"})', one('.source-library-filters'))
            driver.screenshot('accent-mobile.png')
            check('.source-library-filters input[type=search]')
            driver.set_window_size(1440, 1100)
            driver.go(f'/matters/{matter.slug}/setup?view=list&page_size=25&q=synthetic')
            select_appearance(driver, wait, 'light', 'cyan')
            wait_for_light_snapshot(wait, snapshot, light)
            report['checks'].append('Light computed styles preserved after theme round trip')
            report['passed'] = True
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
