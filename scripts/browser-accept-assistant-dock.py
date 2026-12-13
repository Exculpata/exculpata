#!/usr/bin/env python3
"""Check the assistant dock's Close control, page-aware suggestions and answer-passage actions with synthetic records."""
from browser_acceptance.runtime import ACTOR, By, Keys, arguments, revision, scratch, serve, synthetic_app
from tests.routing_scenarios import SOURCE_NAME, blue_crate as seed, seed_answer, SyntheticDrafts
from case_intelligence.legacy_names import LEGACY_STEM
import io
import json
from case_intelligence.managed_storage import StoragePolicy

def main(argv=None):
    args, checks = arguments(argv), []
    receipt = {"passed": False, "synthetic_only": True,
        "provenance": "temporary synthetic records; no model or live storage",
        "commit": revision(),
        "checks": checks,
        "unrun_checks": ["screen reader", "WebKit", "physical mobile", "submitted answers (no model)"]}

    with scratch() as temporary:
        app = synthetic_app(temporary / 'runtime', storage_policy=StoragePolicy(reserve_bytes=0), isolated=True)
        prefix, reader = seed(app.state.workbench)
        with serve(app, args) as host, host.record(receipt):
            base = host.base
            driver = host.browser(size='1440,900', timeout=15)
            wait = driver.wait
            receipt["browser"] = {"name": driver.capabilities["browserName"], "version": driver.capabilities["browserVersion"]}
            find, js = driver.css, driver.execute_script
            rect = lambda element: js("return arguments[0].getBoundingClientRect().toJSON()", element)

            def open_page(path):
                driver.go(path)
                wait.until(lambda _: js("return document.readyState") == "complete")
                # A remembered collapsed dock must not hide the controls under test.
                if "assistant-collapsed" in find("body").get_attribute("class"):
                    find("[data-assistant-expand]").click()
                    wait.until(lambda _: "assistant-collapsed" not in find("body").get_attribute("class"))

            def show_actions(kind):
                for summary in driver.all_css(f".assistant-thread .{kind}-actions:not([open]) > summary"):
                    js("arguments[0].scrollIntoView({block: 'center'}); arguments[0].focus()", summary)
                    summary.send_keys(Keys.ENTER)
                    wait.until(lambda _, el=summary: js("return Boolean(arguments[0].parentElement?.open)", el))

            def header_fits():
                dock, close = rect(find(".assistant-panel")), rect(find("[data-assistant-collapse]"))
                assert close["right"] <= dock["right"] + 1 and close["left"] >= dock["left"] - 1, (close, dock)

            def suggestions():
                heading = find("#assistant-suggestions-heading").text
                buttons = driver.all_css("[data-assistant-suggestion]")
                return heading, [button for button in buttons if button.is_displayed()]

            driver.viewport(1440, 900)
            open_page(reader)
            wait.until(lambda _: driver.all_css("[data-assistant-suggestion]"))
            heading, buttons = suggestions()
            assert heading == "Suggested for this source", heading
            assert [button.text for button in buttons] == [
                "Summarize this source", "Who and what appears here", "What dates appear here"]
            scope = lambda: js("const s=document.querySelector('select[name=source_set]');"
                                   "return s.selectedOptions[0] ? s.selectedOptions[0].textContent : ''")
            assert scope().startswith("All searchable sources"), scope()
            close = find("[data-assistant-collapse]")
            assert close.text.strip() == "Close" and "Close" in close.get_attribute("aria-label")
            driver.no_overflow()
            header_fits()
            driver.screenshot('dock-source-1440.png')
            checks.append("At 1440px with a source open, the dock offers three questions about that source and a visible Close control")

            js("document.activeElement && document.activeElement.blur(); window.scrollTo(0, 0)")
            find("body").send_keys(Keys.TAB)
            for _ in range(250):
                active = driver.switch_to.active_element
                if active.get_attribute("data-assistant-suggestion"):
                    break
                active.send_keys(Keys.TAB)
            else:
                raise AssertionError("No suggestion is reachable with Tab")
            question = active.get_attribute("data-assistant-suggestion")
            active.send_keys(Keys.ENTER)
            textarea = find("#assistant-question")
            wait.until(lambda _: textarea.get_attribute("value") == question)
            # The question was filled only after the next question was limited to this source.
            assert scope() == "Only · " + SOURCE_NAME, scope()
            assert "limited to this source" in find("[data-assistant-suggestion-status]").text
            wait.until(lambda _: driver.switch_to.active_element == textarea)
            assert not find("[data-assistant-status]").is_displayed(), "a suggestion submitted a question"
            assert app.state.workbench.workspace.latest_answer_job(
                app.state.workbench.matter(prefix.split("/")[2], ACTOR).matter_id,
                find("[data-assistant-dock]").get_attribute("data-conversation-id"), ACTOR) is None
            checks.append("Tab reaches a suggestion; Enter limits the next question to this source, then fills and focuses the question box without creating an answer request")

            close = find("[data-assistant-collapse]")
            js("arguments[0].focus()", close)
            close.send_keys(Keys.ENTER)
            wait.until(lambda _: "assistant-collapsed" in find("body").get_attribute("class"))
            expand = find("[data-assistant-expand]")
            wait.until(lambda _: driver.switch_to.active_element == expand)
            expand.send_keys(Keys.ENTER)
            wait.until(lambda _: "assistant-collapsed" not in find("body").get_attribute("class"))
            wait.until(lambda _: driver.switch_to.active_element == find("#assistant-question"))
            assert find("#assistant-question").get_attribute("value") == question
            checks.append("Close and reopen work from the keyboard, move focus to the reopen tab and back to the kept question")

            find("[data-assistant-new-chat]").click()
            wait.until(lambda _: driver.all_css(".assistant-draft-empty [data-assistant-suggestion]"))
            draft = find(".assistant-draft-empty")
            assert draft.find_element(By.CSS_SELECTOR, ".assistant-suggestions-heading").text == "Suggested for this source"
            assert scope().startswith("All searchable sources"), scope()
            # A slow scope response must hold the composer: nothing can be sent or typed meanwhile.
            js("const original = window.fetch; window.fetch = (url, init) => /\\/sources\\/[^/]+\\/ask/.test(String(url))"
                   " ? new Promise((resolve) => setTimeout(resolve, 1500)).then(() => original(url, init)) : original(url, init);")
            find("#assistant-question").send_keys("Synthetic unsent draft")
            draft.find_elements(By.CSS_SELECTOR, "[data-assistant-suggestion]")[2].click()
            composer = js("const t=document.querySelector('#assistant-question'), b=t.form.querySelector('button[type=submit]');"
                              "return [t.disabled, b.disabled, t.value, document.querySelector('.assistant-draft-empty .assistant-suggestions').getAttribute('aria-busy')]")
            assert composer == [True, True, "Synthetic unsent draft", "true"], composer
            # A readiness update and a forced submission while pending must not reopen or send.
            held = ("const t=document.querySelector('#assistant-question'), b=t.form.querySelector('button[type=submit]');"
                        "return [t.disabled, b.disabled, t.value]")
            js(f"window.dispatchEvent(new CustomEvent('{LEGACY_STEM}:readiness', {{detail: {{can_query: true, state: 'ready',"
                   " searchable_count: 1, total_count: 1}}))")
            assert js(held) == [True, True, "Synthetic unsent draft"], js(held)
            js("document.querySelector('#assistant-question').form.requestSubmit()")
            assert js(held) == [True, True, "Synthetic unsent draft"], js(held)
            wait.until(lambda _: find("#assistant-question").get_attribute("value")
                       == "Which dates appear in this source, and what happened on each?")
            assert scope() == "Only · " + SOURCE_NAME, scope()
            assert js("const t=document.querySelector('#assistant-question');"
                          "return !t.disabled && !t.form.querySelector('button[type=submit]').disabled")
            assert not app.state.workbench.workspace.answer_jobs_for_actor(ACTOR), "a question was sent while scope was pending"
            ids = js("return [...document.querySelectorAll('[id]')].map(e => e.id)")
            assert len(ids) == len(set(ids)), "duplicate ids after drafting a new chat"
            checks.append("New chat offers the same source suggestions; while a slow scope response is pending the question box, Send and suggestions are held, then the box is filled with the scope applied")

            open_page(prefix + "/notebook")
            wait.until(lambda _: driver.all_css("[data-assistant-suggestion]"))
            heading, buttons = suggestions()
            assert heading == "Suggested questions" and [button.text for button in buttons] == [
                "Summarize the records", "Find people and organizations", "Review dates and events"]
            buttons[0].click()
            wait.until(lambda _: find("#assistant-question").get_attribute("value") == "Summarize the records in this matter.")
            assert scope().startswith("All searchable sources"), scope()
            checks.append("Pages without an open source keep the general suggestions, which fill the box without changing scope")

            for width, height in ((390, 844), (320, 640)):
                driver.viewport(width, height)
                open_page(reader)
                wait.until(lambda _: driver.all_css("[data-assistant-suggestion]"))
                driver.no_overflow()
                header_fits()
                for button in suggestions()[1]:
                    box = rect(button)
                    assert box["right"] <= width + 1, (width, box)
                driver.screenshot(f'dock-source-{width}.png')
            checks.append("At 390px and 320px the dock, its Close control and source suggestions fit without sideways scrolling")

            seed_answer(app.state.workbench, prefix)
            driver.viewport(1440, 900)
            open_page(reader)
            show_actions("claim")
            suggest = wait.until(lambda _: driver.css("[data-assistant-suggest-passage] button"))
            assert suggest.text.strip() == "Suggest people, things and dates from this passage", suggest.text
            form = find("[data-assistant-suggest-passage]")
            inbox = form.find_element(By.CSS_SELECTOR, "[data-suggest-inbox]")
            timeline = form.find_element(By.CSS_SELECTOR, "[data-suggest-timeline]")
            assert not inbox.is_displayed() and not timeline.is_displayed()
            matter = app.state.workbench.workspace.get_matter(prefix.rsplit("/", 1)[1], ACTOR)
            service = app.state.workbench.entity_service(matter)
            identity_count = lambda: service.list(matter.matter_id, ACTOR)[1]
            status = form.find_element(By.CSS_SELECTOR, "[data-suggest-passage-status]")
            card = find("[data-suggest-preview-card]")
            js("arguments[0].focus()", suggest)
            suggest.send_keys(Keys.ENTER)
            wait.until(lambda _: card.is_displayed() and card.find_elements(By.CSS_SELECTOR, "li"))
            heading = card.find_element(By.CSS_SELECTOR, "h3")
            assert heading.text == "Suggestions from this passage" and js("return document.activeElement") == heading
            labels = [item.text for item in card.find_elements(By.CSS_SELECTOR, "li")]
            assert any(label.endswith(" · Date") for label in labels), labels
            assert "Nothing is added until you choose Add." in status.text, status.text
            assert card.find_element(By.CSS_SELECTOR, ".suggestion-preview-sources").text.startswith("From: " + SOURCE_NAME)
            assert card.find_element(By.XPATH, ".//button[starts-with(normalize-space(), 'Add ')]").text == f"Add {len(labels)} to suggestions"
            assert identity_count() == 0
            driver.screenshot('dock-suggest-preview-1440.png')
            dismiss = card.find_element(By.XPATH, ".//button[normalize-space()='Dismiss']")
            js("arguments[0].focus()", dismiss)
            dismiss.send_keys(Keys.ENTER)
            wait.until(lambda _: not card.is_displayed())
            assert js("return document.activeElement") == suggest and status.text == "Dismissed; nothing was added."
            assert identity_count() == 0
            checks.append("Suggest from an answer passage previews what it found and from which passages, from the keyboard; Dismiss adds nothing and returns focus")

            suggest.send_keys(Keys.ENTER)
            add = wait.until(lambda _: card.is_displayed() and card.find_element(By.XPATH, ".//button[starts-with(normalize-space(), 'Add ')]"))
            # A slow Add holds Dismiss and Suggest, so feedback never says nothing was added while it may succeed.
            js("const original = window.fetch; window.fetch = (url, init) => /\\/suggestions\\/claims\\/\\d+$/.test(String(url))"
                   " ? new Promise((resolve) => setTimeout(resolve, 1500)).then(() => original(url, init)) : original(url, init);")
            add.click()
            wait.until(lambda _: status.text == "Adding suggestions…")
            dismiss = card.find_element(By.XPATH, ".//button[normalize-space()='Dismiss']")
            assert dismiss.get_attribute("aria-disabled") == "true" and suggest.get_attribute("aria-disabled") == "true"
            dismiss.click()
            suggest.click()
            assert card.is_displayed() and status.text == "Adding suggestions…", status.text
            wait.until(lambda _: status.text.startswith("Added "))
            assert suggest.get_attribute("aria-disabled") is None
            assert "date" in status.text, status.text
            assert inbox.is_displayed() and timeline.is_displayed() and not card.is_displayed()
            assert identity_count() == len(labels)
            assert driver.current_url.startswith(base + reader), driver.current_url
            driver.no_overflow()
            driver.screenshot('dock-suggested-1440.png')
            js("arguments[0].focus()", suggest)
            suggest.send_keys(Keys.ENTER)
            wait.until(lambda _: status.text.startswith("No new people, things or dates"))
            assert not card.is_displayed() and not timeline.is_displayed() and inbox.is_displayed()
            checks.append("While a slow Add is pending, Dismiss and Suggest are held; Add then adds the previewed suggestions without leaving the reader, announces them, offers the inbox and timeline draft, and a repeat finds nothing new")

            inbox.click()
            wait.until(lambda _: driver.all_css("#suggestions .suggestion-from-answer"))
            assert all(tag.text == "From an answer" for tag in driver.all_css(".suggestion-from-answer"))
            open_page(prefix + "/chronology#found-dates-heading")
            assert "2026-03-05" in find(".found-dates").text
            checks.append("The inbox marks suggestions that came from an answer, and the timeline draft lists the found date")

            for width, height in ((390, 844), (320, 640)):
                driver.viewport(width, height)
                open_page(reader)
                show_actions("claim")
                form = wait.until(lambda _: driver.css("[data-assistant-suggest-passage]"))
                assert rect(form.find_element(By.CSS_SELECTOR, "button"))["right"] <= width + 1
                driver.no_overflow()
                driver.screenshot(f'dock-suggest-{width}.png')
            bench = app.state.workbench
            matter = bench.workspace.get_matter(prefix.rsplit("/", 1)[1], ACTOR)
            long_name = "Synthetic-" + "unbroken" * 24 + ".txt"
            long_document, _ = bench.source_store(matter).store_stream(
                long_name, "text/plain", io.BytesIO(b"witness: Morgan Example signed the second log on 2026-04-01."))
            seed_answer(bench, prefix, long_document)
            open_page(prefix + "/notebook")
            show_actions("claim")
            last_suggest = wait.until(lambda _: driver.all_css("[data-assistant-suggest-passage] button"))[-1]
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'})", last_suggest)
            last_suggest.click()
            open_card = wait.until(lambda _: next((card for card in driver.all_css("[data-suggest-preview-card]")
                                                   if card.is_displayed() and card.find_elements(By.CSS_SELECTOR, "li")), None))
            sources = open_card.find_element(By.CSS_SELECTOR, ".suggestion-preview-sources")
            assert long_name[:40] in sources.text.replace("\n", "")
            for element in (open_card, sources):
                box = rect(element)
                assert box["left"] >= -1 and box["right"] <= 321, box
            assert js("return arguments[0].scrollWidth <= arguments[0].clientWidth + 1", sources)
            driver.no_overflow()
            driver.screenshot('dock-suggest-preview-320.png')
            checks.append("At 390px and 320px the answer-passage Suggest control fits, and an open proposal naming a long unbroken filename wraps without sideways scrolling")

            # Draft questions: a proposal card that saves nothing until Save.
            # Rendering a draft rebuilds the card, so read it in the page, not through held elements:
            # the drafting request has settled, and the card shows the expected heading and a Save.
            draft_shown = lambda target, label: js(
                "const card = arguments[0]; return Boolean(!card.previousElementSibling?.hasAttribute('aria-busy')"
                    " && card.querySelector('h3')?.textContent.startsWith(arguments[1])"
                    " && [...card.querySelectorAll('button')].some((b) => b.textContent.trim() === 'Save to case notes'"
                    " && b.getAttribute('aria-disabled') !== 'true'));",
                target, label)
            bench = app.state.workbench
            bench.generator.client = SyntheticDrafts()
            # The journey added a second source above, so draft from Case notes, where the dock also opens.
            notes = prefix + "/notebook"
            matter = bench.workspace.get_matter(prefix.rsplit("/", 1)[1], ACTOR)
            saved_notes = lambda: len(bench.workspace.all_notebook_items(matter.matter_id, ACTOR))
            driver.viewport(1440, 900)
            open_page(notes)
            show_actions("answer")
            witness = wait.until(lambda _: driver.css('[data-assistant-draft-questions] button[value="witness"]'))
            js("arguments[0].focus()", witness)
            witness.send_keys(Keys.ENTER)
            card = find("[data-question-draft-card]")
            wait.until(lambda _: card.is_displayed() and card.find_elements(By.CSS_SELECTOR, ".question-draft-list li"))
            heading = card.find_element(By.CSS_SELECTOR, "h3")
            assert heading.text == "Questions for a witness · draft for review", heading.text
            assert js("return document.activeElement") == heading
            items = card.find_elements(By.CSS_SELECTOR, ".question-draft-list li")
            # The invented quotation failed the check and is not shown.
            assert len(items) == 2 and all("Sources: " in item.text for item in items), [item.text for item in items]
            assert "did not pass citation and text checks" in card.text
            assert saved_notes() == 0
            driver.no_overflow()
            driver.screenshot('dock-draft-1440.png')
            dismiss = card.find_element(By.XPATH, ".//button[normalize-space()='Dismiss']")
            js("arguments[0].focus()", dismiss)
            dismiss.send_keys(Keys.ENTER)
            wait.until(lambda _: not card.is_displayed())
            assert js("return document.activeElement") == witness
            assert find("[data-question-draft-status]").text == "Draft dismissed; nothing was saved."
            assert saved_notes() == 0
            checks.append("Draft questions works from the keyboard: the proposal card takes focus, shows only questions that pass the check with their sources, and Dismiss saves nothing and returns focus")

            find('[data-assistant-draft-questions] button[value="discovery"]').click()
            wait.until(lambda _: card.is_displayed() and card.find_elements(By.CSS_SELECTOR, ".question-draft-list li"))
            assert card.find_element(By.CSS_SELECTOR, "h3").text.startswith("Discovery requests")
            # A slow replacement draft holds the open card's Save and Dismiss, so no save is lost with the card.
            js("window.__originalFetch = window.fetch; window.fetch = (url, init) => /\\/questions$/.test(String(url))"
                   " ? new Promise((resolve) => setTimeout(resolve, 1500)).then(() => window.__originalFetch(url, init))"
                   " : window.__originalFetch(url, init);")
            find('[data-assistant-draft-questions] button[value="witness"]').click()
            wait.until(lambda _: find("[data-question-draft-status]").text.startswith("Drafting from the cited passages"))
            old_save = card.find_element(By.XPATH, ".//button[normalize-space()='Save to case notes']")
            assert old_save.get_attribute("aria-disabled") == "true"
            assert card.find_element(By.XPATH, ".//button[normalize-space()='Dismiss']").get_attribute("aria-disabled") == "true"
            old_save.click()
            assert saved_notes() == 0
            # Conversation navigation is held while the draft is pending, so New chat cannot discard it.
            assert js("return document.querySelector('[data-assistant-conversation-picker]')?.disabled ?? true")
            new_chat = driver.all_css("[data-assistant-new-chat]")
            assert new_chat and all(button.get_attribute("aria-disabled") == "true" for button in new_chat)
            js("arguments[0].click()", new_chat[0])
            assert js("return arguments[0].isConnected", card)
            wait.until(lambda _: draft_shown(card, "Questions for a witness"))
            assert saved_notes() == 0
            assert not js("return document.querySelector('[data-assistant-conversation-picker]')?.disabled ?? false")
            assert all(button.get_attribute("aria-disabled") is None for button in new_chat)
            js("window.fetch = window.__originalFetch;")
            # The second answer's card is open too, so two saves can overlap.
            second_form = driver.all_css("[data-assistant-draft-questions]")[1]
            second_card = driver.all_css("[data-question-draft-card]")[1]
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'})", second_form)
            second_form.find_element(By.CSS_SELECTOR, 'button[value="witness"]').click()
            wait.until(lambda _: second_card.is_displayed() and second_card.find_elements(By.CSS_SELECTOR, ".question-draft-list li"))
            # A slow Save holds Dismiss and the draft buttons until its result is known; the second
            # card's save is slower, so navigation stays held until both are known.
            js("const original = window.fetch; window.fetch = (url, init) => /\\/questions\\/save$/.test(String(url))"
                   " ? new Promise((resolve) => setTimeout(resolve, url === arguments[0] ? 4000 : 1500)).then(() => original(url, init))"
                   " : original(url, init);", second_card.find_element(By.CSS_SELECTOR, "form").get_attribute("action"))
            card.find_element(By.XPATH, ".//button[normalize-space()='Save to case notes']").click()
            wait.until(lambda _: "Saving…" in card.text)
            second_card.find_element(By.XPATH, ".//button[normalize-space()='Save to case notes']").click()
            wait.until(lambda _: "Saving…" in second_card.text)
            held_dismiss = card.find_element(By.XPATH, ".//button[normalize-space()='Dismiss']")
            assert held_dismiss.get_attribute("aria-disabled") == "true"
            # Conversation navigation is held too, so the dock is not replaced before the result shows.
            assert js("return document.querySelector('[data-assistant-conversation-picker]')?.disabled ?? true")
            new_chat = driver.all_css("[data-assistant-new-chat]")
            assert all(button.get_attribute("aria-disabled") == "true" for button in new_chat)
            held_dismiss.click()
            assert card.is_displayed() and saved_notes() == 0
            wait.until(lambda _: "Questions saved to case notes for review." in card.text)
            assert card.find_element(By.LINK_TEXT, "Open case notes").get_attribute("href").endswith(prefix + "/notebook")
            # The first save finished, but the second is still pending: navigation stays held.
            assert "Saving…" in second_card.text
            assert js("return document.querySelector('[data-assistant-conversation-picker]')?.disabled ?? true")
            assert all(button.get_attribute("aria-disabled") == "true" for button in new_chat)
            wait.until(lambda _: "Questions saved to case notes for review." in second_card.text)
            assert not js("return document.querySelector('[data-assistant-conversation-picker]')?.disabled ?? false")
            assert all(button.get_attribute("aria-disabled") is None for button in new_chat)
            assert saved_notes() == 2
            assert driver.current_url.startswith(base + notes), driver.current_url
            # A dock refresh (here through the dock's Cancel path, answered synthetically) that
            # arrives during a slow save waits for it, then keeps its result and link.
            js("""
                  const dock = document.querySelector('[data-assistant-dock]');
                  const status = dock.dataset.statusRoot + 'synthetic-job';
                  window.__delayQuestions = pattern => {
                    window.fetch = async (url, init) => {
                      if (url === status + '/cancel' && init.method === 'POST') {
                        return Response.json({state:'cancelled', status_url:status, message:'Request cancelled'});
                      }
                      if (pattern?.test(String(url))) await new Promise(resolve => setTimeout(resolve, 1500));
                      return window.__originalFetch(url, init);
                    };
                  };
                  window.__delayQuestions(new RegExp('/questions(/save)?$'));
                """)
            press_cancel = """
                  const dock = document.querySelector('[data-assistant-dock]');
                  const status = dock.dataset.statusRoot + 'synthetic-job';
                  window.__oldDock = dock;
                  dock.querySelector('[data-assistant-status]').dataset.statusUrl = status;
                  const button = document.createElement('button');
                  button.type = 'button';
                  button.dataset.assistantCancel = '';
                  button.dataset.actionUrl = status + '/cancel';
                  dock.append(button);
                  button.click();
                """
            find('[data-assistant-draft-questions] button[value="discovery"]').click()
            # The card still shows the saved witness draft until the slow replacement arrives.
            wait.until(lambda _: draft_shown(card, "Discovery requests"))
            card.find_element(By.XPATH, ".//button[normalize-space()='Save to case notes']").click()
            wait.until(lambda _: "Saving…" in card.text)
            js(press_cancel)
            assert js("return window.__oldDock.isConnected") and "Saving…" in card.text
            wait.until(lambda _: not js("return window.__oldDock.isConnected"))
            carried = find("[data-assistant-draft-questions] [data-question-draft-status]")
            assert "Questions saved to case notes for review." in carried.text, carried.text
            assert carried.find_element(By.LINK_TEXT, "Open case notes").get_attribute("href").endswith(prefix + "/notebook")
            assert saved_notes() == 3
            # And no save starts while a refresh is already in flight.
            find('[data-assistant-draft-questions] button[value="witness"]').click()
            card = find("[data-question-draft-card]")
            wait.until(lambda _: card.is_displayed()
                       and card.find_elements(By.XPATH, ".//button[normalize-space()='Save to case notes']"))
            js("const fragment = document.querySelector('[data-assistant-dock]').dataset.fragmentUrl;"
                   " const previous = window.fetch; window.fetch = (url, init) => String(url).includes(fragment)"
                   " ? new Promise((resolve) => setTimeout(resolve, 2000)).then(() => window.__originalFetch(url, init))"
                   " : previous(url, init);")
            js(press_cancel)
            card.find_element(By.XPATH, ".//button[normalize-space()='Save to case notes']").click()
            assert "The assistant is updating. Try Save again in a moment." in card.text, card.text
            wait.until(lambda _: not js("return window.__oldDock.isConnected"))
            assert saved_notes() == 3
            # The open, unsaved draft is carried into the refreshed dock for review.
            card = find("[data-question-draft-card]")
            wait.until(lambda _: draft_shown(card, "Questions for a witness"))
            draft_status = lambda: find("[data-assistant-draft-questions] [data-question-draft-status]").text
            assert draft_status() == "The chat updated; this draft is still open for review.", draft_status()
            # No draft starts while a refresh is in flight.
            js(press_cancel)
            find('[data-assistant-draft-questions] button[value="discovery"]').click()
            assert draft_status() == "The assistant is updating. Try drafting again in a moment.", draft_status()
            wait.until(lambda _: not js("return window.__oldDock.isConnected"))
            # A refresh that arrives while a slow draft is in flight waits for it, then carries it over.
            js("window.__delayQuestions(new RegExp('/questions$'))")
            find('[data-assistant-draft-questions] button[value="discovery"]').click()
            wait.until(lambda _: draft_status().startswith("Drafting from the cited passages"))
            js(press_cancel)
            assert js("return window.__oldDock.isConnected")
            wait.until(lambda _: not js("return window.__oldDock.isConnected"))
            card = find("[data-question-draft-card]")
            wait.until(lambda _: draft_shown(card, "Discovery requests"))
            assert draft_status() == "The chat updated; this draft is still open for review.", draft_status()
            # Saving the carried card works; this discovery draft was already saved above, so it adds nothing.
            card.find_element(By.XPATH, ".//button[normalize-space()='Save to case notes']").click()
            wait.until(lambda _: "Those questions were already saved to case notes." in card.text)
            assert saved_notes() == 3
            # An answer with an open draft that newer messages push out of the dock's recent
            # window is kept in the refreshed dock, so the draft is not lost.
            first_form = find("[data-assistant-draft-questions]")
            kept_action = first_form.get_attribute("action")
            first_form.find_element(By.CSS_SELECTOR, 'button[value="witness"]').click()
            card = first_form.find_element(By.XPATH, "following-sibling::*[1]")
            wait.until(lambda _: draft_shown(card, "Questions for a witness"))
            conversation = bench.workspace.get_conversation(matter.matter_id)
            for index in range(4):
                bench.workspace.append_message(matter.matter_id, conversation.conversation_id, "user", f"Synthetic follow-up {index}")
                bench.workspace.append_message(matter.matter_id, conversation.conversation_id, "assistant", f"Synthetic note {index}", {})
            js(press_cancel)
            wait.until(lambda _: not js("return window.__oldDock.isConnected"))
            forms = driver.all_css("[data-assistant-draft-questions]")
            assert [form.get_attribute("action") for form in forms] == [kept_action], [form.get_attribute("action") for form in forms]
            card = forms[0].find_element(By.XPATH, "following-sibling::*[1]")
            wait.until(lambda _: draft_shown(card, "Questions for a witness"))
            assert draft_status() == "The chat updated; this draft is still open for review.", draft_status()
            card.find_element(By.XPATH, ".//button[normalize-space()='Save to case notes']").click()
            wait.until(lambda _: "saved to case notes" in card.text)
            js("window.fetch = window.__originalFetch;")
            # Later checks reload the page; give them a recent answer again.
            seed_answer(bench, prefix)
            # Switching conversations never copies another conversation's answer or open draft.
            first_conversation = conversation.conversation_id
            other = bench.workspace.create_conversation(matter.matter_id, "Synthetic second chat")
            bench.workspace.append_message(matter.matter_id, other.conversation_id, "user", "Synthetic other question")
            js("window.__delayQuestions()")
            js(press_cancel)
            wait.until(lambda _: not js("return window.__oldDock.isConnected"))
            wait.until(lambda _: js("return [...document.querySelectorAll('[data-assistant-conversation-picker] option')]"
                                        ".some((option) => option.value === arguments[0])", other.conversation_id))
            forms = driver.all_css("[data-assistant-draft-questions]")
            show_actions("answer")
            forms[-1].find_element(By.CSS_SELECTOR, 'button[value="witness"]').click()
            card = forms[-1].find_element(By.XPATH, "following-sibling::*[1]")
            wait.until(lambda _: draft_shown(card, "Questions for a witness"))
            choose_conversation = ("window.__oldDock = document.querySelector('[data-assistant-dock]');"
                                       " const picker = document.querySelector('[data-assistant-conversation-picker]');"
                                       " picker.value = arguments[0]; picker.dispatchEvent(new Event('change', {bubbles: true}));")
            js(choose_conversation, other.conversation_id)
            wait.until(lambda _: not js("return window.__oldDock.isConnected"))
            assert js("return document.querySelector('[data-assistant-dock]').dataset.conversationId") == other.conversation_id
            assert driver.all_css("[data-assistant-draft-questions]") == []
            assert first_conversation not in js("return document.querySelector('[data-assistant-thread]').innerHTML")
            js(choose_conversation, first_conversation)
            wait.until(lambda _: not js("return window.__oldDock.isConnected"))
            assert js("return document.querySelector('[data-assistant-dock]').dataset.conversationId") == first_conversation
            js("window.fetch = window.__originalFetch;")
            checks.append("While a slow replacement draft is pending the open card's Save and Dismiss and conversation navigation are held, and while a slow Save is pending Dismiss, conversation navigation and dock refreshes wait until every overlapping save or draft is known, keeping each result and open draft, even one whose answer leaves the dock's recent messages, but never into another conversation; no save or draft starts during a refresh; each saved draft adds one Suggested case note without leaving the page and links to case notes")

            for width, height in ((390, 844), (320, 640)):
                driver.viewport(width, height)
                open_page(notes)
                wait.until(lambda _: js("return document.querySelector('[data-assistant-dock]')?.dataset.conversationId") == first_conversation)
                show_actions("answer")
                witness = wait.until(lambda _: next(
                    (button for button in driver.all_css('[data-assistant-draft-questions] button[value="witness"]')
                     if button.is_displayed()), None))
                driver.execute_script("arguments[0].scrollIntoView({block: 'center'})", witness)
                witness.click()
                card = find("[data-question-draft-card]")
                wait.until(lambda _, card=card: card.is_displayed() and card.find_elements(By.CSS_SELECTOR, ".question-draft-list li"))
                box = rect(card)
                assert box["left"] >= -1 and box["right"] <= width + 1, (width, box)
                driver.no_overflow()
                driver.screenshot(f'dock-draft-{width}.png')
            checks.append("At 390px and 320px the draft actions and proposal card fit without sideways scrolling")

            receipt["passed"] = True
            print(json.dumps(receipt))

if __name__ == "__main__":
    main()
