#!/usr/bin/env python3
"""Check optional Home briefings using disposable synthetic processing and sources."""
from browser_acceptance.runtime import ACTOR, Browser, By, Keys, arguments, scratch, serve, synthetic_app
from tests.workspace_scenarios import seed_waiting, work_counts
from case_intelligence.legacy_names import CURRENT_STEM
from browser_navigation import navigate_to, refresh_page, wait_for_replacement
from functools import partial
import json
import os
import threading
from urllib.parse import parse_qs, urlsplit
from synthetic_browser_environment import isolate_environment

def configured_app(runtime, *, briefing=True):
    isolate_environment()
    os.environ["CASE_INTELLIGENCE_BRIEFING"] = "1" if briefing else "0"
    os.environ["CASE_INTELLIGENCE_AUTOMATIC_DISCOVERY"] = "1"
    return synthetic_app(runtime, learned_retrieval=False, background_ingestion=True, ingestion_workers=1)

def main(argv=None):
    args, checks = arguments(argv), []
    report = dict(synthetic_only=True, passed=False, checks=checks)
    driver = None
    release, entered = threading.Event(), threading.Event()
    try:
        driver = Browser(args, timeout=30)
        wait, find = driver.wait, driver.css
        js = driver.execute_script

        keyboard_to = partial(driver.keyboard_to, limit=160, report=report)

        def choose_question(bench, matter):
            before = work_counts(bench, matter)
            choice = find("[data-briefing-question]")
            text = choice.get_attribute("value")
            assert text and "Suggested" in choice.text
            keyboard_to(choice)
            choice.send_keys(Keys.ENTER)
            wait.until(lambda _: find("#one-box-question").get_attribute("value") == text)
            target = find("#one-box-question")
            assert target.is_displayed() and target.is_enabled()
            driver.require_focus(target, report)
            assert work_counts(bench, matter) == before == (0, 0, 0)
            assert urlsplit(driver.current_url).path == f"/matters/{matter.slug}/home"
            return text

        with scratch() as temporary:
            runtime = temporary / "runtime"
            app = configured_app(runtime)
            bench = app.state.workbench
            matter = seed_waiting(bench, release, entered)
            prefix = f"/matters/{matter.slug}"
            with serve(app, shutdown_timeout=15, release=release.set) as server:
                base = server.base
                wait.until(lambda _: entered.is_set())
                assert bench.workspace.matter_readiness(matter.matter_id).processing_count > 0
                navigate_to(driver, base + prefix + "/home", diagnostics=args.output)
                assert not driver.all_css("[data-discovery-briefing]")
                assert "processing" in find("[data-readiness-count]").text
                assert not find("#one-box-question").is_enabled()
                page = find("html")
                checks.append("Active durable processing retains the existing readiness presentation and suppresses the briefing")
                release.set()
                wait.until(lambda _: bench.workspace.matter_readiness(matter.matter_id).processing_count == 0)
                wait.until(lambda _: js("return !!document.querySelector('[data-discovery-briefing]')"))
                assert find("html") == page and find("#one-box-question").is_enabled()
                checks.append("Finishing real text extraction, indexing and automatic discovery reveals the briefing and enables questions without replacing the page")
                service = bench.entity_service(matter)
                entities, _ = service.list(matter.matter_id, ACTOR)
                place = next(item for item in entities if item["display_name"] == "Amber Cooperative")
                service.update(matter.matter_id, ACTOR, place["entity_id"], expected_revision=place["revision"],
                    display_name="Amber Cooperative", entity_type="place", status="suggested")
                navigate_to(driver, base + prefix + "/home", diagnostics=args.output)
                sections = driver.all_css("[data-briefing-section]")
                assert [section.get_attribute("data-briefing-section") for section in sections] == [
                    "arrived", "people_places", "dates", "unread"]
                assert driver.all_css('[name="question"]') == [find("#one-box-question")]
                assert js("return document.querySelector('[data-one-box-form]').compareDocumentPosition(document.querySelector('[data-discovery-briefing]')) & Node.DOCUMENT_POSITION_FOLLOWING")
                checks.append("The workspace has exactly one question field, ahead of the optional briefing")
                arrived = sections[0].text
                for expected in ("3 sources in the source inventory", "File type: TXT — 3 sources",
                                 "Top-level folder: North — 2 sources", "Root (no folder) — 1 sources",
                                 "Earliest and latest document dates are unavailable"):
                    assert expected in arrived, expected
                checks.append("All four briefing sections are present, file, folder and source counts are exact and document dates remain explicitly unavailable")
                people = sections[1].text
                for expected in ("Suggested person: Alex Example — 3 recorded mentions", "Jordan Sample — 2 recorded mentions",
                                 "Suggested place: Amber Cooperative — 1 recorded mentions"):
                    assert expected in people, expected
                assert "Suggested date: 2024-05-06 — 3 found mentions" in sections[2].text
                assert "Suggested date: 2024-05-07 — 1 found mentions" in sections[2].text
                checks.append("Suggested people, places and busiest mentioned dates retain deterministic frequencies and Suggested labels")
                assert "Unsupported/opaque.bin" in sections[3].text
                assert "Browser-reported selection review:" in sections[3].text
                checks.append("The unread section retains the unsupported intake item and its recorded reason provenance")
                coverage = find("[data-briefing-coverage]")
                assert not coverage.get_attribute("open")
                for line in driver.all_css("[data-briefing-line]"):
                    assert line.find_elements(By.CSS_SELECTOR, "a[href]"), line.text
                questions = driver.all_css("[data-briefing-question]")
                assert len(questions) == 5
                assert all(question.get_attribute("type") == "button" for question in questions)
                checks.append("Every briefing line has source links, coverage begins collapsed, and all five questions require an explicit non-submit choice")

                summary = coverage.find_element(By.CSS_SELECTOR, "summary")
                keyboard_to(summary)
                summary.send_keys(Keys.ENTER)
                assert coverage.get_attribute("open")
                links = js("return [...document.querySelectorAll('[data-discovery-briefing] a[href]')].map(e=>({label:e.textContent.trim(),href:e.getAttribute('href')}))")
                unique = {}
                for link in links:
                    location = urlsplit(link["href"])
                    assert not location.scheme and not location.netloc
                    assert location.path == prefix or location.path.startswith(prefix + "/")
                    assert link["label"]
                    unique.setdefault(link["href"], link["label"])
                assert unique
                for href, label in unique.items():
                    response = driver.execute_async_script("""const done=arguments[arguments.length-1];
                        fetch(arguments[0],{credentials:'same-origin'}).then(async r=>done({
                            status:r.status,type:r.headers.get('content-type'),body:await r.text()}))
                        .catch(e=>done({error:String(e)}));""", href)
                    assert response.get("status") == 200 and "text/html" in response.get("type", ""), (href, response.get("status"))
                    navigate_to(driver, base + href, diagnostics=args.output)
                    # Chrome may acknowledge navigation before the destination's
                    # DOM is observable. Keep the landmark requirement and wait
                    # for the real page, including filtered source-list links.
                    wait.until(lambda _: driver.all_css("main"), href)
                    assert "Internal Server Error" not in find("body").text
                    if "/sources/" in urlsplit(href).path:
                        assert label in find("main").text
                    if "support" in parse_qs(urlsplit(href).query):
                        wait.until(lambda _: js("return !!document.querySelector('#support-pane .support-excerpt')"))
                        assert find("#support-pane").is_displayed()
                report["links_checked"] = len(links)
                report["unique_destinations_opened"] = len(unique)
                checks.append("Every rendered source and coverage link stays in this matter, returns HTML 200 and opens its existing browser destination")

                def question_snapshot():
                    return js("""return [...document.querySelectorAll('[data-briefing-question]')].map(e=>({
                        text:e.textContent,value:e.value,links:[...e.parentElement.querySelectorAll('a')].map(a=>a.outerHTML)}))""")

                def unchanged_sections():
                    return js("""return [...document.querySelectorAll('[data-briefing-section], [data-briefing-coverage]')]
                        .map(e=>e.outerHTML)""")

                def edit_objective(value):
                    navigate_to(driver, base + prefix + "/home", diagnostics=args.output)
                    summary = find("#matter-purpose summary")
                    keyboard_to(summary)
                    summary.send_keys(Keys.ENTER)
                    field = find("#matter-objective")
                    keyboard_to(field)
                    field.clear()
                    field.send_keys(value)
                    save = find("#matter-purpose button[type=submit]")
                    keyboard_to(save)
                    save.send_keys(Keys.ENTER)
                    wait_for_replacement(driver, wait, save)
                    wait.until(lambda _: driver.all_css("[data-discovery-briefing]"))

                navigate_to(driver, base + prefix + "/home", diagnostics=args.output)
                original_questions, original_sections = question_snapshot(), unchanged_sections()
                original_briefing = find("[data-discovery-briefing]").get_attribute("outerHTML")
                edit_objective("Review JORDAN   SAMPLE and 2024-05-07.")
                expected = [original_questions[i] for i in (3, 4, 0, 1, 2)]
                assert question_snapshot() == expected
                assert unchanged_sections() == original_sections
                assert work_counts(bench, matter) == (0, 0, 0)
                refresh_page(driver, wait)
                wait.until(lambda _: driver.all_css("[data-discovery-briefing]"))
                assert question_snapshot() == expected
                checks.append("Native Home objective editing and reload stably promote only existing matching questions with identical text, Suggested labels, links, sections and coverage")
                for objective in ("Unmatched Synthetic", "   ", ""):
                    edit_objective(objective)
                    assert find("[data-discovery-briefing]").get_attribute("outerHTML") == original_briefing
                    assert work_counts(bench, matter) == (0, 0, 0)
                checks.append("Unmatched, whitespace-only and cleared objectives restore byte-identical unsteered briefing markup without creating work")
                edit_objective("Jordan Sample")
                assert question_snapshot() == [original_questions[i] for i in (3, 0, 1, 2, 4)]
                checks.append("A second objective edit promotes its matching question without adding suggestions")

                # Deliver two real Home responses out of order relative to
                # controlled readiness events; no application helper is mocked.
                navigate_to(driver, base + prefix + "/home", diagnostics=args.output)
                draft = "Synthetic unsent briefing draft"
                field = find("#one-box-question")
                field.send_keys(draft)
                kept_focus = find(".tool-menu > summary")
                keyboard_to(kept_focus)
                readiness = driver.execute_async_script("""const done=arguments[arguments.length-1];
                    fetch(arguments[0]).then(r=>r.json()).then(done);""", prefix + "/processing-status")
                assert readiness["can_query"]
                js("""const originalFetch=window.fetch;
                    const state={calls:0,pending:{},staleInstalled:false,restore:()=>{window.fetch=originalFetch;state.observer.disconnect();}};
                    document.querySelector('[data-briefing-region]').dataset.syntheticBriefingFetch='original';
                    state.observer=new MutationObserver(records=>{
                        for(const record of records) for(const node of record.addedNodes){
                            if(node.nodeType===1 && (node.matches('[data-synthetic-briefing-fetch="1"]')
                                || node.querySelector('[data-synthetic-briefing-fetch="1"]'))) state.staleInstalled=true;
                        }
                    });
                    state.observer.observe(document.querySelector('main'),{childList:true,subtree:true});
                    window.syntheticBriefingRace=state;
                    const home=arguments[0];
                    window.fetch=(input,options)=>{
                        if(new URL(typeof input==='string'?input:input.url,location.href).pathname!==home)
                            return originalFetch(input,options);
                        const ordinal=++state.calls;
                        return originalFetch(input,options).then(async response=>{
                            const body=(await response.text()).replace('data-briefing-region',
                                'data-briefing-region data-synthetic-briefing-fetch="'+ordinal+'"');
                            const held=new Response(body,{status:response.status,headers:response.headers});
                            return new Promise(resolve=>{state.pending[ordinal]=()=>resolve(held);});
                        });
                    };""", prefix + "/home")
                processing = {**readiness, "state": "preparing", "processing_count": 1,
                              "overview_processing_count": 1, "can_query": False}
                for payload in (processing, readiness):
                    js(f"window.dispatchEvent(new CustomEvent('{CURRENT_STEM}:readiness',{{detail:arguments[0]}}))", payload)
                wait.until(lambda _: js("return !!window.syntheticBriefingRace.pending[1]"))
                assert find("[data-briefing-region]").get_attribute("hidden")
                for payload in (processing, readiness):
                    js(f"window.dispatchEvent(new CustomEvent('{CURRENT_STEM}:readiness',{{detail:arguments[0]}}))", payload)
                js("window.syntheticBriefingRace.pending[1]()")
                wait.until(lambda _: js("return !!window.syntheticBriefingRace.pending[2]"))
                assert js("return document.querySelector('[data-briefing-region]').dataset.syntheticBriefingFetch") == "original"
                assert not js("return window.syntheticBriefingRace.staleInstalled")
                js("window.syntheticBriefingRace.pending[2]()")
                wait.until(lambda _: js("return document.querySelector('[data-briefing-region]').dataset.syntheticBriefingFetch==='2'"))
                assert not find("[data-briefing-region]").get_attribute("hidden")
                assert not js("return window.syntheticBriefingRace.staleInstalled")
                assert find("#one-box-question").get_attribute("value") == draft
                assert driver.switch_to.active_element == kept_focus
                assert work_counts(bench, matter) == (0, 0, 0)
                js("window.syntheticBriefingRace.restore(); delete window.syntheticBriefingRace")
                checks.append("An overlapping ready/processing cycle discards the held stale Home response, fetches a fresh briefing and preserves the unsent draft and outside focus")

                driver.viewport(430, 932)
                navigate_to(driver, base + prefix + "/home", diagnostics=args.output)
                driver.wait_for_fit()
                assert js("return innerWidth") == 430
                chosen = choose_question(bench, matter)
                driver.wait_for_fit()
                driver.screenshot('briefing-question-430.png')
                assert find("#one-box-question").get_attribute("value") == chosen
                checks.append("At 430 pixels, native Tab and Enter fill and focus the unobscured one box without submitting or creating answer/research work")
                navigate_to(driver, base + prefix + "/home", diagnostics=args.output)
                heading = find("[data-discovery-briefing]")
                js("arguments[0].scrollIntoView({block:'start',behavior:'instant'})", heading)
                driver.wait_for_fit()
                driver.screenshot('briefing-sections-430.png')
                checks.append("The briefing remains within the 430-pixel viewport without horizontal overflow")

            app = configured_app(runtime, briefing=False)
            with serve(app, shutdown_timeout=15) as server:
                base = server.base
                navigate_to(driver, base + prefix + "/home", diagnostics=args.output)
                assert not driver.all_css("[data-discovery-briefing], [data-briefing-question]")
                assert find("#one-box-question").is_displayed()
                assert not driver.all_css('script[src*="/briefing.js"], link[href*="/briefing.css"]')
                checks.append("Disabling the briefing removes its controls and assets while keeping the workspace question field")
        report["passed"] = True
        (args.output / "receipt.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report))
    except Exception as error:
        report.update(passed=False, error={"type": type(error).__name__, "message": str(error)[:2000]})
        if driver is not None:
            try:
                location = urlsplit(driver.current_url)
                report["failure_location"] = location.path + ("?" + location.query if location.query else "")
                driver.screenshot('failure.png')
                (args.output / "failure.html").write_text(driver.page_source)
            except Exception as capture_error:
                report["screenshot_error"] = type(capture_error).__name__
        (args.output / "receipt.json").write_text(json.dumps(report, indent=2) + "\n")
        raise
    finally:
        release.set()
        if driver is not None:
            driver.quit()

if __name__ == "__main__":
    main()
