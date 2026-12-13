#!/usr/bin/env python3
"""Synthetic terminal full-text review to synthesis, recovery, and exports in Chrome.

The deterministic source-echo client exercises workflow plumbing and the real
grounding verifier. It is not a representative local-model quality evaluation.
"""
from browser_acceptance.runtime import ACTOR, By, Keys, arguments, downloads_in, record_into, scratch, serve, synthetic_app
from tests.review_scenarios import SUPPORT, COMPETING, LATE, UNSUPPORTED, MANUAL_NOTE, dispatch_review
from browser_navigation import evidence_passage, navigate_to, wait_for_replacement
from copy import deepcopy
import hashlib
import json
from urllib.parse import parse_qs, urlparse
import zipfile

from tests.source_echo import SynthesisEcho as SourceEcho

def main():
    args = arguments()
    output = args.output
    downloads = downloads_in(output)
    receipt = {"synthetic_only": True, "passed": False,
        "provenance": "Deterministic source echo; workflow validation, not model quality evaluation.",
        "checks": []}

    checked = record_into(receipt["checks"])

    with scratch() as root:
        generator = SourceEcho()
        app = synthetic_app(root / 'runtime', generator=generator)
        with serve(app, args) as host, host.record(receipt, html=True, tail=4500):
            base = host.base
            driver = host.browser(flags=('--disable-gpu',), strategy='none', downloads=downloads, timeout=45)
            wait = driver.wait

            def go(path):
                navigate_to(driver, base + path, diagnostics=args.output, readiness_timeout=45)

            def activate(selector, *, keyboard=False, navigation=True):
                element = driver.clickable(selector)
                driver.centered(element)
                if keyboard:
                    # Focus precedes a real Enter key event, never form.submit().
                    driver.execute_script("arguments[0].focus()", element)
                    assert driver.switch_to.active_element == element
                    element.send_keys(Keys.ENTER)
                else:
                    element.click()
                if navigation:
                    wait_for_replacement(driver, wait, element)

            def screenshot(name, width, target=None):
                driver.capture_layout(f'{name}-{width}', width, target, slack=2)

            def download(job_id, format_name, suffix):
                selector = f'a[href="{prefix}/research/{job_id}/export?format={format_name}"]'
                link = driver.css(selector)
                details = link.find_element(By.XPATH, "ancestor::details")
                if not details.get_attribute("open"):
                    summary = details.find_element(By.TAG_NAME, "summary")
                    driver.click(summary)
                before = set(downloads.glob("*" + suffix))
                activate(selector, navigation=False)
                return wait.until(lambda _: next((path for path in downloads.glob("*" + suffix)
                    if path not in before and path.stat().st_size > 0), None))

            go("/")
            bench = app.state.workbench
            matter, dispatch, criterion = dispatch_review(bench)
            prefix = f"/matters/{matter.slug}"
            go(prefix + f"/full-review?criterion={criterion.criterion_id}")
            activate('button[value="full_text"]')
            run_id = parse_qs(urlparse(driver.current_url).query)["run"][0]
            wait.until(lambda _: bench.workspace.review_run(matter.matter_id, ACTOR, run_id).state == "succeeded")
            review_path = prefix + f"/full-review?criterion={criterion.criterion_id}&run={run_id}"
            go(review_path)
            assert "Synthesize saved findings" in driver.body()
            screenshot("terminal-review", 1440, f'form[action$="/{run_id}/synthesize"]')
            screenshot("terminal-review", 390, f'form[action$="/{run_id}/synthesize"]')
            checked("Terminal full-text review offers one synthesis action after actual 24-unit review with separate gap outcomes")

            # Interrupt after two verified issue nodes and the next charged call
            # have been saved, before that call can return any model response.
            checkpoint, interrupted = bench.workspace.checkpoint_research_job, []

            def interrupt_once(job_id, result, *args, **kwargs):
                saved = checkpoint(job_id, result, *args, **kwargs)
                hierarchy = result.get("hierarchical_synthesis", {})
                if not interrupted and len(hierarchy.get("issue", [])) == 2 and hierarchy.get("requests_spent") == 3:
                    interrupted.append(deepcopy(hierarchy))
                    raise RuntimeError("Synthetic browser interruption after saved issue work")
                return saved

            bench.workspace.checkpoint_research_job = interrupt_once
            activate(f'form[action$="/{run_id}/synthesize"] button', keyboard=True)
            job_id = parse_qs(urlparse(driver.current_url).query)["job"][0]
            wait.until(lambda _: bench.workspace.research_job(matter.matter_id, ACTOR, job_id).state == "failed")
            bench.workspace.checkpoint_research_job = checkpoint
            assert interrupted
            go(prefix + f"/research?job={job_id}")
            activate("details.research-finding > summary", navigation=False)
            assert "3 of 32 generation requests charged" in driver.body()
            assert "Issue section 1" in driver.body()
            assert "Resume synthesis" in driver.body()
            screenshot("saved-interruption", 390, "details.research-finding")
            checked("Keyboard synthesis activation reaches inspectable failed checkpoint with two saved issue nodes and three charged requests")

            activate(f'form[action$="/{job_id}/retry"] button', keyboard=True)
            wait.until(lambda _: bench.workspace.research_job(matter.matter_id, ACTOR, job_id).state == "succeeded")
            go(prefix + f"/research?job={job_id}")
            job = bench.workspace.research_job(matter.matter_id, ACTOR, job_id)
            hierarchy = job.result["hierarchical_synthesis"]
            assert hierarchy["issue"][:2] == interrupted[0]["issue"]
            assert len({node["id"] for node in hierarchy["issue"]}) == len(hierarchy["issue"])
            assert hierarchy["requests_spent"] == len(generator.calls) + 1
            assert SUPPORT in job.result["summary"] and COMPETING in job.result["summary"]
            assert UNSUPPORTED not in job.result["summary"]
            input_receipt = job.result["full_text_synthesis_input"]
            reasons = {reason for _, reason in input_receipt["outcomes"]}
            assert {"unsupported_finding", "oversized_original"} <= reasons
            assert input_receipt["counts"]["admitted"] == 24
            assert input_receipt["coverage"]["ranges"]["failed"] == 1
            assert input_receipt["coverage"]["ranges"]["no_finding"] >= 2
            assert input_receipt["coverage"]["units"]["empty"] == 1
            assert len(input_receipt["sources"]) == 6
            assert input_receipt["human_decisions"]["mode"] == "frozen_context_not_evidence"
            assert input_receipt["decision_revision_digest"]
            assert LATE not in job.result["summary"]
            assert all(LATE not in item.excerpt for call in generator.calls for item in call["evidence"])
            checked("Resume preserves exact saved nodes, charges the interrupted request, and retains both original accounts across more than twelve units")
            checked("Unsupported rationale and the decisive statement after character 6000 have inspectable omission reasons and never become model evidence")

            activate(".synthesis-input-receipt > details > summary", navigation=False)
            receipt_card = driver.css(".synthesis-input-receipt")
            assert "24 of 26 candidate findings admitted" in receipt_card.text
            assert "Unsupported finding" in receipt_card.text and "Oversized original" in receipt_card.text
            assert "empty 1" in receipt_card.text and "failed 1" in receipt_card.text
            screenshot("synthesis-input-omissions", 390, ".synthesis-input-receipt")
            activate("details.research-finding > summary", navigation=False)
            inspector = driver.css("details.research-finding")
            assert SUPPORT in inspector.text and COMPETING in inspector.text
            assert "Intermediate summaries are not evidence sources" in inspector.text
            assert "partial" in driver.body().lower()
            for width in (1440, 390):
                screenshot("synthesis-inspector", width, "details.research-finding")
            research_path = prefix + f"/research?job={job_id}"
            for unit_number, text in ((1, SUPPORT), (24, COMPETING)):
                matching = [link for link in driver.all_css("#research-support a")
                    if f"page {unit_number}" in link.text.lower()]
                assert matching, f"No original navigation for unit {unit_number}"
                page = driver.find_element(By.TAG_NAME, "html")
                driver.click(matching[0])
                evidence_passage(driver, text)
                assert driver.find_element(By.TAG_NAME, "html") == page
                activate(".support-header-open")
                assert text in driver.css(".extracted-reader").text
                go(research_path)
            checked("Shared hierarchy inspector and original-source reader retain supporting and competing accounts with 390px reflow")

            exported_paths = {}
            for format_name, suffix in (("json", ".json"), ("markdown", ".md"), ("docx", ".docx")):
                path = download(job_id, format_name, suffix)
                exported_paths[format_name] = {"file": path.name,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                if format_name == "docx":
                    with zipfile.ZipFile(path) as archive:
                        exported_text = archive.read("word/document.xml").decode()
                else:
                    exported_text = path.read_text()
                assert SUPPORT in exported_text and COMPETING in exported_text
                assert "synthetic-dispatch.txt" in exported_text
                assert "partial" in exported_text.lower()
                if format_name == "json":
                    exported = json.loads(exported_text)["investigation"]
                    assert exported["full_text_synthesis_input"] == input_receipt
                    assert exported["hierarchical_synthesis"]["requests_spent"] == hierarchy["requests_spent"]
            receipt["exports"] = exported_paths
            checked("Browser JSON, Markdown, and Word downloads retain both accounts, original citations, input receipt, hierarchy, and partial coverage")

            # Human validation remains available with AI unavailable. This
            # decision edit occurs after exports and must not change their bytes.
            generator.available = False
            go(review_path + f"&source={dispatch.document_id}")
            activate('.review-decision-form input[value="uncertain"]', navigation=False)
            driver.css('.review-decision-form textarea[name="note"]').send_keys(MANUAL_NOTE)
            activate('.review-decision-form button[type="submit"]', keyboard=True)
            decision = bench.workspace.review_decision(matter.matter_id, ACTOR, run_id, dispatch.document_id)
            assert decision.human_decision == "uncertain" and decision.human_note == MANUAL_NOTE
            assert "Open source" in driver.by_id("decision-inspector").text
            screenshot("manual-ai-unavailable", 390, ".review-decision-form")
            checked("AI-unavailable terminal review still permits keyboard human validation and original-source navigation")
            receipt.update(passed=True, browser_version=driver.capabilities.get("browserVersion"),
                generation_requests_charged=hierarchy["requests_spent"],
                generation_responses=len(generator.calls),
                input_receipt=job.result["full_text_synthesis_input"])
    print(json.dumps({key: value for key, value in receipt.items() if key != "input_receipt"}))

if __name__ == "__main__":
    main()
