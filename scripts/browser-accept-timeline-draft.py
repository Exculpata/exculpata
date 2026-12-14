#!/usr/bin/env python3
"""Desktop/mobile timeline acceptance against a disposable synthetic app."""
from browser_acceptance.runtime import By, Select, arguments, scratch, serve, synthetic_app
import json
from fastapi.testclient import TestClient
from tests.timeline_scenarios import unanchored_timeline

def main():
    args, checks = arguments(), []
    with scratch() as temporary:
        runtime=temporary/'runtime'
        with TestClient(synthetic_app(runtime)) as client:
            slug = unanchored_timeline(client)
        with serve(synthetic_app(runtime), args) as host:
            driver = host.browser(size=None)
            wait = driver.wait
            path = f'/matters/{slug}/timeline/draft'
            for width in (1440,390):
                driver.set_window_size(width,1000)
                driver.viewport(width, 1000, mobile=width <= 480)
                driver.go(path)
                wait.until(lambda d:d.find_element(By.TAG_NAME,'h1').text=='Draft timeline')
                assert 'for attorney review' in driver.body()
                checks.append(f'{width}: review banner visible')
                assert len(driver.all_css('.timeline-conflict-pair .timeline-entry'))==2
                checks.append(f'{width}: both conflicting dates visible')
                assert 'The next morning' in driver.body()
                checks.append(f'{width}: unresolved mention visible')
                assert driver.execute_script('return innerWidth') == width
                assert driver.execute_script('return document.documentElement.scrollWidth <= innerWidth')
                if width <= 480:
                    cards=driver.all_css('.timeline-conflict-pair .timeline-entry')
                    assert cards[1].rect['y'] >= cards[0].rect['y']+cards[0].rect['height']
                checks.append(f'{width}: no horizontal overflow')
                driver.click(".cited-context summary")
                assert driver.css('.cited-context-excerpt').is_displayed()
                checks.append(f'{width}: citation drawer opens')
                driver.screenshot(f'timeline-{width}.png')
                driver.click(".timeline-source")
                wait.until(lambda d:'support=' in d.current_url)
                checks.append(f'{width}: original passage opens')
            driver.go(path)
            form=driver.css('.timeline-promote')
            Select(form.find_element(By.NAME,'entity_selection')).select_by_index(1)
            driver.click(form.find_element(By.TAG_NAME, 'button'))
            wait.until(lambda d:'/assertions/' in d.current_url)
            assert 'Needs Review' in driver.body()
            checks.append('Promotion creates an event needing review')
            (args.output/'receipt.json').write_text(json.dumps({'checks':checks,'passed':True,'synthetic_only':True},indent=2)+'\n')
            print(json.dumps({'checks':len(checks),'passed':True}))

if __name__=='__main__':
    main()
