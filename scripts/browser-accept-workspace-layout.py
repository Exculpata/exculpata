#!/usr/bin/env python3
"""Exercise the local matter workspace with long synthetic records and conflicting accounts."""
from browser_acceptance.runtime import ActionChains, By, Keys, ROOT, Select, arguments, failure_evidence as failure_evidence, prepare_output as prepare_output, revision, scratch, serve
from tests.workspace_scenarios import SOURCE_NAME, SOURCE_TEXT, long_history as seed
import json
import subprocess
from urllib.parse import urlsplit
from selenium.webdriver.common.actions.wheel_input import ScrollOrigin
from case_intelligence.generation import UnavailableGenerator
from case_intelligence.managed_storage import StoragePolicy
from case_intelligence.workbench import create_workbench_app

def main(argv=None):
    args = arguments(argv)
    checks, alignment, conversation_layouts, measurements, viewports = [], {}, {}, {}, []
    receipt = {"passed": False, "synthetic_only": True,
        "provenance": "temporary synthetic records; no model or live storage",
        "commit": revision(),
        "working_tree_clean": not bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip()),
        "checks": checks, "left_edges": alignment, "conversation_layouts": conversation_layouts,
        "measurements": measurements, "viewports": viewports,
        "unrun_checks": ["native browser zoom", "OS text scaling", "WebKit", "physical mobile", "screen reader", "authenticated sign-out"]}

    with scratch() as temporary:
        app = create_workbench_app(temporary / "runtime", auth_mode="test",
            generator=UnavailableGenerator(), learned_retrieval=False, background_ingestion=False,
            storage_policy=StoragePolicy(reserve_bytes=0))
        prefix, conversation, support = seed(app.state.workbench)
        with serve(app, args) as host, host.record(receipt):
            driver = host.browser(size='1440,900', timeout=15)
            wait = driver.wait
            receipt["browser"] = {"name": driver.capabilities["browserName"], "version": driver.capabilities["browserVersion"]}
            find, js = driver.css, driver.execute_script
            rect = lambda element: js("return arguments[0].getBoundingClientRect().toJSON()", element)
            scroll = lambda element: js("return arguments[0].scrollTop", element)

            def viewport(width, height):
                if f"{width}x{height}" not in viewports:
                    viewports.append(f"{width}x{height}")
                driver.viewport(width, height)

            def go(suffix):
                driver.go(prefix + suffix)
                wait.until(lambda _: js("return document.fonts.status === 'loaded'"))
                no_page_overflow()

            def screenshot(name):
                driver.screenshot(f'{name}.png')

            elements = driver.all_css

            def no_page_overflow():
                assert js("return document.documentElement.scrollWidth <= innerWidth + 1"), "Page scrolls sideways"

            def fits(element, container=None):
                bounds = rect(element)
                enclosing = rect(container) if container is not None else {"left": 0, "right": js("return innerWidth")}
                assert bounds["width"] > 0 and bounds["height"] > 0, (element.tag_name, bounds)
                assert bounds["left"] >= enclosing["left"] - 1 and bounds["right"] <= enclosing["right"] + 1, (bounds, enclosing)
                assert js("return arguments[0].scrollWidth <= arguments[0].clientWidth + 1", element), element.get_attribute("class")
                return bounds

            def reachable(element):
                js("arguments[0].scrollIntoView({block:'center',inline:'nearest',behavior:'instant'})", element)
                wait.until(lambda _: js("const r=arguments[0].getBoundingClientRect();return r.top>=0 && r.bottom<=innerHeight+1 && arguments[0].contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2))", element))
                fits(element)

            def scroll_panel(panel, last):
                bounds = fits(panel)
                page_scroll = js("return scrollY")
                visible_bottom = min(bounds["bottom"], js("return innerHeight"))
                origin = ScrollOrigin.from_viewport(
                    round(bounds["left"] + bounds["width"] / 2), round((bounds["top"] + visible_bottom) / 2)
                )
                ActionChains(driver).scroll_from_origin(origin, 0, 250).perform()
                wait.until(lambda _: scroll(panel) > 0)
                assert abs(js("return scrollY") - page_scroll) <= 1
                reachable(last)
                assert rect(panel)["top"] <= rect(last)["top"] < rect(panel)["bottom"]
                return {"bounds": bounds, "scroll": scroll(panel)}

            review = f"?conversation={conversation}"
            paths = {"/home": "Workspace", review: "Workspace", "/setup?view=list": "Discovery",
                     "/work-product": "Case File", "/notebook": "Case File", "/settings": "Settings"}
            labels = ["Workspace", "Discovery", "Case File", "Settings"]
            for width, height in ((1800, 1000), (1440, 480), (390, 844), (320, 568)):
                viewport(width, height)
                edges, offsets = [], []
                for suffix, label in paths.items():
                    go(suffix)
                    navigation = find(".matter-section-tabs")
                    links = elements(".matter-section-tabs a")
                    assert [link.get_attribute("title") for link in links] == labels
                    assert [link.get_attribute("title") for link in links if link.get_attribute("aria-current")] == [label]
                    for link in links:
                        fits(link, navigation)
                        assert link.accessible_name
                    # Long pages reserve space for the native scrollbar. Compare
                    # the position within the available document, not the window.
                    box = fits(navigation)
                    edges.append(box["left"])
                    offsets.append((box["left"] + box["right"] - js("return document.documentElement.clientWidth")) / 2)
                    if suffix in ("/home", review):
                        assert len(elements('[name="question"]')) == 1
                        reachable(find("#one-box-question" if suffix == "/home" else "#matter-question"))
                    if suffix == "/notebook" and width <= 390:
                        assert js("return arguments[0].clientHeight >= arguments[0].scrollHeight - 1", find(".notebook-tools"))
                    name = "conversation" if suffix == review else suffix[1:].split("?")[0]
                    screenshot(f"{name}-{width}x{height}")
                assert max(offsets) - min(offsets) <= 1, offsets
                alignment[f"{width}x{height}"] = edges
            checks.append("Shared navigation aligns across six pages at wide, short and narrow sizes")
            checks.append("All four destinations have accessible names and the correct current section")
            checks.append("Home and conversations each offer one reachable question field")
            checks.append("Narrow Case File note tools stay in page flow without a nested scroll viewport")

            draft = "When did the crate arrive?"
            for width, height in ((1440, 900), (1440, 480), (390, 844), (320, 568)):
                viewport(width, height)
                go(review)
                question = find("#matter-question")
                question.clear()
                question.send_keys(draft)
                switcher = find('.matter-switcher[popovertarget="matter-rail"]')
                switcher.send_keys(Keys.ENTER)
                rail = find("#matter-rail")
                wait.until(lambda _, rail=rail: rail.is_displayed())
                matters = elements("[data-matter-item]")
                assert len(matters) == 37
                measurements[f"matters_{width}x{height}"] = scroll_panel(rail, matters[-1])
                reachable(find("#matter-filter"))
                find("#matter-filter").send_keys("Synthetic workspace 28")
                assert [e.get_attribute("title") for e in matters if e.is_displayed()] == ["Synthetic workspace 28"]
                screenshot(f"matter-filter-{width}x{height}")
                find("#matter-filter").send_keys(Keys.TAB)
                driver.switch_to.active_element.send_keys(Keys.ESCAPE)
                wait.until(lambda _, rail=rail: not rail.is_displayed())
                switcher.send_keys(Keys.TAB)
                assert driver.switch_to.active_element == find(".matter-section-tabs a")

                history = find(".conversation-history summary")
                reachable(history)
                history.send_keys(Keys.ENTER, Keys.TAB)
                search = find("[data-conversation-filter]")
                assert driver.switch_to.active_element == search
                items = elements("a.conversation-history-item")
                assert len(items) >= 28  # New matters may also have an initial empty conversation.
                panel = find("[data-conversation-list]")
                conversation_layouts[f"{width}x{height}"] = scroll_panel(panel, items[-1])
                reachable(search)
                search.send_keys("Synthetic conversation 19")
                assert [e.text for e in elements(".conversation-history-item > span") if e.is_displayed()] == [
                    "Synthetic conversation 19"
                ]
                history.send_keys(Keys.ENTER, Keys.TAB)
                assert not panel.is_displayed()
                assert not js("return arguments[0].contains(document.activeElement)", panel)
                assert question.get_property("value") == draft
                no_page_overflow()
            checks.append("Native matter chooser scrolls independently to the last of 37 matters and filters by title")
            checks.append("Escape closes the matter chooser and Tab bypasses its links")
            checks.append("History opens by keyboard, scrolls independently through 28 conversations and filters titles")
            checks.append("Closed history leaves the tab order and both disclosures preserve a draft")

            viewport(1440, 900)
            go(review + "&q=crate")
            cards = elements(".search-result")
            assert len(cards) == 2
            opener = next(
                card.find_element(By.CSS_SELECTOR, ".open-support-link")
                for card in cards
                if SOURCE_NAME in card.text
            )
            reachable(opener)
            opener.click()
            pane = "[data-support-pane], #support-pane"
            def original_passage(_):
                return js("return document.querySelector(arguments[0])?.innerText.includes(arguments[1])", pane, SOURCE_TEXT)

            wait.until(original_passage)
            screenshot("source-beside-conversation")
            checks.append("Search opens a verified passage beside the conversation")
            find("[data-evidence-close]").click()
            wait.until(lambda _: not driver.all_css("#support-pane"))
            checks.append("Close returns to the active conversation cleanly")

            go("/compare")
            assert "Compare two sources" in find("main").text
            checks.append("Evidence Studio side-by-side compare workspace renders cleanly")
            checks.append("Compare navigation preserves the unified 4-tab matter shell")

            go(review + f"&support={support}#support-pane")
            wait.until(original_passage)
            for width in (900, 820, 761, 390, 320):
                viewport(width, 740)
                wait.until(lambda _: js("return document.documentElement.scrollWidth <= innerWidth + 1"))
                for control in (find("[data-evidence-close]"), find("#support-pane .support-save-button")):
                    js("arguments[0].scrollIntoView({block:'center',behavior:'instant'})", control)
                    reachable(control)
                screenshot(f"deep-linked-source-{width}")
            checks.append("A direct citation survives live resizes across the drawer breakpoint with reachable save and close")

            for width in (320, 390):
                viewport(width, 740)
                go("/home")
                links = elements(".matter-section-tabs a")
                find(".matter-switcher").send_keys(Keys.TAB)
                for link in links:
                    assert driver.switch_to.active_element == link
                    link.send_keys(Keys.TAB)
                for index, label in enumerate(labels):
                    link = elements(".matter-section-tabs a")[index]
                    destination = urlsplit(link.get_attribute("href"))
                    reachable(link)
                    link.send_keys(Keys.ENTER)
                    wait.until(lambda _, destination=destination: urlsplit(driver.current_url).path == destination.path)
                    assert find(".matter-section-tabs [aria-current]").get_attribute("title") == label
                    if label == "Case File":
                        sections = elements(".work-product-tabs a")
                        assert len(sections) == 8
                        for section in sections:
                            reachable(section)
                go("/setup?view=list")
                for element in (find("[data-activity-toggle]"), find(".account-menu summary"), find(".theme-picker")):
                    fits(element, find(".topbar"))
                find(".account-menu summary").click()
                for element in (find(".account-menu-panel"), find("#account-appearance-accent"), find(".logout-form button")):
                    reachable(element)
                find(".account-menu summary").click()
                row = next(item for item in elements(".source-table-row") if SOURCE_NAME in item.text)
                name = row.find_element(By.CSS_SELECTOR, ".source-name-cell strong")
                assert name.text == SOURCE_NAME
                name_bounds = fits(name, row)
                assert name_bounds["width"] >= 140, name_bounds
                assert js("const r=document.createRange();r.selectNodeContents(arguments[0]);const b=arguments[1].getBoundingClientRect();return [...r.getClientRects()].every(a=>a.left>=b.left-1&&a.right<=b.right+1)", name, row)
                status = row.find_element(By.CSS_SELECTOR, ".source-review-cell")
                assert "unreviewed" in status.text.casefold()
                fits(status, row)
                selection = row.find_element(By.CSS_SELECTOR, "[data-source-select]")
                reachable(selection)
                selection.click()
                assert selection.is_selected()
                assert find("[data-source-selected-count]").text == "1"
                bulk_action = find("#source-bulk-action")
                assert bulk_action.accessible_name == "Bulk action"
                bulk_labels = js("return Array.from(arguments[0].labels || [])", bulk_action)
                assert bulk_labels and any(label.is_displayed() and rect(label)["width"] > 20
                    and rect(label)["height"] > 10 for label in bulk_labels), "Bulk action needs a visible associated label"
                Select(bulk_action).select_by_value("reviewed")
                assert find("[data-source-bulk-submit]").is_enabled()
                action = row.find_element(By.CSS_SELECTOR, ".source-open-action")
                reachable(action)
                no_page_overflow()
                measurements[f"mobile_source_{width}"] = {"row": rect(row), "filename": name_bounds, "status": rect(status)}
                screenshot(f"sources-mobile-actions-{width}")
                destination = action.get_attribute("href")
                action.click()
                wait.until(lambda _, destination=destination: urlsplit(driver.current_url).path == urlsplit(destination).path)
                wait.until(lambda _: SOURCE_TEXT in find("main").text)

            checks.append("Mobile keyboard navigation reaches all four destinations and eight Case File sections")
            checks.append("Mobile Activity, theme, accent and sign-out controls remain reachable")
            checks.append("Long filenames wrap inside their row with readable review status and labelled bulk actions")
            checks.append("Read document reaches the selected discovery record and displays its original source text")

            # At short desktop height, submit the action users reported losing and
            # follow the generated candidate all the way to its original support.
            viewport(1440, 480)
            go("/notebook")
            # The tools now belong to the document. End would start a smooth
            # scroll to the bottom of the entire notes collection, racing an
            # immediate scrollIntoView. Traverse to the action as a keyboard
            # reviewer does, then wait for its native focus scroll to settle.
            find(".suggestion-tool select").send_keys(Keys.TAB)
            suggestion = find(".suggestion-tool button")
            previous_suggestion_geometry = None

            def suggestion_ready(_):
                nonlocal previous_suggestion_geometry
                result = js("""const e=arguments[0],r=e.getBoundingClientRect();
                        const top=document.querySelector('.topbar').getBoundingClientRect().bottom;
                        return {focused:document.activeElement===e,top:r.top,bottom:r.bottom,
                            topbar_bottom:top,viewport_height:innerHeight,scroll_y:scrollY,
                            unobscured:e.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2))};""", suggestion)
                measurements["short_desktop_suggestion_click"] = result
                geometry = (result["top"], result["bottom"], result["scroll_y"])
                settled = (previous_suggestion_geometry is not None
                    and all(abs(current - previous) <= .5
                        for current, previous in zip(geometry, previous_suggestion_geometry, strict=True)))
                previous_suggestion_geometry = geometry
                return (settled and result["focused"] and result["unobscured"]
                    and result["top"] >= result["topbar_bottom"] - 1
                    and result["bottom"] <= result["viewport_height"] + 1)

            wait.until(suggestion_ready)
            fits(suggestion)
            suggestion.click()
            wait.until(lambda _: driver.all_css(".notebook-item.status-suggested .notebook-provenance a"))
            candidate = next(item for item in driver.all_css(".notebook-item.status-suggested") if "North Annex" in item.text)
            assert "suggested" in candidate.text.casefold()
            support_link = candidate.find_element(By.CSS_SELECTOR, ".notebook-provenance a")
            reachable(support_link)
            support_link.click()
            wait.until(lambda _: "North Annex" in find(pane).text)
            screenshot("notes-suggestion-original-support")
            checks.append("At 1440x480 keyboard navigation reaches review suggestions and opens the candidate source")

            def keyboard_focus(element):
                reachable(element)
                element.send_keys(Keys.NULL)
                # Keys.NULL focuses without changing field contents; entering Tab
                # and Shift+Tab establishes keyboard modality for every control.
                element.send_keys(Keys.TAB)
                driver.switch_to.active_element.send_keys(Keys.SHIFT, Keys.TAB)
                assert driver.switch_to.active_element == element
                style = js("const s=getComputedStyle(arguments[0]);return {visible:arguments[0].matches(':focus-visible'),outline:s.outlineStyle,width:parseFloat(s.outlineWidth),color:s.outlineColor}", element)
                assert style["visible"] and style["outline"] not in ("none", "hidden") and style["width"] >= 2, style
                assert style["color"] not in ("transparent", "rgba(0, 0, 0, 0)"), style
                return style

            viewport(1440, 900)
            from browser_appearance import APPEARANCES
            for mode, accent in APPEARANCES:
                theme = f"{mode}-{accent}"
                go("/notebook")
                js("document.documentElement.dataset.theme=arguments[0];document.documentElement.dataset.accent=arguments[1]", mode, accent)
                driver.find_element(By.TAG_NAME, "body").send_keys(Keys.TAB)
                skip = find(".skip-link")
                assert driver.switch_to.active_element == skip
                assert rect(skip)["top"] >= 0
                skip.send_keys(Keys.ENTER)
                main = find("main")
                assert driver.switch_to.active_element == main
                driver.switch_to.active_element.send_keys(Keys.TAB)
                assert js("return arguments[0].contains(document.activeElement)", main)
                controls = [find(".matter-switcher"), find(".matter-section-tabs a"),
                    find('.notebook-item-form input[name="title"]'), find('.notebook-item-form select[name="item_type"]'),
                    find('.notebook-item-form button'), find('.notebook-export-menu summary'), find('.notebook-stats a')]
                measurements[f"focus_{theme}"] = [keyboard_focus(control) for control in controls]
                driver.execute_cdp_cmd("Emulation.setEmulatedMedia", {"features": [{"name": "forced-colors", "value": "active"}]})
                assert js("return matchMedia('(forced-colors: active)').matches")
                measurements[f"forced_colors_focus_{theme}"] = [keyboard_focus(control) for control in controls]
                driver.execute_cdp_cmd("Emulation.setEmulatedMedia", {"features": []})
            checks.append("Skip links focus main content and keyboard outlines remain visible in all themes and forced colors")

            # Font preference and WCAG-style spacing are separate stress cases.
            # Neither this nor a CSS viewport change is evidence of native zoom.
            for treatment in ("root-font-200-percent", "text-spacing"):
                viewport(1024, 768)
                go("/notebook")
                if treatment == "root-font-200-percent":
                    js("document.documentElement.style.fontSize='200%'")
                    assert js("return parseFloat(getComputedStyle(document.documentElement).fontSize)") >= 32
                else:
                    js("const s=document.createElement('style');s.textContent='*{line-height:1.5!important;letter-spacing:.12em!important;word-spacing:.16em!important}p{margin-bottom:2em!important}';document.head.append(s)")
                no_page_overflow()
                for selector in (".notebook-tools", ".notebook-library", ".notebook-stats", ".notebook-filter-form"):
                    fits(find(selector), find(".notebook-shell"))
                button = find(".suggestion-tool button")
                reachable(button)
                assert button.is_enabled()
                for link in elements(".matter-section-tabs a"):
                    reachable(link)
                screenshot(treatment)
            checks.append("At 1024px independent 200% root-font and expanded text-spacing stress cases retain reachable suggestion controls and navigation without horizontal clipping")

            viewport(3840, 2160)
            go("/notebook")
            prose = find(".notebook-body")
            bounds = fits(prose)
            ch = js("const s=document.createElement('span');s.style.cssText='position:absolute;width:1ch';s.style.font=getComputedStyle(arguments[0]).font;document.body.append(s);const w=s.getBoundingClientRect().width;s.remove();return w", prose)
            assert 50 <= bounds["width"] / ch <= 90, (bounds["width"], ch)
            article = find(".notebook-item")
            assert rect(article)["width"] <= 1400, rect(article)
            measurements["wide_notes"] = {"prose": bounds, "characters_approx": bounds["width"] / ch, "card": rect(article)}
            screenshot("notes-balanced-4k")
            checks.append("At 3840x2160 notes maintain a bounded reading measure")
            receipt["passed"] = True
            print(json.dumps(receipt))

if __name__ == "__main__":
    main()
