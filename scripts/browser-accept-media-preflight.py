#!/usr/bin/env python3
"""Synthetic browser acceptance for recording checks; localhost preview only."""
from browser_acceptance.runtime import By, arguments, scratch, serve
from browser_navigation import refresh_page
import hashlib
import json
import subprocess
import wave
from unittest.mock import patch
from case_intelligence.media_preflight import inspect_recording
from tests.test_media_preflight import ACTOR, SPEECH, ObservedProcessor, app_for, silence

def main():
    args, checks = arguments(), []
    with scratch() as root:
        quiet = root / "Generated quiet recording.wav"
        silence(quiet, 8)
        late = root / "Generated speech after silence.wav"
        with wave.open(str(SPEECH), "rb") as source:
            speech = source.readframes(source.getnframes())
        with wave.open(str(late), "wb") as output:
            output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            output.writeframes(b"\0\0" * 16000 * 30 + speech + b"\0\0" * 16000 * 5)
        video = root / "Generated video without audio.mp4"
        subprocess.run(["/usr/bin/ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "color=c=teal:s=320x240:d=3", "-an", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", str(video)], check=True)
        original_digests = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in (quiet, late, video)}
        processor = ObservedProcessor()
        app = app_for(root / "runtime", processor, background=True)
        with serve(app, args, shutdown_timeout=15) as host:
            driver = host.browser(timeout=25)
            driver.implicitly_wait(1)
            wait = driver.wait
            try:

                go = driver.go

                click = driver.click_control
                slug = driver.new_matter("Synthetic recording checks")
                prefix = f"/matters/{slug}"
                bench = app.state.workbench
                matter = bench.matter(slug, ACTOR)
                store = bench.source_store(matter)

                def browser_upload(path):
                    go(prefix + "/setup")
                    collapses = driver.all_css("[data-assistant-collapse]")
                    if collapses and collapses[0].is_displayed():
                        collapses[0].click()
                    driver.fill("[data-upload-collection-name]", "Synthetic media-preflight collection")
                    driver.by_id("source-files").send_keys(str(path))
                    wait.until(lambda d: d.css("[data-upload-preflight-confirm]").is_enabled())
                    click("[data-upload-preflight-confirm]")
                    document = wait.until(lambda _: next((d for d in store.documents.values() if d.display_name == path.name), None))
                    wait.until(lambda _: document.state not in {"queued", "processing"})
                    wait.until(lambda d: "0 processing" in d.css("[data-upload-progress]").text)
                    token = store.action_token(document)
                    go(prefix + f"/sources/{token}")
                    wait.until(lambda d: d.all_css("[data-recording-check]"))
                    return document, token

                document, video_token = browser_upload(video)
                assert document.state == "playback_only"
                assert "Video without audio" in driver.details("[data-recording-check]").text
                wait.until(lambda d: d.execute_script("return document.querySelector('[data-media-player]').readyState >= 1"))
                driver.click('[data-media-player]')
                driver.execute_script("document.querySelector('[data-media-player]').play().catch(e => window.playFailure=e.name)")
                wait.until(lambda d: d.execute_script("return document.querySelector('[data-media-player]').currentTime > 0.2"))
                assert processor.submissions == 0
                driver.screenshot('no-audio-playback.png')
                checks.append("Browser upload accepts video without audio; original video plays and no transcription is submitted")
                go(prefix + "/home")
                assert "Resolve first" not in driver.body()
                assert "1 playback only" in driver.body()
                driver.screenshot('video-only-home.png')
                go(prefix + f"/sources/{video_token}")
                click("[data-activity-toggle]")
                wait.until(lambda d: d.all_css("[data-activity-content]"))
                assert driver.css("[data-activity-content]").get_attribute("data-attention-count") == "0"
                assert not driver.css("[data-activity-badge]").is_displayed()
                click("[data-activity-close]")
                checks.append("Video-only playback is terminal without a Matter Home resolve item, unresolved Activity item or attention badge")

                failed = inspect_recording(root / "absent.wav", "audio/wav")
                with patch("case_intelligence.media_evidence.inspect_recording", return_value=failed):
                    document, quiet_token = browser_upload(quiet)
                assert "Recording check did not finish" in driver.details("[data-recording-check]").text
                assert not driver.all_css("[data-recording-check] button[value=continue]")
                assert processor.submissions == 0
                click("[data-recording-check] button[value=retry]")
                wait.until(lambda d: d.execute_script(
                    "return document.querySelector('[data-recording-check]')?.innerText.includes('No speech detected')"))
                refresh_page(driver, wait)
                assert "No speech detected" in driver.details("[data-recording-check]").text
                assert processor.submissions == 0
                checks.append("Failed inspection has a working retry; a no-speech decision survives navigation/reload without submission")

                go(prefix)
                wait.until(lambda d: d.all_css("[data-media-activity-list] .media-activity-marker.attention"))
                panel = driver.details("[data-media-activity]")
                assert "Review recording" in panel.text
                assert "review the failure" not in panel.text
                assert not panel.find_elements(By.CSS_SELECTOR, ".media-activity-marker.ready, .processing-pulse")
                driver.new_matter("Synthetic second workspace")
                click("[data-activity-toggle]")
                wait.until(lambda d: "Synthetic recording checks" in d.css("[data-activity-content]").text)
                wait.until(lambda d: "needs review" in d.css("[data-activity-content]").text.lower())
                assert int(driver.css("[data-activity-badge]").text) >= 1
                go(prefix + f"/sources/{quiet_token}")
                checks.append("Upload polling finishes after a held check; recording review stays actionable in its panel and global Activity after switching matters")

                driver.set_window_size(390, 844)
                toggle = driver.all_css("[data-rail-toggle]")
                if toggle and toggle[0].get_attribute("aria-expanded") == "true":
                    toggle[0].click()
                wait.until(lambda d: d.execute_script(
                    "return document.querySelector('[data-matter-rail]').getBoundingClientRect().right <= 1"))
                driver.execute_script("document.querySelector('[data-recording-check]').scrollIntoView({block:'center',behavior:'instant'})")
                assert driver.execute_script("return document.documentElement.scrollWidth <= innerWidth + 1")
                driver.screenshot('mobile-recording-decision.png')
                click("[data-recording-check] button[value=continue]")
                wait.until(lambda _: document.state == "ready")
                assert processor.submissions == 1
                assert processor.input_digest == original_digests[quiet]
                checks.append("Mobile review has no page overflow; explicit transcription submits exactly the original bytes")

                driver.set_window_size(1440, 1000)
                document, late_token = browser_upload(late)
                assert document.state == "ready"
                check = driver.details("[data-recording-check]")
                assert "Likely speech found" in check.text and "00:30" in check.text
                click("[data-recording-check] [data-seek-ms]")
                wait.until(lambda d: d.execute_script("return document.querySelector('[data-media-player]').currentTime >= 30"))
                driver.execute_script("document.querySelector('[data-media-player]').pause()")
                assert processor.submissions == 2
                assert processor.input_digest == original_digests[late]
                refresh_page(driver, wait)
                assert "00:30" in driver.details("[data-recording-check]").text
                driver.screenshot('original-time-speech.png')
                checks.append("Later speech retains original 30-second offset; jump-to-speech seeks the player and saved findings survive reload")
                assert all(hashlib.sha256(p.read_bytes()).hexdigest() == digest for p, digest in original_digests.items())
                checks.append("All selected external synthetic originals remain byte-identical")
                (args.output / "result.json").write_text(json.dumps({"result": "PASS", "checks": checks}, indent=2) + "\n")
                print(json.dumps({"result": "PASS", "checks": checks}))
            except Exception:
                driver.screenshot('failure.png')
                (args.output / "failure.html").write_text(driver.page_source)
                raise

if __name__ == "__main__":
    main()
