"""One owner for each synthetic server, Chrome service and browser lifetime."""
import argparse
from contextlib import ExitStack, contextmanager
from pathlib import Path
import os
import socket
import json
import sys
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.support.ui import WebDriverWait, Select as Select
from selenium.webdriver.support import expected_conditions as EC
import uvicorn
from selenium.common.exceptions import StaleElementReferenceException, TimeoutException, WebDriverException
from browser_navigation import allow_downloads_to, navigate_to, wait_for_replacement
from synthetic_browser_environment import isolate_environment
from case_intelligence.generation import UnavailableGenerator
from case_intelligence.workbench import create_workbench_app

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
ACTOR = "development-taylor-morgan"

DETACHED_NODE = 'Node with given id does not belong to the document'

def page_text(driver, attempts=5):
    """The body text, re-read if the page is replaced between locating and reading it.

    Chrome reports a replaced document either as a stale reference or as the
    detached-node inspector error; any other driver failure is real.
    """
    for attempt in range(attempts):
        try:
            return driver.find_element(By.TAG_NAME, "body").text
        except StaleElementReferenceException:
            pass
        except WebDriverException as exc:
            if DETACHED_NODE not in (exc.msg or ''):
                raise
        if attempt == attempts - 1:
            raise TimeoutException('The page kept changing while its text was read.')

def prepare_output(path: Path, *, fresh=False) -> Path:
    if path.is_symlink() or (path.exists() and (fresh or not path.is_dir() or any(path.iterdir()))):
        raise ValueError("Choose a fresh or empty output directory, existing results were preserved.")
    path.mkdir(parents=True, exist_ok=not fresh)
    return path.resolve()

def arguments(argv=None, *, parser=None, fresh=False):
    isolate_environment()
    parser = parser or argparse.ArgumentParser()
    for flag in ("--chrome-binary", "--chromedriver", "--output"):
        parser.add_argument(flag, type=Path, required=True)
    args = parser.parse_args(argv)
    args.output = prepare_output(args.output, fresh=fresh)
    return args

@contextmanager
def scratch():
    with tempfile.TemporaryDirectory(prefix="synthetic-browser-") as root:
        yield Path(root).resolve()

def enter_action(driver, wait, element):
    element.send_keys(Keys.ENTER)
    wait_for_replacement(driver, wait, element)

def synthetic_app(runtime, *, auth_mode="test", generator=None, isolated=False, **options):
    """Disable background ingestion only for scenarios that seed their own data."""
    if isolated:
        options.update(learned_retrieval=False, background_ingestion=False)
    return create_workbench_app(runtime, generator=generator if generator is not None else UnavailableGenerator(),
                                auth_mode=auth_mode, **options)

def revision():
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()

def downloads_in(root):
    folder = root / "downloads"
    folder.mkdir(exist_ok=True)
    return folder

class Browser(webdriver.Chrome):
    """A real WebDriver. Navigation and replacement always use the guarded helpers."""

    def __init__(self, args, *, base="", size="1440,1000", timeout=20, strategy="normal",
                 downloads=None, headers=None, flags=(), prefs=None, logs=None,
                 page_timeout=30, script_timeout=30, ignored=None, timezone=None):
        options = Options()
        options.binary_location = str(args.chrome_binary)
        options.page_load_strategy = strategy
        for option in ("--headless=new", "--disable-dev-shm-usage", "--no-proxy-server", *flags):
            options.add_argument(option)
        if sys.platform == "linux":
            options.add_argument("--no-sandbox")
        if size:
            options.add_argument("--window-size=" + size)
        if downloads:
            prefs = {"download.default_directory": str(downloads), "download.prompt_for_download": False,
                     "download.directory_upgrade": True, **(prefs or {})}
        if prefs:
            options.add_experimental_option("prefs", prefs)
        if logs:
            options.set_capability("goog:loggingPrefs", logs)
        env = {**os.environ, "TZ": timezone} if timezone else None
        super().__init__(service=Service(str(args.chromedriver), env=env), options=options)
        try:
            self.base, self.output = base, args.output
            self.wait = WebDriverWait(self, timeout, ignored_exceptions=ignored)
            self.set_page_load_timeout(page_timeout)
            self.set_script_timeout(script_timeout)
            if downloads:
                allow_downloads_to(self, downloads)
            if headers:
                self.execute_cdp_cmd("Network.enable", {})
                self.execute_cdp_cmd("Network.setExtraHTTPHeaders", {"headers": headers})
        except BaseException:
            self.quit()
            raise

    def go(self, path, **limits):
        navigate_to(self, self.base + path, diagnostics=self.output, **limits)

    def new_matter(self, name, descriptor="", **limits):
        self.go("/matters/new", **limits)
        self.fill("#matter-name", name)
        if descriptor:
            self.fill("#matter-descriptor", descriptor)
        self.activate(".matter-form button[type=submit]")
        self.wait.until(lambda d: urlsplit(d.current_url).path.endswith("/setup"))
        return urlsplit(self.current_url).path.split("/")[2]

    def replace(self, path, **limits):
        old = self.present("html")
        self.go(path, **limits)
        wait_for_replacement(self, self.wait, old)

    def activate(self, target, navigation=True):
        element = self.centered(target)
        self.wait.until(lambda d: d.execute_script(
            "const r=arguments[0].getBoundingClientRect();return r.top>=0 && r.bottom<=innerHeight;", element))
        element.click()
        if navigation:
            wait_for_replacement(self, self.wait, element)

    def ready(self):
        self.wait.until(lambda d: d.execute_script("return document.readyState") == "complete")

    def viewport(self, width=390, height=844, *, mobile=False, scale=1):
        self.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", dict(
            width=width, height=height, deviceScaleFactor=scale, mobile=mobile))

    def no_overflow(self, slack=0):
        assert self.execute_script('return document.documentElement.scrollWidth <= innerWidth + arguments[0]', slack), 'Page scrolls sideways'

    def wait_for_fit(self):
        self.wait.until(lambda d: d.execute_script("return document.documentElement.scrollWidth <= innerWidth"))

    def check_reflow(self):
        self.wait_for_fit()
        self.wait.until(lambda d: d.execute_script("return document.getElementById('matter-rail').getBoundingClientRect().right <= 1"))

    def desktop(self, width=1440, height=1000):
        self.execute_cdp_cmd("Emulation.clearDeviceMetricsOverride", {})
        self.set_window_size(width, height)

    def details(self, selector):
        element = self.css(selector)
        if not element.get_property("open"):
            self.click(element.find_element(By.TAG_NAME, "summary"))
        self.wait.until(lambda _: element.get_property("open"))
        return element

    def open_selection(self, row):
        details = row.find_element(By.TAG_NAME, "details")
        if not details.get_property("open"):
            self.centered(details.find_element(By.TAG_NAME, "summary")).click()
        self.wait.until(lambda _: details.get_property("open"))
        return row.text

    def click(self, target):
        element = self.centered(target)
        element.click()
        return element

    def click_control(self, target):
        element = self.centered(target)
        submits = element.tag_name == "button" and element.get_attribute("type") == "submit"
        element.click()
        if submits:
            wait_for_replacement(self, self.wait, element)

    def keyboard_to(self, element, *, limit=100, report=None):
        for _ in range(limit):
            if self.switch_to.active_element == element:
                assert element.is_displayed() and element.is_enabled()
                assert self.execute_script("return arguments[0].matches(':focus-visible')", element)
                if report is not None:
                    self.require_focus(element, report)
                return element
            ActionChains(self).send_keys(Keys.TAB).perform()
        raise AssertionError("The requested control is absent from the native keyboard tab order")

    def require_focus(self, element, report):
        previous = None

        def settled_and_visible(_):
            nonlocal previous
            measurement = self.execute_script("""const e=arguments[0],r=e.getBoundingClientRect();
                const top=document.querySelector('.topbar')?.getBoundingClientRect().bottom || 0;
                const dock=document.querySelector('[data-assistant-expand]');
                const d=dock?.getBoundingClientRect();
                let bottom=d && dock.getClientRects().length && d.width>innerWidth/2
                    && d.bottom>=innerHeight-2 ? d.top : innerHeight;
                const composer=e.closest('.deeper-investigation')
                    && e.closest('.workspace-main')?.querySelector('.composer-wrap');
                const c=composer?.getBoundingClientRect();
                const s=getComputedStyle(e);
                const outline=c && s.outlineStyle!=='none'
                    ? Math.max(0,(parseFloat(s.outlineWidth)||0)+(parseFloat(s.outlineOffset)||0)) : 0;
                if(c && composer.getClientRects().length) bottom=Math.min(bottom,c.top);
                return {control:e.id || e.dataset.oneBoxKind || e.tagName,
                    focused:document.activeElement===e,focus_visible:e.matches(':focus-visible'),
                    top:r.top,bottom:r.bottom,left:r.left,right:r.right,
                    focus_bottom:r.bottom+outline,composer_top:c?.top ?? null,
                    available_top:top,available_bottom:bottom,viewport_width:innerWidth,
                    scroll_y:scrollY,center_unobscured:e.contains(document.elementFromPoint(
                        r.left+r.width/2,r.top+r.height/2))};""", element)
            report["last_focus_geometry"] = measurement
            geometry = (measurement["top"], measurement["bottom"], measurement["scroll_y"])
            settled = previous is not None and all(abs(now - before) <= .5
                for now, before in zip(geometry, previous, strict=True))
            previous = geometry
            return (settled and measurement["focused"] and measurement["focus_visible"]
                and measurement["center_unobscured"]
                and measurement["top"] >= measurement["available_top"] - 1
                and measurement["bottom"] <= measurement["available_bottom"] + 1
                and measurement["focus_bottom"] <= measurement["available_bottom"] + 1
                and measurement["left"] >= -1
                and measurement["right"] <= measurement["viewport_width"] + 1)

        self.wait.until(settled_and_visible,
            "Native keyboard focus is outside the unobscured viewport or hidden behind another control")

    def body(self):
        return self.find_element(By.TAG_NAME, "body").text

    def by_id(self, identifier):
        return self.find_element(By.ID, identifier)

    def submit_and_wait(self, target):
        element = self.click(target)
        wait_for_replacement(self, self.wait, element)
        return element

    def clickable(self, selector):
        return self.wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, selector)))

    def visible(self, selector):
        return self.wait.until(EC.visibility_of_element_located((By.CSS_SELECTOR, selector)))

    def present(self, selector):
        return self.wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, selector)))

    def css(self, selector):
        return self.find_element(By.CSS_SELECTOR, selector)

    def all_css(self, selector):
        return self.find_elements(By.CSS_SELECTOR, selector)

    def fill(self, selector, value):
        field = self.css(selector)
        field.clear()
        field.send_keys(value)
        return field

    def centered(self, target):
        element = self.css(target) if isinstance(target, str) else target
        self.execute_script("arguments[0].scrollIntoView({block:'center',behavior:'instant'})", element)
        return element

    def check_layout(self, width, height=1000, *, slack=0):
        self.viewport(width, height)
        if width < 901:
            self.wait.until(lambda d: d.execute_script(
                "return document.querySelector('[data-matter-rail]').getBoundingClientRect().right <= 1"))
        self.wait.until(lambda d: d.execute_script(
            "return document.documentElement.scrollWidth <= innerWidth + arguments[0]", slack))

    def capture_layout(self, name, width, target=None, *, slack=0):
        self.check_layout(width, slack=slack)
        if target:
            self.execute_script("arguments[0].scrollIntoView({block:'start',behavior:'instant'})", self.css(target))
            self.execute_script("window.scrollBy({top:-80,left:0,behavior:'instant'})")
        else:
            self.execute_script("window.scrollTo(0,0)")
        self.screenshot(name + ".png")
        self.execute_cdp_cmd("Emulation.clearDeviceMetricsOverride", {})

    def screenshot(self, name, *, check=None):
        if check is not None:
            check()
        if not self.save_screenshot(str(self.output / name)):
            raise OSError("The browser could not save the requested screenshot.")

class Loopback:
    """Own the socket, server and every started driver even if another cleanup fails."""

    def __init__(self, app, args=None, *, lifespan="auto", release=None, startup_timeout=20, shutdown_timeout=10):
        self.args, self.release = args, release
        self.startup_timeout, self.shutdown_timeout = startup_timeout, shutdown_timeout
        config = uvicorn.Config(app, log_level="warning", access_log=False, ws="none",
                                lifespan=lifespan, proxy_headers=False)
        self.server = uvicorn.Server(config)
        self._stack = ExitStack()
        self.drivers = []

    def __enter__(self):
        try:
            self.listener = self._stack.enter_context(socket.socket())
            self.listener.bind(("127.0.0.1", 0))
            self.base = f"http://127.0.0.1:{self.listener.getsockname()[1]}"
            self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [self.listener]}, daemon=True)
            self.thread.start()
            self._stack.callback(self.shutdown)
            deadline = time.monotonic() + self.startup_timeout
            while not self.server.started:
                if not self.thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("The synthetic loopback application did not start.")
                time.sleep(.01)
            return self
        except BaseException:
            self._stack.close()
            raise

    def __exit__(self, *exc):
        self._stack.close()

    def shutdown(self):
        try:
            if self.release is not None:
                self.release()
        finally:
            self.server.should_exit = True
            self.thread.join(timeout=self.shutdown_timeout)
            if self.thread.is_alive():
                raise RuntimeError("Synthetic browser server failed to shut down.")

    def browser(self, **options):
        driver = Browser(self.args, base=self.base, **options)
        self.drivers.append(driver)
        self._stack.callback(self.close, driver)
        return driver

    def close(self, driver):
        if driver in self.drivers:
            self.drivers.remove(driver)
            driver.quit()

    @contextmanager
    def record(self, report, name=None, *, html=False, log=False, location=False, tail=0):
        """Publish success only after all checks and capture diagnostics before teardown."""
        output = self.args.output
        name = output / name if name else output / "receipt.json"
        try:
            yield report
            if not report.get("passed", report.get("success")):
                raise AssertionError("Journey ended without a complete receipt.")
        except BaseException as error:
            driver = self.drivers[0] if self.drivers else None
            try:
                if driver and html:
                    (output / "failure.html").write_text(driver.page_source)
                if driver and log:
                    (output / "browser-errors.json").write_text(json.dumps(driver.get_log("browser"), indent=2))
                if driver and location:
                    url = urlsplit(driver.current_url)
                    report["failure_location"] = url.path + ("?" + url.query if url.query else "")
                if driver and tail:
                    print(driver.body()[-tail:], flush=True)
            except Exception as capture_error:
                report["diagnostic_error"] = type(capture_error).__name__
            failure_evidence(output, driver, report, error, name=name.name)
            raise
        else:
            name.write_text(json.dumps(report, indent=2) + "\n")

def serve(app, args=None, **limits):
    return Loopback(app, args, **limits)

def failure_evidence(output: Path, driver, report: dict, error: BaseException, *, name=None) -> None:
    report.update(passed=False, error={"type": type(error).__name__, "message": str(error)[:2000]})
    if "success" in report:
        report["success"] = False
    if driver is not None:
        try:
            if not driver.save_screenshot(str(output / "failure.png")):
                report["diagnostic_screenshot_unavailable"] = True
        except Exception as capture_error:
            report["screenshot_error"] = type(capture_error).__name__
            report["diagnostic_screenshot_unavailable"] = True
    path = output / name if name else output / "receipt.json"
    path.write_text(json.dumps(report, indent=2) + "\n")

def record_into(checks):
    def record(message):
        checks.append(message)
        print(message, flush=True)
    return record

def inspect_saved(app, args, scenario, *, stale=False, graph=False, **metadata):
    """Record a fresh browser inspection of a previously populated runtime."""
    report = dict(synthetic=True, success=False) if graph else dict(synthetic_only=True, passed=False)
    report.update(metadata, checks=[])
    with serve(app, args) as host, host.record(report) as receipt:
        driver = host.browser(size="1440,1100", ignored=(StaleElementReferenceException,) if stale else None)
        scenario(driver, record_into(receipt["checks"]))
        receipt.update(browser=driver.capabilities.get("browserVersion"),
                       screenshots=sorted(p.name for p in args.output.glob("*.png")))
        receipt["success" if graph else "passed"] = True
