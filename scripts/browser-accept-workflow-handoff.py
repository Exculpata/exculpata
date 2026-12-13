#!/usr/bin/env python3
"""Exercise the synthetic Pump Cedar investigation and mixed-source Report in Chrome.

Uses generated speech, controlled transcription/ranking, and a source-echo client.
This verifies workflow and provenance boundaries, not ASR or model quality.
"""
from browser_acceptance.runtime import ACTOR, ROOT, arguments, downloads_in, record_into, revision, scratch, serve, synthetic_app
from browser_navigation import navigate_to
import argparse
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from unittest.mock import patch
from urllib.parse import urlparse
import wave
import zipfile
import httpx
from tests.cedar_sources import (CedarGenerator, CedarMediaProcessor, DOCUMENTS, QUESTION as INVESTIGATE,
                                  TRANSCRIPT, pdf_bytes)

from tests.answer_scenarios import QUESTION

def speech(root):
    """Generate each spoken segment separately so timestamps match the audio."""
    frames, segments, cursor = [], [], 0
    for index, text in enumerate(TRANSCRIPT):
        destination = root / f"segment-{index}.wav"
        if shutil.which("say"):
            intermediate = root / f"segment-{index}.aiff"
            subprocess.run(["say", "-r", "165", "-o", str(intermediate), text], check=True)
        elif shutil.which("espeak"):
            intermediate = root / f"segment-{index}-speech.wav"
            subprocess.run(["espeak", "-s", "165", "-w", str(intermediate), text], check=True)
        else:
            raise RuntimeError("Synthetic speech generation requires local say or espeak, plus ffmpeg.")
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(intermediate), "-ar", "16000",
                        "-ac", "1", str(destination)], check=True)
        with wave.open(str(destination), "rb") as recording:
            data = recording.readframes(recording.getnframes())
        duration = len(data) / 32000
        segments.append({"text": text, "model_text": text, "start": cursor,
                         "end": cursor + duration, "overlap": False})
        frames.append(data)
        cursor += duration
    target = root / "Staff recollection recording.wav"
    with wave.open(str(target), "wb") as recording:
        recording.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        recording.writeframes(b"".join(frames))
    return target, segments

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect-baseline-rejection", action="store_true")
    parser.add_argument("--serve-only", action="store_true", help="Keep the generated app open for manual browser inspection.")
    args = arguments(parser=parser, fresh=True)
    output = args.output
    receipt = {"synthetic_only": True, "passed": False,
        "scope": "Generated speech; controlled transcription/ranking; source echo; real persistence, verifier, UI and exports.",
        "baseline_rejection_expected": args.expect_baseline_rejection, "checks": []}
    receipt["revision"] = revision()
    receipt["tested_file_sha256"] = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in (
        "src/case_intelligence/workbench.py", "src/case_intelligence/report_materials.py",
        "src/case_intelligence/work_product_exports.py", "scripts/browser-accept-workflow-handoff.py")}
    checked = record_into(receipt["checks"])
    original_run, original_popen = subprocess.run, subprocess.Popen
    mapped = {f"/usr/bin/{name}": shutil.which(name) for name in ("ffprobe", "ffmpeg")
              if not Path(f"/usr/bin/{name}").exists() and shutil.which(name)}
    def command(args):
        return [mapped.get(args[0], args[0]), *args[1:]] if isinstance(args, (list, tuple)) and args else args
    def run(args, *pos, **kwargs):
        return original_run(command(args), *pos, **kwargs)
    def popen(args, *pos, **kwargs):
        if sys.platform == "darwin" and isinstance(args, list) and len(args) > 1 and str(args[1]).endswith("/pdf_extract_helper.py"):
            # Native fixture accommodation only. Linux runs the unchanged
            # address-space limit; CPU, file, descriptor and parent time limits
            # remain active here. This is explicitly recorded in the receipt.
            bridge = ("import resource,runpy,sys; old=resource.setrlimit; "
                      "resource.setrlimit=lambda k,v: None if k==resource.RLIMIT_AS else old(k,v); "
                      "sys.argv=sys.argv[1:]; runpy.run_path(sys.argv[0],run_name='__main__')")
            args = [args[0], "-c", bridge, *args[1:]]
        return original_popen(command(args), *pos, **kwargs)
    receipt["host_tool_mapping"] = sorted(Path(name).name for name in mapped)
    receipt["native_pdf_address_space_limit_omitted"] = sys.platform == "darwin"
    with scratch() as temporary, \
            patch("subprocess.run", run), patch("subprocess.Popen", popen):
        root = temporary
        audio, segments = speech(root)
        app = synthetic_app(root / 'runtime', generator=CedarGenerator(),
                  media_processor=CedarMediaProcessor(segments), media_poll_seconds=0.01)
        with serve(app, args, startup_timeout=30) as host:
            base = host.base
            client = None
            driver = None
            try:
                client = httpx.Client(base_url=base, timeout=30, follow_redirects=False)
                response = client.post("/matters", data={"name": "Synthetic Pump Cedar workflow"})
                slug = response.headers["location"].split("/")[2]
                bench = app.state.workbench
                matter = bench.matter(slug, ACTOR)
                page_one, page_two = DOCUMENTS["Calibration comparison.txt"].split(". ")
                files = {"Inspection note.pdf": (pdf_bytes([DOCUMENTS["Inspection note.txt"]]), "application/pdf"),
                         "Maintenance entry.txt": (DOCUMENTS["Maintenance entry.txt"].encode(), "text/plain"),
                         "Calibration comparison.pdf": (pdf_bytes([page_one + ".", page_two]), "application/pdf"),
                         "Break-room inventory.txt": (DOCUMENTS["Break-room inventory.txt"].encode(), "text/plain"),
                         audio.name: (audio.read_bytes(), "audio/wav")}
                for name, (data, mime) in files.items():
                    (root / name).write_bytes(data)
                    response = client.post(f"/matters/{slug}/uploads", files=[("files", (name, data, mime))])
                    assert response.status_code == 303
                store = bench.source_store(matter)
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    documents = {item.display_name: item for item in store.documents.values()}
                    if len(documents) == 5 and all(item.state == "ready" for item in documents.values()):
                        break
                    time.sleep(.02)
                assert len(documents) == 5 and all(item.state == "ready" for item in documents.values()), documents
                receipt["source_states"] = {name: document.state for name, document in documents.items()}
                assert len(documents["Calibration comparison.pdf"].parsed_units()) == 2
                citations = {name: tuple(bench._citation(matter, bench._candidate(matter, document, unit, index))
                    for index, unit in enumerate(document.parsed_units(), 1)) for name, document in documents.items()}
                assert len(citations[audio.name]) == 3
                primary = (citations["Inspection note.pdf"][0], citations["Maintenance entry.txt"][0])
                anchor = citations[audio.name][1]
                def search(matter_arg, query, **kwargs):
                    assert matter_arg.matter_id == matter.matter_id
                    if kwargs.get("document_ids") is None:
                        return (*primary, primary[0])
                    assert kwargs["document_ids"] == frozenset({documents[audio.name].document_id})
                    return (anchor, anchor)
                bench.search = search
                checked("Five fresh sources ingested; two PDF pages and three spoken transcript moments extracted.")
                prefix = f"/matters/{slug}"
                (output / "fixture.json").write_text(json.dumps({"url": base + prefix, "speech_segments": segments}, indent=2))
                if args.serve_only:
                    print(base + prefix, flush=True)
                    while host.thread.is_alive():
                        time.sleep(.5)
                    return
                downloads = downloads_in(root)
                driver = host.browser(strategy='none', downloads=downloads, timeout=45)
                wait = driver.wait
                def go(path):
                    navigate_to(driver, base + path, diagnostics=args.output, readiness_timeout=45)
                    wait.until(lambda d: d.execute_script("return document.readyState") == "complete" and
                               urlparse(d.current_url).path == urlparse(base + path).path)
                def click(selector):
                    driver.click(driver.clickable(selector))
                go(prefix)
                driver.css('textarea[name="question"]').send_keys(QUESTION + " Compare the documents and recording.")
                click('.question-composer button[name="review_task"][value="answer"]')
                driver.present('.answer-actions')
                conversation = bench.workspace.get_conversation(matter.matter_id)
                saved = bench.workspace.messages(matter.matter_id, conversation.conversation_id)[-1]
                assert saved.payload["kind"] == "generated"
                kinds = {ref["evidence_kind"] for claim in saved.payload["claims"] for ref in claim["citations"]}
                assert kinds == {"document", "transcript"}
                driver.screenshot('mixed-answer.png')
                checked("Focused answer completed in Chrome with document and transcript citations.")
                for kind in ("document", "transcript"):
                    ref = next(ref for claim in saved.payload["claims"] for ref in claim["citations"] if ref["evidence_kind"] == kind)
                    go(ref["href"])
                    wait.until(lambda d, ref=ref: ref["source_name"] in d.body())
                    source = client.get(ref["href"])
                    assert source.status_code == 200
                    if kind == "transcript":
                        player = driver.present('audio,video')
                        wait.until(lambda d, player=player: d.execute_script("return arguments[0].readyState >= 1", player))
                        # The source route supplies the requested moment; check the player metadata and support resolver.
                        support = bench.support(matter, ref["support_token"])
                        assert support.location == ref["location"]
                        wait.until(lambda d, player=player, support=support: abs(d.execute_script("return arguments[0].currentTime", player)
                                                 - support.start_ms / 1000) < .25)
                    driver.screenshot(kind + '-source.png')
                checked("Original PDF and recording readers opened from saved citations; transcript moment resolved.")
                go(prefix + f"?conversation={conversation.conversation_id}")
                click('.answer-actions > summary')
                click('.answer-actions a[href*="/reports/new"]')
                driver.present('.report-compose-submit')
                click('.report-compose-submit button')
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    jobs = bench.report_compilation.jobs.list(matter.matter_id, ACTOR)
                    if jobs and jobs[0].state in {"succeeded", "failed"}:
                        break
                    time.sleep(.02)
                compilation = jobs[0]
                receipt["mixed_report_state"] = compilation.state
                receipt["mixed_report_message"] = compilation.message
                if args.expect_baseline_rejection:
                    assert compilation.state == "failed"
                    assert "Some selected source support changed or lacks an exact saved text version." in compilation.message
                    checked("Baseline mixed conversation Report rejected missing exact saved text.")
                else:
                    assert compilation.state == "succeeded", compilation.message
                    go(prefix + f"/reports?report={compilation.report_id}")
                    driver.present('.report-reading-page')
                    assert driver.all_css(".report-reading-sources a")
                    driver.screenshot('mixed-report.png')
                    for fmt in ("markdown", "docx"):
                        response = client.get(prefix + f"/reports/{compilation.report_id}/export?format={fmt}")
                        assert response.status_code == 200
                        if fmt == "docx":
                            with zipfile.ZipFile(io.BytesIO(response.content)) as word:
                                text = word.read("word/document.xml").decode()
                        else:
                            text = response.text
                        assert "Inspection note.pdf" in text and audio.name in text
                        assert "sensor replacement" in text and "18 psi" in text
                    checked("Make report compiled unchanged mixed conversation; Word and Markdown retain source names and supported text.")
                go(prefix + f"?conversation={conversation.conversation_id}")
                field = driver.css('textarea[name="question"]')
                field.clear()
                field.send_keys(INVESTIGATE)
                click('.composer-notebook-context > summary')
                click('button[name="review_task"][value="research"]')
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    investigations = bench.workspace.research_jobs(matter.matter_id, ACTOR)
                    if investigations and investigations[0].state in {"succeeded", "failed"}:
                        break
                    time.sleep(.02)
                investigation = investigations[0]
                receipt["investigation_state"] = investigation.state
                receipt["investigation_message"] = investigation.message
                receipt["first_pass"] = {key: investigation.result["passes"][0][key]
                    for key in ("hit_count", "candidate_passages", "candidate_sources", "selected_passages", "new_evidence", "analyzed_units")}
                go(prefix + f"/research?job={investigation.job_id}")
                if args.expect_baseline_rejection:
                    assert investigation.state == "failed"
                    assert investigation.message == "The synthesis checkpoint could not be verified."
                    assert receipt["first_pass"]["selected_passages"] > receipt["first_pass"]["hit_count"]
                    checked("Baseline investigation rejected real producer checkpoint with 3 candidates and 5 selected passages.")
                else:
                    assert investigation.state == "succeeded", investigation.message
                    assert receipt["first_pass"]["hit_count"] == receipt["first_pass"]["selected_passages"] == 5
                    for fmt in ("markdown", "docx", "json"):
                        exported = bench.export_research_work_product(matter, investigation, fmt)
                        if fmt == "docx":
                            with zipfile.ZipFile(io.BytesIO(exported.body)) as word:
                                text = word.read("word/document.xml").decode()
                        else:
                            text = exported.body.decode()
                        assert "Inspection note.pdf" in text and audio.name in text and "18 psi" in text
                        assert documents[audio.name].version_id in text
                        if fmt == "json":
                            portable = json.loads(text)["investigation"]
                            assert portable["findings"][0]["hit_count"] == 5
                            assert portable["coverage"]["passages_considered"] == investigation.result["candidate_count"]
                    response = client.post(prefix + f"/research/{investigation.job_id}/report")
                    assert response.status_code == 303 and "/reports?report=" in response.headers["location"]
                    go(response.headers["location"])
                    driver.present('.report-reading-page')
                    selector = '.report-reading-sources a'
                    href = driver.css(selector).get_dom_attribute('href')
                    assert href.startswith(prefix + '?support=') and href.endswith('#support-pane')
                    click(selector)
                    pane = '.evidence-studio-drawer.is-open #support-pane'
                    wait.until(lambda d: 'Inspection note.pdf' in d.css(pane).text)
                    assert primary[0].support_token in href
                    assert primary[0].support_token in driver.css(pane + ' a[href*="/entities?"]').get_attribute('href')
                    go(href)
                    wait.until(lambda d: "support=" in d.current_url)
                    wait.until(lambda d: "Inspection note.pdf" in d.body())
                    checked("Investigate more deeply completed with 5 truthful candidate passages; exports and Report conversion succeeded.")
                driver.screenshot('investigation-result.png')
                receipt["passed"] = True
            except Exception:
                if driver:
                    driver.screenshot('failure.png')
                    (output / "failure.html").write_text(driver.page_source)
                raise
            finally:
                (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
                if client:
                    client.close()

if __name__ == "__main__":
    main()
