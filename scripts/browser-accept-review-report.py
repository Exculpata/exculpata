#!/usr/bin/env python3
"""Convert synthetic research, edit its gaps, and download the retained basis."""

from browser_acceptance.runtime import By, EC, arguments, downloads_in, scratch, serve, synthetic_app
import json
from tests.test_report_review_basis import ACTOR, saved_research

def main() -> None:
    args = arguments()
    with scratch() as root:
        downloads = downloads_in(root)
        app = synthetic_app(root / 'runtime')
        with serve(app, args) as host, host.record({}) as outcome:
            driver = host.browser(downloads=downloads)
            wait = driver.wait
            driver.go('/')
            bench = app.state.workbench
            bench.research.close()
            matter = bench.workspace.create_matter("Synthetic Report review", "Browser acceptance", ACTOR)
            job, _ = saved_research(bench, matter)
            driver.go(f'/matters/{matter.slug}/research?job={job.job_id}')
            for details in driver.all_css('details'):
                if details.find_elements(By.CSS_SELECTOR, 'form[action$="/report"]'):
                    driver.execute_script("arguments[0].open = true", details)
            button = driver.clickable('form[action$="/report"] button')
            driver.click(button)
            wait.until(lambda d: "/reports?report=" in d.current_url)
            edit_link = wait.until(EC.element_to_be_clickable((By.LINK_TEXT, 'Edit this draft')))
            driver.centered(edit_link)
            wait.until(lambda d: d.execute_script("const r=arguments[0].getBoundingClientRect(); return r.top >= 56 && r.bottom < innerHeight;", edit_link))
            edit_link.click()
            wait.until(lambda d: len(d.all_css(".report-section-card")) == 7)
            form = driver.css('input[value="Gaps and unresolved questions"]').find_element(By.XPATH, "ancestor::form")
            body = form.find_element(By.CSS_SELECTOR, 'textarea[name="body"]')
            previous = body.get_attribute("value")
            marker = "Reviewer will request the missing gate log."
            body.clear()
            body.send_keys(previous + "\n" + marker)
            save = form.find_element(By.CSS_SELECTOR, 'button[type="submit"]')
            driver.submit_and_wait(save)
            edit_link = wait.until(EC.element_to_be_clickable((By.LINK_TEXT, 'Edit this draft')))
            driver.centered(edit_link)
            wait.until(lambda d: d.execute_script("const r=arguments[0].getBoundingClientRect(); return r.top >= 56 && r.bottom < innerHeight;", edit_link))
            edit_link.click()
            assert any(marker in element.get_attribute("value") for element in driver.all_css('textarea[name="body"]'))

            for width, name in ((1440, "desktop"), (390, "mobile")):
                driver.viewport(width, 1000)
                assert driver.execute_script("return window.innerWidth") == width
                if width < 901:
                    wait.until(lambda d: d.execute_script(
                        "return document.querySelector('[data-matter-rail]').getBoundingClientRect().right <= 1"
                    ))
                assert driver.execute_script("return document.documentElement.scrollWidth <= window.innerWidth")
                driver.centered('input[value="Scope and coverage"]')
                driver.screenshot(f'review-report-{name}.png')
            driver.execute_cdp_cmd("Emulation.clearDeviceMetricsOverride", {})
            driver.click('a[href$="format=markdown"]')
            wait.until(lambda _: bool(list(downloads.glob("*.md"))))
            text = next(downloads.glob("*.md")).read_text()
            assert marker in text and "Scope and coverage" in text and job.job_id in text
            receipt = {"provenance": "synthetic", "checks": ["browser conversion", "seven editable sections",
                "saved gap edit", "desktop and 390px mobile without horizontal overflow", "download retains coverage and original run"]}
            outcome.update(receipt, passed=True)
            print(json.dumps(outcome))

if __name__ == "__main__":
    main()
