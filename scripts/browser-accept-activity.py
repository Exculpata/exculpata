#!/usr/bin/env python3
"""Exercise Activity's real modal lifecycle with delayed synthetic responses."""
from browser_acceptance.runtime import ActionChains, Keys, arguments, revision, scratch, serve, synthetic_app
from tests.workspace_scenarios import mixed_jobs
from browser_navigation import wait_for_replacement
import asyncio
import json
import threading
from starlette.responses import Response
from case_intelligence.managed_storage import StoragePolicy

class ActivityResponses:
    """Control only Activity transport; successful bodies come from the real app."""

    def __init__(self, app):
        self.app = app
        self.started = 0
        self.plan(status=503, hold=True)

    def release(self):
        self.gate.set()

    def plan(self, *, status=200, hold=False):
        self.status = status
        self.gate = threading.Event()
        if not hold:
            self.gate.set()

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http' and scope['path'] == '/activity':
            gate, status = self.gate, self.status
            self.started += 1
            released = await asyncio.to_thread(gate.wait, 20)
            if not released or status != 200:
                await Response('Synthetic activity service unavailable', status_code=503)(scope, receive, send)
                return
        await self.app(scope, receive, send)

def main():
    args, checks = arguments(), []
    report = dict(synthetic_only=True, passed=False, checks=checks)
    with scratch() as temporary:
        app = synthetic_app(temporary / 'runtime', storage_policy=StoragePolicy(reserve_bytes=0), isolated=True)
        bench = app.state.workbench
        matter = mixed_jobs(bench)
        transport = ActivityResponses(app)
        with serve(transport, args, release=transport.release) as host, host.record(report):
            driver = host.browser(size='1024,768', timeout=15)
            wait = driver.wait
            driver.viewport(1024, 768)
            driver.go(f'/matters/{matter.slug}/notebook')
            find, js = driver.css, driver.execute_script
            active = lambda: driver.switch_to.active_element
            drawer, toggle = find('[data-activity-drawer]'), find('[data-activity-toggle]')
            close, matter_rail = find('[data-activity-close]'), find('[data-matter-rail]')
            js('arguments[0].setAttribute("inert", "preserved-state")', matter_rail)
            toggle.click()
            wait.until(lambda _: js('return arguments[0].getBoundingClientRect().right <= innerWidth', close))
            wait.until(lambda _: active() == close)
            wait.until(lambda _: transport.started > 0)
            wait.until(lambda _: find('#activity-drawer-heading').text == 'Activity')
            assert js('return document.querySelector(".topbar").inert && document.querySelector("#main-content").inert')
            assert not js('return arguments[0].closest("[inert]")', drawer)
            close.send_keys(Keys.TAB)
            assert active() == close
            ActionChains(driver).key_down(Keys.SHIFT).send_keys(Keys.TAB).key_up(Keys.SHIFT).perform()
            assert active() == close
            js('document.activeElement.blur()')
            ActionChains(driver).send_keys(Keys.TAB).perform()
            assert active() == close
            checks.append('Delayed first load has a stable labelled heading and Close; background is inert; Tab, Shift+Tab and unfocused recovery stay inside')

            transport.gate.set()
            wait.until(lambda _: find('[data-activity-retry]').is_displayed())
            assert 'couldn’t be updated' in find('[data-activity-loading]').text
            assert active() == close
            assert close.is_displayed()
            close.send_keys(Keys.TAB)
            assert active() == find('[data-activity-retry]')
            active().send_keys(Keys.TAB)
            assert active() == close
            checks.append('Failed first load retains its heading and Close, offers retry, and keeps keyboard focus contained')

            transport.plan(hold=True)
            before = transport.started
            find('[data-activity-retry]').click()
            wait.until(lambda _: transport.started > before)
            close.click()
            wait.until(lambda _: active() == toggle)
            assert js('return !document.querySelector(".topbar").inert && !document.querySelector("#main-content").inert')
            assert matter_rail.get_attribute('inert') is not None
            assert js('return arguments[0].getAttribute("inert")', matter_rail) == 'preserved-state'
            transport.gate.set()
            wait.until(lambda _: len(driver.all_css('[data-activity-content]')) == 1)
            assert active() == toggle
            assert drawer.get_attribute('aria-hidden') == 'true'
            assert js('return arguments[0].inert', drawer)
            checks.append('Close during a delayed retry restores the opener and exact prior inert states; its later success never steals focus')

            transport.plan()
            old_content = find('[data-activity-content]')
            toggle.click()
            wait.until(lambda _: js('return arguments[0].getBoundingClientRect().right <= innerWidth', close))
            wait_for_replacement(driver, wait, old_content)
            assert active() == close
            assert js('return arguments[0].scrollHeight > arguments[0].clientHeight', find('.activity-list'))
            transport.plan(hold=True)
            before = transport.started
            focused = js('''const list = document.querySelector('.activity-list');
                    list.scrollTop = 360;
                    const box = list.getBoundingClientRect();
                    const item = [...list.querySelectorAll('[data-activity-action]')].find(el => {
                      const r = el.getBoundingClientRect(); return r.top > box.top + 10 && r.bottom < box.bottom - 10;
                    }); item.focus({preventScroll:true}); return item;''')

            def poll_preserves_action(focused, before, *, scrolled=False):
                action = focused.get_attribute('data-activity-action')
                scroll_top = js('return arguments[0].scrollTop', find('.activity-list'))
                if scrolled:
                    assert scroll_top > 0
                wait.until(lambda _: transport.started > before)
                transport.gate.set()
                wait_for_replacement(driver, wait, focused)
                wait.until(lambda _: active().get_attribute('data-activity-action') == action)
                assert abs(js('return arguments[0].scrollTop', find('.activity-list')) - scroll_top) <= 1
                return scroll_top

            poll_preserves_action(focused, before, scrolled=True)
            checks.append('An actual automatic poll replaces data while preserving the focused surviving record action and list scroll')

            transport.plan(hold=True)
            before = transport.started
            answers = [row for row in driver.all_css('.activity-item')
                if 'Focused answer' in row.text]
            assert len(answers) == 3
            assert len({row.get_attribute('href') for row in answers}) == 1
            assert len({row.get_attribute('data-activity-action') for row in answers}) == 3
            focused = answers[1]
            detail = focused.text
            js('arguments[0].scrollIntoView({block:"center",behavior:"instant"}); arguments[0].focus({preventScroll:true})', focused)
            scroll_top = poll_preserves_action(focused, before)
            assert active().text == detail
            checks.append('Three answer jobs share a destination; polling preserves focus on the second distinct record and its scroll position')

            transport.plan(status=503)
            focused = active()
            wait.until(lambda _: 'Updates paused' in find('[data-activity-updated]').text)
            assert active() == focused
            assert abs(js('return arguments[0].scrollTop', find('.activity-list')) - scroll_top) <= 1
            active().send_keys(Keys.ESCAPE)
            assert active() == toggle
            assert drawer.get_attribute('aria-hidden') == 'true'
            checks.append('A failed automatic poll keeps existing actions, focus and scroll; Escape restores the opener')

            transport.plan(hold=True)
            before = transport.started
            toggle.click()
            wait.until(lambda _: js('return arguments[0].getBoundingClientRect().right <= innerWidth', close))
            wait.until(lambda _: transport.started > before)
            scrim = find('[data-activity-scrim]')
            ActionChains(driver).move_to_element_with_offset(scrim, -250, 0).click().perform()
            wait.until(lambda _: active() == toggle)
            old_content = find('[data-activity-content]')
            transport.gate.set()
            wait_for_replacement(driver, wait, old_content)
            assert active() == toggle
            checks.append('Clicking the scrim closes a pending refresh and the eventual response leaves focus on the opener')

            # Pointer activation need not focus buttons in every browser.
            transport.plan()
            js('document.activeElement.blur(); arguments[0].click()', toggle)
            wait.until(lambda _: active() == close)
            ActionChains(driver).send_keys(Keys.ESCAPE).perform()
            assert active() == toggle
            checks.append('Opening with no focused control still restores the Activity trigger when closed')

            # A replaced opener must never strand focus in the hidden drawer.
            transport.plan()
            toggle.click()
            wait.until(lambda _: js('return arguments[0].getBoundingClientRect().right <= innerWidth', close))
            js('arguments[0].remove()', toggle)
            close.click()
            assert active() == find('#main-content')
            checks.append('If the opener disappears, closing returns focus to main content instead of a detached control')
            driver.execute_cdp_cmd('Emulation.setScriptExecutionDisabled', {'value': True})
            driver.go(f'/matters/{matter.slug}/notebook')
            assert not driver.all_css('.matter-section-disclosure')
            ActionChains(driver).send_keys(Keys.TAB).perform()
            assert active() == find('.skip-link')
            active().send_keys(Keys.ENTER)
            assert active() == find('#main-content')
            checks.append('With page JavaScript disabled, the first Tab reaches Skip to main content and Enter focuses its rendered main target')
            report.update(passed=True, browser='Chrome for Testing', viewport='1024x768',
                commit=revision(),
                unrun_checks=['Safari/WebKit', 'screen reader announcements'])
    print(json.dumps(report, indent=2))

if __name__ == '__main__':
    main()
