#!/usr/bin/env python3
"""Exercise the local matter workspace with long synthetic records and conflicting accounts."""

from __future__ import annotations

from case_intelligence.legacy_names import LEGACY_STEM

from browser_navigation import navigate_to

import argparse
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlsplit

import uvicorn
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.actions.wheel_input import ScrollOrigin
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import Select, WebDriverWait

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from case_intelligence.generation import UnavailableGenerator
from case_intelligence.managed_storage import StoragePolicy
from case_intelligence.pilot_uploads import TEXT_LINES_PER_CHUNK
from case_intelligence.workbench import create_workbench_app

ACTOR = "development-taylor-morgan"
SOURCE_NAME = "Synthetic source — North Annex receiving notes with a deliberately long recognizable filename.txt"
SOURCE_TEXT = "The blue crate arrived at the North Annex at 09:15."


def prepare_output(output: Path) -> None:
    """Accept the runner's new empty directory, never overwrite older evidence."""
    if output.is_symlink() or (output.exists() and (not output.is_dir() or any(output.iterdir()))):
        raise ValueError("Choose a fresh or empty output directory; existing results were preserved.")
    output.mkdir(parents=True, exist_ok=True)


def failure_evidence(output: Path, driver, report: dict, error: Exception) -> None:
    report.update(passed=False, error={"type": type(error).__name__, "message": str(error)[:2000]})
    if driver is not None:
        try:
            driver.save_screenshot(str(output / "failure.png"))
        except Exception as capture_error:
            report["screenshot_error"] = type(capture_error).__name__
    (output / "receipt.json").write_text(json.dumps(report, indent=2) + "\n")



def seed(bench):
    for index in range(36):
        bench.create_matter(f"Synthetic workspace {index:02}", "Invented layout acceptance", ACTOR)
    matter = bench.create_matter("Synthetic long review", "Invented records for layout acceptance", ACTOR)
    document, _ = bench.source_store(matter).store_stream(SOURCE_NAME, "text/plain",
        io.BytesIO((SOURCE_TEXT + "\n" * TEXT_LINES_PER_CHUNK + "A second entry was signed at 11:20.").encode()))
    bench.source_store(matter).store_stream(
        "Synthetic gate log.txt", "text/plain", io.BytesIO(SOURCE_TEXT.replace("09:15", "10:15").encode())
    )
    for index in range(32):
        bench.workspace.create_notebook_item(matter.matter_id, ACTOR, item_type="note", status="needs_review",
            title=f"Synthetic observation {index:02}", body="The invented reviewer is checking the blue crate against the source record. " * 18)
    for index in range(28):
        conversation = bench.workspace.create_conversation(matter.matter_id, f"Synthetic conversation {index:02}", actor_id=ACTOR)
    for index in range(16):
        bench.workspace.append_message(matter.matter_id, conversation.conversation_id, "user", f"What does synthetic passage {index + 1} say?")
        bench.workspace.append_message(matter.matter_id, conversation.conversation_id, "assistant",
            "This invented response exercises a long review page. " * 6)
    candidate = bench._candidate(matter, document, document.parsed_units()[0], 1)
    return f"/matters/{matter.slug}", conversation.conversation_id, bench._support_token(candidate)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--chrome-binary", type=Path, required=True)
    parser.add_argument("--chromedriver", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    prepare_output(args.output)
    from synthetic_browser_environment import isolate_environment
    isolate_environment()
    checks, alignment, conversation_layouts, measurements, viewports = [], {}, {}, {}, []
    receipt = {"passed": False, "synthetic_only": True,
        "provenance": "temporary synthetic records; no model or live storage",
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "working_tree_clean": not bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip()),
        "checks": checks, "left_edges": alignment, "conversation_layouts": conversation_layouts,
        "measurements": measurements, "viewports": viewports,
        "unrun_checks": ["native browser zoom", "OS text scaling", "WebKit", "physical mobile", "screen reader", "authenticated sign-out"]}

    with tempfile.TemporaryDirectory(prefix=f"{LEGACY_STEM}-layout-") as temporary:
        app = create_workbench_app(Path(temporary).resolve() / "runtime", auth_mode="test",
            generator=UnavailableGenerator(), learned_retrieval=False, background_ingestion=False,
            storage_policy=StoragePolicy(reserve_bytes=0))
        prefix, conversation, support = seed(app.state.workbench)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        options = Options()
        options.binary_location = str(args.chrome_binary)
        # Match the existing disposable journeys on hosted Linux runners.
        if sys.platform == "linux":
            options.add_argument("--no-sandbox")
        for flag in ("--headless=new", "--disable-dev-shm-usage", "--window-size=1440,900"):
            options.add_argument(flag)
        driver = None
        try:
            driver = webdriver.Chrome(service=Service(str(args.chromedriver)), options=options)
            wait = WebDriverWait(driver, 15)
            receipt["browser"] = {"name": driver.capabilities["browserName"], "version": driver.capabilities["browserVersion"]}
            wait.until(lambda _: server.started)
            find = lambda selector: driver.find_element(By.CSS_SELECTOR, selector)
            js = driver.execute_script
            rect = lambda element: js("return arguments[0].getBoundingClientRect().toJSON()", element)
            scroll = lambda element: js("return arguments[0].scrollTop", element)

            def viewport(width, height):
                if f"{width}x{height}" not in viewports:
                    viewports.append(f"{width}x{height}")
                driver.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
                    "width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})

            def go(suffix):
                navigate_to(driver, base + prefix + suffix, diagnostics=args.output)
                wait.until(lambda _: js("return document.fonts.status === 'loaded'"))
                no_page_overflow()

            def screenshot(name):
                driver.save_screenshot(str(args.output / f"{name}.png"))

            def elements(selector):
                return driver.find_elements(By.CSS_SELECTOR, selector)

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
                wait.until(lambda _: rail.is_displayed())
                matters = elements("[data-matter-item]")
                assert len(matters) == 37
                measurements[f"matters_{width}x{height}"] = scroll_panel(rail, matters[-1])
                reachable(find("#matter-filter"))
                find("#matter-filter").send_keys("Synthetic workspace 28")
                assert [e.get_attribute("title") for e in matters if e.is_displayed()] == ["Synthetic workspace 28"]
                screenshot(f"matter-filter-{width}x{height}")
                find("#matter-filter").send_keys(Keys.TAB)
                driver.switch_to.active_element.send_keys(Keys.ESCAPE)
                wait.until(lambda _: not rail.is_displayed())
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
            question = find("#matter-question")
            question.clear()
            question.send_keys(draft)
            links = elements(".search-result .open-support-link")
            assert len(links) == 2
            opener = next(link for link in links if SOURCE_NAME in link.text)
            reachable(opener)
            opener.click()
            pane = ".evidence-pane[data-token]"
            def original_passage(_):
                return js("return document.querySelector(arguments[0])?.innerText.includes(arguments[1])", pane, SOURCE_TEXT)

            wait.until(original_passage)
            assert question.get_property("value") == draft
            screenshot("source-beside-conversation")
            checks.append("Search opens a verified passage beside the same conversation and unsent question")
            find("[data-compare]").click()
            picker = Select(find('select[aria-label="Choose a second passage"]'))
            picker.select_by_index(1)
            wait.until(lambda _: len(elements(pane)) == 2)
            original, second = elements(pane)
            assert "09:15" in original.text and "10:15" in second.text
            assert fits(original)["right"] <= fits(second)["left"] + 1
            screenshot("conflicting-accounts")
            checks.append("Comparison places conflicting arrival times side by side")
            find("[data-compare]").click()
            find("[data-compare]").click()
            picker.select_by_visible_text("Next section")
            wait.until(lambda _: len(elements(pane)) == 2)
            original, second = elements(pane)
            assert "09:15" in original.text and "11:20" in second.text
            second.find_element(By.CSS_SELECTOR, '[aria-label="Previous section"]').click()
            wait.until(lambda _: len(elements(pane)) == 2 and "09:15" in elements(pane)[1].text)
            assert elements(pane)[0] == original
            checks.append("Comparing adjacent sections retains the original while paging through the second")
            pin = original.find_element(By.CSS_SELECTOR, "[data-pin] button")
            reachable(pin)
            pin.click()
            wait.until(lambda _: "Pinned to Case File" in pin.text)
            driver.switch_to.active_element.send_keys(Keys.ESCAPE)
            wait.until(lambda _: not find("[data-evidence-root]").is_displayed())
            assert driver.switch_to.active_element == opener
            assert question.get_property("value") == draft
            checks.append("Pin saves in place and Escape restores focus and the original draft without a reload")

            go(review + f"&support={support}#support-pane")
            wait.until(original_passage)
            for width in (900, 820, 761, 390, 320):
                viewport(width, 740)
                wait.until(lambda _: js("return document.documentElement.scrollWidth <= innerWidth + 1"))
                reachable(find("[data-close-evidence]"))
                reachable(find(f"{pane} [data-pin] button"))
                screenshot(f"deep-linked-source-{width}")
            checks.append("A direct citation survives live resizes across the drawer breakpoint with reachable pin and close")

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
                    wait.until(lambda _: urlsplit(driver.current_url).path == destination.path)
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
                wait.until(lambda _: urlsplit(driver.current_url).path == urlsplit(destination).path)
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
                        for current, previous in zip(geometry, previous_suggestion_geometry)))
                previous_suggestion_geometry = geometry
                return (settled and result["focused"] and result["unobscured"]
                    and result["top"] >= result["topbar_bottom"] - 1
                    and result["bottom"] <= result["viewport_height"] + 1)

            wait.until(suggestion_ready)
            fits(suggestion)
            suggestion.click()
            wait.until(lambda _: driver.find_elements(By.CSS_SELECTOR, ".notebook-item.status-suggested .notebook-provenance a"))
            candidate = next(item for item in driver.find_elements(By.CSS_SELECTOR, ".notebook-item.status-suggested") if "North Annex" in item.text)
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
            (args.output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
            print(json.dumps(receipt))
        except Exception as exc:
            failure_evidence(args.output, driver, receipt, exc)
            raise
        finally:
            if driver is not None:
                driver.quit()
            server.should_exit = True
            thread.join(10)


if __name__ == "__main__":
    main()
