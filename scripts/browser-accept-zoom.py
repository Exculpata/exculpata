#!/usr/bin/env python3
"""Verify native Chrome zoom and scaled workflows with disposable synthetic data.

ChromeDriver's prefs are confined to its temporary profile:
https://developer.chrome.com/docs/chromedriver/capabilities
Chromium's ChromeZoomLevelPrefs maps the default partition to key "x" and
passes its default_zoom_level preference directly to HostZoomMap:
https://chromium.googlesource.com/chromium/src/+/lkgr/chrome/browser/ui/zoom/chrome_zoom_level_prefs.cc
Zoom level is log(factor) / log(1.2). Every run proves the preference took effect
using the unchanged outer window, inverse layout viewport and scaled DPR.
No viewport, deviceScaleFactor, pinch/page scale or CSS zoom override is used.
"""
from browser_acceptance.runtime import By, Keys, arguments, revision, scratch, serve, synthetic_app
from tests.workspace_scenarios import ZOOM_NAME as SOURCE_NAME, SOURCE_TEXT, long_notes
from browser_navigation import wait_for_replacement
import json
import math
from selenium.common.exceptions import TimeoutException, WebDriverException
from case_intelligence.managed_storage import StoragePolicy

ZOOMS = (1, 1.25, 1.5, 2, 4)

def main():
    args = arguments()
    report = {'passed': False, 'synthetic_only': True, 'checks': [], 'measurements': {},
        'method': 'Native Chrome default zoom in a new temporary profile per factor; fixed 1280x1200 outer window; no emulation or CSS zoom.',
        'unrun_checks': ['OS display scaling', 'Safari/WebKit native zoom', 'physical mobile', 'screen reader']}
    with scratch() as temporary:
        app = synthetic_app(temporary / 'runtime', storage_policy=StoragePolicy(reserve_bytes=0), isolated=True)
        bench = app.state.workbench
        matter = long_notes(bench)
        with serve(app, args) as host:
            prefix = f'/matters/{matter.slug}'
            with host.record(report):
                baseline = None
                for factor in ZOOMS:
                    percent = str(round(factor * 100))
                    driver = host.browser(size='1280,1200', prefs={'partition.default_zoom_level': {'x': math.log(factor) / math.log(1.2)}})
                    wait = driver.wait
                    driver.go(prefix + '/notebook')
                    js, find = driver.execute_script, driver.css
                    metrics = js('''return {inner_width:innerWidth,inner_height:innerHeight,
                        outer_width:outerWidth,outer_height:outerHeight,dpr:devicePixelRatio,
                        visual_scale:visualViewport.scale,root_css_zoom:getComputedStyle(document.documentElement).zoom,
                        body_css_zoom:getComputedStyle(document.body).zoom};''')
                    report['measurements'][percent] = metrics
                    if baseline is None:
                        baseline = metrics
                    assert metrics['outer_width'] == baseline['outer_width'], metrics
                    assert metrics['outer_height'] == baseline['outer_height'], metrics
                    assert abs(metrics['inner_width'] - baseline['inner_width'] / factor) <= 1, metrics
                    assert abs(metrics['inner_height'] - baseline['inner_height'] / factor) <= 1, metrics
                    assert abs(metrics['dpr'] / baseline['dpr'] - factor) <= .02, metrics
                    assert metrics['visual_scale'] == 1, metrics
                    assert metrics['root_css_zoom'] == metrics['body_css_zoom'] == '1', metrics
                    if factor == 1:
                        host.close(driver)
                        driver = None
                        continue
                    report['checks'].append(f'{percent}% native zoom verified by unchanged outer window, inverse layout viewport, DPR and unscaled visual viewport')

                    def no_overflow(js=js, percent=percent):
                        assert js('return document.documentElement.scrollWidth <= innerWidth + 1'), (percent, 'Page scrolls sideways')

                    def reachable(element, js=js, wait=wait):
                        js('arguments[0].scrollIntoView({block:"center",inline:"nearest",behavior:"instant"})', element)
                        wait.until(lambda _, js=js: js('''const e=arguments[0],r=e.getBoundingClientRect();
                            return r.width>0 && r.left>=-1 && r.right<=innerWidth+1 && r.top>=0 && r.bottom<=innerHeight+1
                            && e.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));''', element))

                    no_overflow()
                    suggestion = find('.suggestion-tool button')
                    reachable(suggestion)
                    assert suggestion.is_enabled()
                    driver.screenshot(f'zoom-{percent}-notes.png')
                    suggestion.click()
                    wait_for_replacement(driver, wait, suggestion)
                    wait.until(lambda _, driver=driver: driver.all_css('.notebook-item.status-suggested .notebook-provenance a'))

                    def open_support(driver=driver):
                        # Locate, reveal and click with fresh handles; if the page is
                        # replaced meanwhile, the wait simply tries again.
                        try:
                            candidate = next(item for item in driver.all_css('.notebook-item.status-suggested')
                                if 'North Annex' in item.text)
                            support = candidate.find_element(By.CSS_SELECTOR, '.notebook-provenance a')
                            reachable(support)
                            support.click()
                            return True
                        except TimeoutException:
                            raise
                        except (StopIteration, WebDriverException):
                            return False

                    wait.until(lambda _: open_support())
                    # The link may load a new page: read the pane in one script call so
                    # no element handle from the previous document is ever reused.
                    def support_shown(js=js):
                        try:
                            return js("""const pane = document.querySelector('.support-pane');
                                return !!pane && pane.getClientRects().length > 0 && pane.textContent.includes('North Annex');""")
                        except TimeoutException:
                            raise
                        except WebDriverException:
                            return False

                    wait.until(lambda _: support_shown())
                    report['checks'].append(f'{percent}% zoom: Find review suggestions remains reachable, submits, and opens the Suggested place original support')

                    driver.go(prefix + '/setup?view=list')
                    no_overflow()
                    # Six destinations appear as direct links when they fit, otherwise
                    # in the section navigator. Both must be keyboard reachable.
                    compact = driver.all_css('.matter-section-disclosure')
                    if compact:
                        disclosure = compact[0]
                        summary = disclosure.find_element(By.CSS_SELECTOR, 'summary')
                        assert 'Review' in summary.text
                        reachable(summary)
                        summary.send_keys(Keys.ENTER)
                        links = disclosure.find_elements(By.CSS_SELECTOR, 'a')
                    else:
                        links = find('.matter-section-tabs').find_elements(By.CSS_SELECTOR, ':scope > a')
                        js('arguments[0].focus()', links[0])
                        links = links[1:]
                        assert driver.switch_to.active_element.text.strip() == 'Workspace'
                    assert len(links) == (6 if compact else 3)
                    for link in links:
                        driver.switch_to.active_element.send_keys(Keys.TAB)
                        assert driver.switch_to.active_element == link
                        reachable(link)
                    if compact:
                        reachable(summary)
                        summary.click()
                    row = find('.source-table-row')
                    name = row.find_element(By.CSS_SELECTOR, '.source-name-cell strong')
                    assert name.text == SOURCE_NAME
                    width = js('return arguments[0].getBoundingClientRect().width', name)
                    assert width >= 140, (percent, width)
                    assert js('''const r=document.createRange();r.selectNodeContents(arguments[0]);
                        const b=arguments[1].getBoundingClientRect();return [...r.getClientRects()].every(
                        a=>a.left>=b.left-1&&a.right<=b.right+1);''', name, row)
                    read = row.find_element(By.CSS_SELECTOR, '.source-open-action')
                    reachable(read)
                    no_overflow()
                    driver.screenshot(f'zoom-{percent}-sources.png')
                    read.click()
                    wait.until(lambda _, find=find: SOURCE_TEXT in find('main').text)
                    report['checks'].append(f'{percent}% zoom: matter navigation exposes all six keyboard destinations; full source identity and Read document remain usable')
                    host.close(driver)
                    driver = None
                assert report['measurements']['400']['inner_width'] == 320, report['measurements']['400']
                report.update(passed=True, browser='Chrome for Testing',
                    commit=revision())
    print(json.dumps(report, indent=2))

if __name__ == '__main__':
    main()
