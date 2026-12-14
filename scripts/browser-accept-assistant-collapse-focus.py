#!/usr/bin/env python3
"""Synthetic regression for deferred assistant collapse and expand focus."""
from browser_acceptance.runtime import arguments, scratch, serve, synthetic_app

DELAY_COLLAPSE_FRAME = """
(() => {
    const originalFrame = window.requestAnimationFrame.bind(window);
    let delayNext = false;
    window.__assistantCollapseFrame = {completed: false};
    document.addEventListener('click', event => {
        if (event.target.closest('[data-assistant-collapse]')) {
            delayNext = true;
            window.__assistantCollapseFrame = {completed: false};
        }
    }, true);
    window.requestAnimationFrame = callback => {
        if (!delayNext) return originalFrame(callback);
        delayNext = false;
        const frame = window.__assistantCollapseFrame;
        // Release after the intervening browser action, regardless of host load.
        frame.release = () => originalFrame(timestamp => {
            frame.collectionFocused = document.activeElement ===
                document.querySelector('[data-upload-collection-name]');
            callback(timestamp);
            frame.completed = true;
        });
    };
})();
"""

def main():
    args = arguments()
    report = dict(synthetic_only=True, passed=False, checks=[])
    with scratch() as temporary:
        app = synthetic_app(temporary / 'runtime', auth_mode='preview', isolated=True)
        with serve(app, args) as host, host.record(report):
            driver = host.browser()
            driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": DELAY_COLLAPSE_FRAME})
            report["browser_version"] = driver.capabilities["browserVersion"]
            wait, find = driver.wait, driver.css
            go = driver.go

            submit = driver.submit_and_wait

            def collapsed():
                return driver.execute_script(
                    "return document.body.classList.contains('assistant-collapsed')")

            def release_collapse_frame():
                driver.execute_script("window.__assistantCollapseFrame.release()")
                wait.until(lambda d: d.execute_script(
                    "return window.__assistantCollapseFrame.completed"))

            def expand():
                find("[data-assistant-expand]").click()
                wait.until(lambda d: d.execute_script("""
                        const dock = document.querySelector('[data-assistant-dock]');
                        const target = dock.querySelector('textarea:not(:disabled)')
                            || dock.querySelector('[data-assistant-collapse]');
                        return !document.body.classList.contains('assistant-collapsed')
                            && document.activeElement === target;
                    """))

            go("/auth/login?next=/matters/manage")
            submit('button[name="identity_subject"][value="taylor-morgan"]')
            wait.until(lambda d: "/auth/login" not in d.current_url)
            driver.new_matter("Synthetic assistant focus acceptance")
            if collapsed():
                expand()
            assert not collapsed()

            name = find("[data-upload-collection-name]")
            find("[data-assistant-collapse]").click()
            name.click()
            name.send_keys("Synthetic collapse focus check")
            release_collapse_frame()
            assert driver.execute_script(
                "return window.__assistantCollapseFrame.collectionFocused"
            ), "The name field must take focus before the delayed collapse callback"
            try:
                assert name.get_attribute("value") == "Synthetic collapse focus check", "Collection name was truncated"
                assert collapsed(), "Assistant did not remain collapsed"
                assert driver.switch_to.active_element == name, "Collapse stole collection name focus"
            except AssertionError as exc:
                report["failures"] = [f"A: {exc}"]
            else:
                report["checks"].append("A: Delayed collapse preserves collection name typing and focus")

            expand()
            find("[data-assistant-collapse]").click()
            release_collapse_frame()
            assert collapsed()
            assert driver.switch_to.active_element == find("[data-assistant-expand]")
            report["checks"].append("B: Collapse with no other action focuses the expand tab")

            expand()
            report["checks"].append("C: Expand with no other action focuses the enabled textarea or collapse button")
            assert not report.get("failures"), report.get("failures")
            report["passed"] = True
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
