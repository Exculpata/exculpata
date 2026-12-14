#!/usr/bin/env python3
"""Exercise plain exact/proximity search with temporary synthetic sources."""
from browser_acceptance.runtime import By, EC, Keys, ROOT, Select, arguments, revision, scratch, serve, synthetic_app
from tests.workspace_scenarios import selected_collection as seed_collection
from browser_navigation import navigate_to
import io
import json
import subprocess
from urllib.parse import parse_qs, urlencode, urlsplit
from tests.source_echo import SourceEcho as SyntheticAnswerGenerator

def main():
    args = arguments()
    with scratch() as temporary:
        app = synthetic_app(temporary / 'runtime', generator=SyntheticAnswerGenerator(), isolated=True)
        with serve(app, args) as host:
            base = host.base
            with host.record({}) as outcome:
                driver = host.browser()
                wait = driver.wait
                driver.go('/')
                bench = app.state.workbench
                matter, store, collection = seed_collection(bench)
                path = base + f"/matters/{matter.slug}/exact-search"

                click = driver.click

                def expect_count(number):
                    # Read within one browser command so a navigation cannot detach
                    # an element between Selenium's lookup and text extraction.
                    wait.until(lambda d: d.execute_script(
                        "return document.getElementById('find-results-heading')?.textContent.trim() === arguments[0]",
                        f"{number} sources found"))

                def screenshot(name, width):
                    driver.check_layout(width)
                    driver.screenshot(f'{name}.png')

                driver.go(f'/matters/{matter.slug}/home')
                click(driver.css('.tool-menu > summary'))
                click(driver.css('.tool-menu a[href$="/exact-search"]'))
                wait.until(lambda d: d.current_url == path)
                assert driver.css('.matter-section-tabs [aria-current="page"]').text == "Workspace"
                assert driver.css('.find-sources-heading h1').text == "Search"
                assert driver.by_id("find-query").is_displayed()
                for width in (901, 960, 1000):
                    screenshot(f"exact-search-tabs-{width}", width)
                    tabs = driver.css(".matter-section-tabs")
                    last = tabs.find_elements(By.CSS_SELECTOR, "a")[-1]
                    driver.execute_script("arguments[0].scrollIntoView({block:'nearest',inline:'end'})", last)
                    assert driver.execute_script("const a=arguments[0].getBoundingClientRect(), b=arguments[1].getBoundingClientRect(); return a.left >= b.left-1 && a.right <= b.right+1", last, tabs)
                screenshot("exact-search-first-use", 1440)
                click(driver.css(".find-refinements > summary"))
                collection = Select(driver.by_id("find-collection"))
                collection.select_by_visible_text("Synthetic selected collection")
                selected_collection = collection.first_selected_option.get_attribute("value")
                driver.fill("#find-query", "bicycle").send_keys(Keys.ENTER)
                expect_count(31)
                click(driver.css(".find-pagination a"))
                wait.until(EC.text_to_be_present_in_element((By.CSS_SELECTOR, ".find-pagination"), "Page 2 of 2"))
                assert len(driver.all_css(".find-document")) == 6
                assert "collection=" + selected_collection in driver.current_url
                search_context = driver.current_url
                click(driver.css(".find-open-source"))
                wait.until(lambda d: "/sources/" in d.current_url)
                click(driver.find_element(By.XPATH, '//a[text()="Return to review context"]'))
                wait.until(lambda d: d.current_url == search_context)
                assert len(driver.all_css(".find-document")) == 6
                click(driver.css('.find-document form button'))
                wait.until(lambda d: "source_set=" in d.current_url and "#matter-question" in d.current_url)
                click(driver.css(".composer-notebook-context > summary"))
                assert Select(driver.by_id("answer-source-set")).first_selected_option.text.startswith("Only")
                driver.execute_script("window.sameThread = true")
                driver.fill("#matter-question", "What does the bicycle record say?")
                click(driver.css("[data-question-form] .ask-button"))
                driver.visible('.conversation-thread #latest')
                assert driver.execute_script("return window.sameThread")
                assert "entity_return_to=" in driver.current_url
                # Keep the synthetic investigation queued so its native controls are deterministic.
                bench.research.close()
                bench.research = None
                driver.fill("#matter-question", "Investigate the bicycle arrival")
                click(driver.css(".composer-notebook-context > summary"))
                click(driver.css("[data-question-form] .investigate-button"))
                details = driver.present('.conversation-research-details')
                click(details)
                cancel = driver.present('form[action*="/cancel"] button')
                click(cancel)
                resume = driver.present('form[action*="/retry"] button')
                click(resume)
                driver.present('form[action*="/cancel"] button')
                click(driver.find_element(By.XPATH, '//a[text()="Return to review context"]'))
                wait.until(lambda d: d.current_url == search_context)
                assert len(driver.all_css(".find-document")) == 6

                navigate_to(driver, path, diagnostics=args.output)
                click(driver.css(".find-refinements > summary"))
                driver.fill("#find-proximity-first", "red bicycle")
                driver.fill("#find-proximity-second", "depot")
                driver.fill("#find-proximity-gap", "4")
                Select(driver.by_id("find-proximity-order")).select_by_value("first")
                driver.by_id("find-proximity-second").send_keys(Keys.ENTER)
                expect_count(29)
                assert "proximity_order=first" in driver.current_url
                assert "red bicycle returned to the depot" in driver.css(".find-excerpt mark").text
                driver.execute_script("arguments[0].scrollIntoView({block:'center',behavior:'instant'});",
                                      driver.css(".find-proximity"))
                screenshot("proximity-controls-desktop", 1440)
                screenshot("proximity-controls-mobile", 390)
                Select(driver.by_id("find-proximity-order")).select_by_value("either")
                click(driver.css(".find-filter-actions button"))
                expect_count(30)
                click(driver.css(".find-pagination a"))
                wait.until(EC.text_to_be_present_in_element((By.CSS_SELECTOR, ".find-pagination"), "Page 2 of 2"))
                assert len(driver.all_css(".find-document")) == 5
                assert "proximity_first=red+bicycle" in driver.current_url
                assert driver.execute_script("return document.documentElement.scrollWidth <= window.innerWidth")

                # Retained basic words may not replace an expression submitted by Enter.
                navigate_to(driver, path + "?words=missing", diagnostics=args.output)
                driver.fill("#find-query", '"red bicycle" NEAR/4 depot').send_keys(Keys.ENTER)
                expect_count(30)
                assert "words=missing" not in driver.current_url and "q=" in driver.current_url
                link = driver.css(".find-location")
                assert "?unit=1" in link.get_attribute("href")
                return_path = parse_qs(urlsplit(link.get_attribute("href")).query)["entity_return_to"][0]
                assert "q=" in return_path
                click(link)
                wait.until(lambda d: "/sources/" in d.current_url)
                assert "Review Synthetic record" in driver.title
                assert "red bicycle returned to the depot" in driver.body()
                screenshot("proximity-source-mobile", 390)
                back = driver.find_element(By.LINK_TEXT, "Return to review context")
                assert back.get_dom_attribute("href") == return_path
                click(back)
                expect_count(30)
                # Exercise distinct conditions in one long unit through rendered
                # highlights, including a literal inside the proximity span.
                mixed = "red " + "neutral " * 50 + "anchor " + "neutral " * 49 + "bicycle"
                store.store_stream("Synthetic mixed evidence.txt", "text/plain", io.BytesIO(mixed.encode()))
                navigate_to(driver, path + "?" + urlencode({"q": "anchor AND red NEAR/100 bicycle"}), diagnostics=args.output)
                wait.until(lambda d: "1 source found" in d.by_id("find-results-heading").text)
                excerpt = driver.css(".find-excerpt").text
                assert all(word in excerpt for word in ("anchor", "red", "bicycle"))
                assert len(excerpt) <= 605
                screenshot("mixed-evidence-mobile", 390)
                receipt = {
                    "provenance": "temporary synthetic sources; no model or live backend required",
                    "commit": revision(),
                    "working_tree_clean": not subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip(),
                    "checks": ["matter Search navigation and active label", "collection and page-2 search retained through inspection and source-scoped conversation", "plain first-use form", "primary Enter search and complete pagination",
                        "plain ordered proximity Enter returns 29 of 31", "either-order Apply filters returns 30 of 31",
                        "proximity fields retained on page 2", "advanced Enter overrides retained basic words",
                        "matching span highlight", "mixed literal/proximity evidence remains visible", "source link opens original unit", "desktop and 390px mobile without horizontal overflow"],
                }
                outcome.update(receipt, passed=True)
                print(json.dumps(outcome))

if __name__ == "__main__":
    main()
