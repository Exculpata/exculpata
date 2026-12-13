#!/usr/bin/env python3
"""Exercise the shared workspace entry point with temporary synthetic records.

The deterministic answer client checks routing and cited-answer presentation;
it does not measure model quality. Every action uses the existing product UI.
"""
from browser_acceptance.runtime import ACTOR, ActionChains, By, EC, Keys, arguments, scratch, serve, synthetic_app
from tests.routing_scenarios import LEDGER_TEXT as SOURCE_TEXT, EXACT, QUESTION, UNSUPPORTED_QUESTION, EVERY_SOURCE, SyntheticAnswerGenerator, arrival
from browser_navigation import navigate_to, refresh_page
from functools import partial
import json
import os
from urllib.parse import parse_qs, urlsplit
from selenium.common.exceptions import StaleElementReferenceException
from case_intelligence.ask_router import classify

def wait_for_destination(wait, path, reason):
    """Re-find the route reason if answer completion replaces the document."""
    def arrived(driver):
        if not driver.execute_script("""const route = document.querySelector('[data-one-box-switch]');
            if (location.pathname !== arguments[0] || document.readyState !== 'complete'
                || !route?.querySelector('.one-box-route-reason')?.textContent.includes(arguments[1])) return false;
            if (!route.open) route.querySelector('summary').click();
            return true;""",
            path, reason):
            return False
        try:
            element = driver.find_element(By.CSS_SELECTOR, '.one-box-route-reason')
            assert element.is_displayed() and reason in element.text
        except StaleElementReferenceException:
            # The next poll checks the destination again and gets a fresh handle.
            return False
        return True

    wait.until(arrived)

def main(argv=None):
    args = arguments(argv)
    os.environ["CASE_INTELLIGENCE_DEEPER_INVESTIGATION"] = "1"
    checks = []
    report = dict(synthetic_only=True, passed=False, checks=checks)
    with scratch() as temporary:
        generator = SyntheticAnswerGenerator()
        app = synthetic_app(temporary / 'runtime', generator=generator, isolated=True)
        bench = app.state.workbench
        matter, empty, document = arrival(bench)
        prefix = f"/matters/{matter.slug}"
        with serve(app, args) as host, host.record(report, location=True):
            base = host.base
            driver = host.browser(timeout=30)
            wait, find = driver.wait, driver.css
            js = driver.execute_script

            click, keyboard_to = driver.click, partial(driver.keyboard_to, report=report)

            def home_submit(text, *, keyboard=False):
                driver.go(prefix + '/home')
                field = find("#one-box-question")
                assert field.is_enabled()
                if keyboard:
                    keyboard_to(field)
                field.send_keys(text)
                button = find("[data-one-box-form] button[type=submit]")
                if keyboard:
                    ActionChains(driver).send_keys(Keys.TAB).perform()
                    assert driver.switch_to.active_element == button
                    driver.require_focus(button, report)
                    button.send_keys(Keys.ENTER)
                else:
                    click(button)

            def destination(path, text):
                wait_for_destination(wait, prefix + path, classify(text).reason)

            def conversation():
                wait.until(lambda _: urlsplit(driver.current_url).path == prefix
                    and "conversation" in parse_qs(urlsplit(driver.current_url).query))
                query = parse_qs(urlsplit(driver.current_url).query)
                assert "conversation" in query and "one_box_text" not in query
                assert set(query) <= {"conversation", "one_box_kind"}

            def alternatives(current):
                summary = find("[data-one-box-switch] > summary")
                assert summary.text == "Not what you meant?"
                if not find("[data-one-box-switch]").get_property("open"):
                    keyboard_to(summary)
                    summary.send_keys(Keys.ENTER)
                controls = driver.all_css("[data-one-box-kind]")
                assert {item.get_attribute("data-one-box-kind") for item in controls} == (
                    {"exact", "question", "every_source"} - {current})
                assert all(item.is_displayed() and item.is_enabled() for item in controls)
                return controls

            def no_review_started():
                assert bench.workspace.review_runs(matter.matter_id, ACTOR) == ()
                assert bench.workspace.review_criteria(matter.matter_id, ACTOR) == ()

            driver.go(prefix + '/home')
            field = find("#one-box-question")
            assert field.accessible_name == "Ask a question or search discovery"
            assert js("return Array.from(arguments[0].labels).some(e=>e.getClientRects().length)", field)
            form = find("[data-one-box-form]")
            assert urlsplit(form.get_attribute("action")).path == prefix + "/one-box"
            assert form.find_element(By.CSS_SELECTOR, 'input[name="csrf_token"]').get_attribute("value")
            assert driver.all_css('main [name="question"]') == [field]
            assert find("[data-upload-form]").get_attribute("action") == base + prefix + "/uploads"
            nav = {item.get_attribute("title"): urlsplit(item.get_attribute("href"))
                for item in driver.all_css(".matter-section-tabs a")}
            assert nav["Discovery"].path == prefix + "/setup"
            assert parse_qs(nav["Discovery"].query)["view"] == ["list"]
            assert nav["Case File"].path == prefix + "/work-product"
            ActionChains(driver).send_keys("/").perform()
            assert driver.switch_to.active_element == field and not field.get_attribute("value")
            checks.append("The workspace has one labeled CSRF form with a keyboard shortcut, intake, Discovery and Case File")

            home_submit(EXACT)
            destination("/exact-search", EXACT)
            assert parse_qs(urlsplit(driver.current_url).query)["q"] == [EXACT]
            wait.until(lambda _: "1 source found" in find("#find-results-heading").text)
            assert SOURCE_TEXT in find(".find-excerpt").text
            exact_url = driver.current_url
            checks.append("Quoted input reaches exact search with unchanged text, the classifier reason and the matching source")
            click(find(".find-open-source"))
            wait.until(lambda _: "/sources/" in urlsplit(driver.current_url).path)
            assert SOURCE_TEXT in find("main").text
            checks.append("Exact search opens the original synthetic source")

            navigate_to(driver, exact_url, diagnostics=args.output)
            controls = alternatives("exact")
            checks.append("The route switch exposes exactly the other two choices through a native keyboard disclosure")
            choose = next(item for item in controls if item.get_attribute("data-one-box-kind") == "every_source")
            keyboard_to(choose)
            choose.send_keys(Keys.ENTER)
            wait.until(lambda _: urlsplit(driver.current_url).path == prefix + "/full-review")
            assert find("[data-criterion-instructions]").get_attribute("value") == EXACT
            assert find(".workflow-scope-card").is_displayed()
            assert find(".workflow-scope-card strong").text == "1"
            no_review_started()
            assert generator.calls == 0
            checks.append("Keyboard route switching preserves the original quoted text and visible scope without starting a review")

            home_submit(EVERY_SOURCE)
            destination("/full-review", EVERY_SOURCE)
            assert find("[data-criterion-instructions]").get_attribute("value") == EVERY_SOURCE
            assert find(".workflow-scope-card").is_displayed()
            alternatives("every_source")
            checks.append("Every-source input prefills the existing criterion form and retains the scope preview and both alternatives")
            no_review_started()
            assert generator.calls == 0
            checks.append("Both every-source arrivals leave criteria, review runs and generation untouched until explicit confirmation")

            driver.viewport(430, 932)
            driver.go(prefix + '/home')
            driver.wait_for_fit()
            field = find("#one-box-question")
            keyboard_to(field)
            assert js("return innerWidth") == 430
            assert js("const r=arguments[0].getBoundingClientRect();return r.left>=0&&r.right<=innerWidth", field)
            driver.screenshot('one-box-home-430.png')
            checks.append("At 430 CSS pixels, native Tab keeps the labeled box fully visible with its center unobscured and no horizontal overflow")

            home_submit(QUESTION, keyboard=True)
            conversation()
            wait.until(lambda _: js("return document.querySelector('.answer-claims')?.textContent.includes(arguments[0])", SOURCE_TEXT))
            assert generator.calls == 1
            assert not driver.all_css("[data-deeper-investigation]")
            checks.append("A supported generated answer has no deeper-investigation offer")
            conversations = bench.workspace.conversations(matter.matter_id)
            messages = tuple(message for conversation in conversations
                for message in bench.workspace.messages(matter.matter_id, conversation.conversation_id))
            assert [message.content for message in messages if message.role == "user"] == [QUESTION]
            checks.append("Native Tab and Enter submit a question through the existing cited-answer flow exactly once with unchanged text")
            driver.wait_for_fit()
            driver.screenshot('one-box-answer-430.png')
            checks.append("The 430-pixel answer fits the viewport and keeps the submitted question out of its URL")
            click(find(".citation-ref"))
            wait.until(lambda _: find("#support-pane").is_displayed() and SOURCE_TEXT in find("#support-pane").text)
            driver.wait_for_fit()
            checks.append("The generated answer citation opens the original supporting passage")

            driver.go(f'/matters/{empty.slug}/home')
            assert not find("#one-box-question").is_enabled()
            assert not find("[data-one-box-form] button[type=submit]").is_enabled()
            described = find("#one-box-question").get_attribute("aria-describedby").split()
            assert any(driver.by_id(identifier).is_displayed()
                and driver.by_id(identifier).text.strip() for identifier in described)
            checks.append("An empty matter disables the box and submit control with a visible associated readiness hint")

            # Retain the real research admission path and make its queued result
            # deterministic. No research generation is needed to check consent.
            bench.research.close()
            bench.research = None
            home_submit(UNSUPPORTED_QUESTION, keyboard=True)
            conversation()
            wait.until(lambda _: js("return !!document.querySelector('[data-deeper-investigation]')"))
            assert generator.calls == 2
            # Completion reloads the one-box conversation. The offer may be
            # visible in the retiring document, so re-find the answer on stale
            # reads while still requiring the same unsupported-answer text.
            wait.until(EC.text_to_be_present_in_element(
                (By.CSS_SELECTOR, ".answer-not-supported"), "I could not find enough support"))
            assert bench.workspace.research_jobs(matter.matter_id, ACTOR) == ()
            unsupported_url = driver.current_url
            conversation_id = parse_qs(urlsplit(unsupported_url).query)["conversation"][0]
            messages = bench.workspace.messages(matter.matter_id, conversation_id)
            assert any(message.role == "user" and message.content == UNSUPPORTED_QUESTION for message in messages)
            assert any(message.role == "assistant" and message.payload.get("kind") == "not-supported" for message in messages)
            refresh_page(driver, wait)
            wait.until(lambda _: js("return !!document.querySelector('[data-deeper-investigation]')"))
            offers = driver.all_css("[data-deeper-investigation]")
            assert len(offers) == 1
            offer = offers[0]
            assert urlsplit(offer.get_attribute("action")).path == prefix + "/ask"
            assert offer.get_attribute("method").lower() == "post"
            assert offer.find_element(By.CSS_SELECTOR, 'input[name="csrf_token"]').get_attribute("value")
            assert offer.find_element(By.CSS_SELECTOR, 'input[name="question"]').get_attribute("value") == UNSUPPORTED_QUESTION
            assert offer.find_element(By.CSS_SELECTOR, 'input[name="conversation"]').get_attribute("value") == conversation_id
            assert offer.find_element(By.CSS_SELECTOR, '[name="review_task"]').get_attribute("value") == "research"
            assert bench.workspace.research_jobs(matter.matter_id, ACTOR) == ()
            assert generator.calls == 2
            checks.append("A generator-declined answer retains the same question in one CSRF-protected offer; displaying and refreshing it starts no investigation")
            button = offer.find_element(By.CSS_SELECTOR, 'button[type="submit"]')
            assert button.text == "Investigate this more deeply"
            keyboard_to(button)
            driver.wait_for_fit()
            driver.screenshot('deeper-investigation-offer-430.png')
            button.click()  # One native activation; no automatic or retried submit.
            wait.until(lambda _: len(bench.workspace.research_jobs(matter.matter_id, ACTOR)) == 1)
            wait.until(lambda _: js("return !!document.querySelector('.conversation-research-progress')"))
            [job] = bench.workspace.research_jobs(matter.matter_id, ACTOR)
            assert job.question == UNSUPPORTED_QUESTION and job.conversation_id == conversation_id
            assert job.state == "queued" and job.actor_id == ACTOR
            assert job.idempotency_key.startswith("research-request-")
            progress = find(".conversation-research-progress")
            assert progress.is_displayed() and job.job_id in progress.get_attribute("data-status-url")
            assert any(UNSUPPORTED_QUESTION in item.text for item in driver.all_css("#conversation-heading, .user-question"))
            refresh_page(driver, wait)
            wait.until(lambda _: js("return !!document.querySelector('.conversation-research-progress')"))
            assert len(bench.workspace.research_jobs(matter.matter_id, ACTOR)) == 1
            assert generator.calls == 2
            checks.append("At 430 pixels, one native offer click queues exactly one canonical research job with the unchanged question and conversation; refreshing never resubmits it")
            report["passed"] = True
            print(json.dumps(report))

if __name__ == "__main__":
    main()
