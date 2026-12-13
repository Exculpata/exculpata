#!/usr/bin/env python3
"""Generated email coverage through actual Chrome upload, review and export."""
from browser_acceptance.runtime import ACTOR, Browser, arguments, page_text, scratch
from case_intelligence.legacy_names import CURRENT_STEM
from email.message import EmailMessage
from urllib.parse import urlencode
from browser_acceptance.production import Library, foreign_matter, run_preview, work_product
from case_intelligence.extended_extract import EMAIL_COVERAGE_NOTICE
from case_intelligence.malware_scan import MalwareScanResult

class CleanScanner:
    def scan(self, _path):
        return MalwareScanResult("clean", "synthetic")

from tests.source_echo import EmailEcho as EvidenceEchoGenerator

def main():
    args = arguments()
    with scratch() as root:
        original = root / "generated.eml"
        message = EmailMessage()
        message["From"] = "sender@example.test"
        message["To"] = "reader@example.test"
        message["Subject"] = "Generated attachment review"
        message.set_content("ParentBodyCanary recorded the generated meeting at noon.")
        attached = EmailMessage()
        attached["Subject"] = "Generated attached email"
        attached.set_content("AttachmentOnlyCanary describes a different event.")
        message.add_attachment(attached, filename="forwarded.eml")
        message.add_attachment("TextAttachmentCanary", filename="notes.txt")
        message.add_attachment(b"OpaqueCanary", maintype="application", subtype="octet-stream", filename="Opaque document.bin")
        original_bytes = message.as_bytes()
        original.write_bytes(original_bytes)

        def review(driver: Browser, bench, matter, downloads, checked):
            wait, prefix = driver.wait, f"/matters/{matter.slug}"

            def rail_hidden():
                rail = driver.css("[data-matter-rail]")
                assert not rail.is_displayed()
                assert not driver.execute_script("return arguments[0].matches(':popover-open')", rail)

            go, click = driver.replace, driver.activate
            library = Library(driver, bench, matter)

            library.upload(original, "Synthetic email-coverage collection")
            click("[data-intake-receipt-open]")
            click('a[href*="/sources/"]')
            text = driver.body()
            assert "forwarded.eml" in text and "notes.txt" in text
            assert "Attachment contents were not processed or searched" in text
            # The reader keeps source coverage in its collapsed details panel.
            click("details.review-source-details > summary", False)
            wait.until(lambda d: d.css("details.review-source-details").get_attribute("open") is not None)
            wait.until(lambda d: "Updated just now" in d.css("[data-readiness-updated]").text)
            assert driver.css("details.review-source-details").text.count(EMAIL_COVERAGE_NOTICE) == 1
            store = bench.source_store(matter)
            document = next(iter(store.documents.values()))
            token = store.action_token(document)
            identity = document.document_id, document.version_id
            checked("Actual file selection, transfer and receipt open the attachment name/type inventory with explicit coverage")

            for width in (1440, 430):
                driver.set_window_size(width, 1000)
                if width < 901:
                    rail_hidden()
                notice = next((p for p in driver.all_css("details.review-source-details p")
                    if p.text == EMAIL_COVERAGE_NOTICE), None)
                assert notice is not None
                driver.execute_script('arguments[0].scrollIntoView({block:"start",behavior:"instant"});', notice)
                assert notice.is_displayed()
                assert driver.execute_script("return document.documentElement.scrollWidth <= innerWidth + 2")
                driver.screenshot(f'synthetic-email-coverage-{width}.png')
            driver.set_window_size(1440, 1000)
            click(".reader-pagination a")
            assert "ParentBodyCanary" in driver.css(".extracted-reader pre").text
            assert "AttachmentOnlyCanary" not in driver.css(".extracted-reader pre").text
            checked("Desktop and narrow review retain readable coverage and the exact parent-body passage")

            for canary in ("AttachmentOnlyCanary", "TextAttachmentCanary", "OpaqueCanary"):
                go(prefix + "/exact-search?" + urlencode({"q": canary}))
                assert not driver.all_css(".find-document")
                assert "No sources found" in driver.css(".find-empty").text
            for canary in ("AttachmentOnlyCanary", "OpaqueCanary"):
                go(prefix + "?" + urlencode({"q": canary}))
                assert not driver.all_css(".search-result")
                assert "No matching record found" in driver.css(".empty-result").text
                click("[data-conversation-coverage] > summary", False)
                hint = driver.css("[data-conversation-coverage]")
                assert hint.is_displayed() and EMAIL_COVERAGE_NOTICE in hint.text
            go(prefix + "?q=TextAttachmentCanary")
            leads = driver.all_css(".search-result")
            assert len(leads) == 1 and "Attachment: notes.txt" in leads[0].text
            assert "TextAttachmentCanary" in leads[0].text and "ParentBodyCanary" not in leads[0].text
            assert not driver.all_css(".search-result .open-support-link")
            click(".search-result .open-original-link")
            assert "attachment=notes.txt" in driver.current_url and "TextAttachmentCanary" in driver.body()
            checked("A separately searchable text attachment opens its own part without citing the parent body")
            go(prefix + "?" + urlencode({"q": "ParentBodyCanary"}))
            click(".open-support-link", False)
            wait.until(lambda d: "ParentBodyCanary" in d.css("[data-support-pane], #support-pane").text)
            click(".support-save-button")
            wait.until(lambda d: "/notebook" in d.current_url)
            assert len(bench.workspace.all_notebook_items(matter.matter_id, ACTOR)) == 1
            checked("Unprocessed attachments stay out of results and parent search saves its exact support to a case note")

            go(prefix)
            driver.by_id("matter-question").send_keys("What does ParentBodyCanary record?")
            conversation = bench.workspace.get_conversation(matter.matter_id)
            click(".ask-button", False)
            wait.until(lambda _: len(bench.workspace.messages(matter.matter_id, conversation.conversation_id)) == 2)
            # Each answer keeps its caveats in one collapsed "About this answer" panel.
            open_about = "document.querySelectorAll('[data-answer-about]').forEach(e => { e.open = true; })"
            wait.until(lambda d: d.execute_script(open_about + "; return true")
                and "Source coverage when this answer was created" in page_text(driver))
            answer = bench.workspace.messages(matter.matter_id, conversation.conversation_id)[-1]
            assert answer.payload["source_coverage"]["notice"] == EMAIL_COVERAGE_NOTICE
            go(prefix + "?" + urlencode({"conversation": conversation.conversation_id}))
            driver.execute_script(open_about)
            assert EMAIL_COVERAGE_NOTICE in driver.body()
            click(".answer-actions > summary", False)
            click('a[href*="/messages/"][href*="/export"][href*="markdown"]', False)
            markdown = wait.until(lambda _: next(downloads.glob("*.md"), None))
            assert EMAIL_COVERAGE_NOTICE in markdown.read_text()
            checked("Normal question submission, saved answer reload and answer download retain the attachment coverage snapshot")

            go(prefix + "?" + urlencode({"conversation": conversation.conversation_id}))
            driver.by_id("matter-question").send_keys("Investigate what ParentBodyCanary recorded.")
            click(".composer-notebook-context > summary", False)
            click(".investigate-button", False)
            wait.until(lambda _: bench.workspace.research_jobs(matter.matter_id, ACTOR))
            research_id = bench.workspace.research_jobs(matter.matter_id, ACTOR)[0].job_id
            wait.until(lambda _: bench.workspace.research_job(matter.matter_id, ACTOR, research_id).state == "succeeded")
            go(prefix + "/research?" + urlencode({"job": research_id}))
            # The generated-text caution comes first; select the coverage caution itself.
            caution = next((element for element in driver.all_css(".research-result .workflow-caution")
                if EMAIL_COVERAGE_NOTICE in element.text), None)
            assert caution is not None
            assert "did not check every source" in caution.text
            for width in (1440, 430):
                driver.set_window_size(width, 1000)
                if width < 901:
                    rail_hidden()
                driver.centered(caution)
                assert caution.is_displayed()
                assert driver.execute_script("return document.documentElement.scrollWidth <= innerWidth + 2")
                driver.screenshot(f'synthetic-email-investigation-{width}.png')
            driver.set_window_size(1440, 1000)
            click(".workflow-completion-bar details:has(a[data-download]) summary", False)
            before_research = set(downloads.glob("*.md"))
            click(f'.workflow-completion-bar a[href="{prefix}/research/{research_id}/export?format=markdown"]', False)
            research_file = wait.until(lambda _: next(iter(set(downloads.glob("*.md")) - before_research), None))
            assert EMAIL_COVERAGE_NOTICE in research_file.read_text()
            assert "did not check every source" in research_file.read_text()
            checked("Normal investigation retains attachment coverage beside its focused-search caution on desktop/narrow results and the downloaded evidence ledger")

            go(prefix + "?" + urlencode({"conversation": conversation.conversation_id}))
            main_window = driver.current_window_handle
            driver.execute_script(f"window.emailMixedCoverage = false; window.addEventListener('{CURRENT_STEM}:readiness', event => {{ if (event.detail.attention_count === 1) window.emailMixedCoverage = true; }});")
            damaged = root / "damaged.pdf"
            damaged.write_bytes(b"%PDF-1.4\nGenerated damaged document.\n%%EOF\n")
            driver.switch_to.new_window("tab")
            library.upload(damaged, "Synthetic email-coverage collection", attention=True)
            driver.close()
            driver.switch_to.window(main_window)
            wait.until(lambda d: d.execute_script("return window.emailMixedCoverage === true"))
            click("[data-conversation-coverage] > summary", False)
            href = driver.css("[data-conversation-coverage] a").get_attribute("href")
            assert "status=attention" not in href and "view=list" in href
            click("[data-conversation-coverage] a")
            library_text = driver.body()
            assert "generated.eml" in library_text and "damaged.pdf" in library_text
            click(f'a[href^="{prefix}/sources/{token}?browse="]')
            assert "forwarded.eml" in driver.body()
            assistant_href = driver.css("[data-assistant-coverage-action]").get_attribute("href")
            assert "status=attention" not in assistant_href and "view=list" in assistant_href
            checked("After a second tab adds a failed source, live coverage links still open both the ready email and affected source, with exact email review reachable")

            foreign = foreign_matter(bench, "Generated foreign email canary", "generated-email-foreign-owner")
            go(f"/matters/{foreign.slug}/sources/{token}")
            assert "ParentBodyCanary" not in driver.body()
            assert (store.get(document.document_id).document_id, store.get(document.document_id).version_id) == identity
            checked("Foreign-matter source opening remains denied without changing the admitted source version")

            with work_product(driver, prefix, downloads) as archive:
                conversations = [name for name in archive.namelist() if name.startswith("conversations/") and name.endswith(".md")]
                assert conversations and any(EMAIL_COVERAGE_NOTICE in archive.read(name).decode() for name in conversations)
                investigations = [name for name in archive.namelist() if name.startswith("investigations/")]
                assert investigations and all(EMAIL_COVERAGE_NOTICE in archive.read(name).decode() for name in investigations)
                assert not any(name.endswith(".eml") for name in archive.namelist())

        run_preview(args, root, "Generated email attachment review", review,
                    {original: original_bytes},
                    "Final bundle includes saved coverage; owner closure removes temporary matter state and preserves the external email",
                    generator=EvidenceEchoGenerator(), malware_scanner=CleanScanner(), malware_scan_mode="extended")

if __name__ == "__main__":
    main()
