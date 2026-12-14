#!/usr/bin/env python3
"""Exercise on-demand cited context with synthetic saved answers in Chrome.

The controlled answer client and retrieval population test persistence and UI
behavior, not model quality. TXT sources and a silent PCM carrier use real
ingestion; the deterministic transcript does not evaluate speech recognition.
"""
from browser_acceptance.runtime import ACTOR, By, Keys, Select, arguments, inspect_saved, scratch
from browser_navigation import wait_for_replacement
import asyncio
import json
import time
from urllib.parse import parse_qs, urlparse
from fastapi.responses import PlainTextResponse
from tests.answer_scenarios import (
    CONTROL_TEXT, METADATA_LOCATION, METADATA_NAME, MARKUP, PRESENTED_CONTROL_TEXT,
    PRESENTED_METADATA_LOCATION, PRESENTED_METADATA_NAME, RECOLLECTION, SOURCES, STATEMENTS, app_at, seed,
)

def main():
    args = arguments()
    with scratch() as temporary:
        runtime = temporary / 'runtime'
        seeded = seed(runtime)
        app = app_at(runtime)
        context_reads = []
        network = dict(fail_next=False, hold_next=False, holding=False)

        @app.middleware('http')
        async def synthetic_network_control(request, call_next):
            if '/cited-context/' in request.url.path:
                context_reads.append((request.url.path, request.query_params.get('format', 'html')))
                if network['fail_next']:
                    network['fail_next'] = False
                    return PlainTextResponse('Synthetic temporary failure', status_code=503)
                if network['hold_next']:
                    network['hold_next'] = False
                    network['holding'] = True
                    deadline = time.monotonic() + 10
                    while network['holding'] and time.monotonic() < deadline:
                        await asyncio.sleep(.02)
                    network['holding'] = False
            return await call_next(request)

        def journey(driver, record):
            prefix = f'/matters/{seeded["slug"]}'
            conversation_path = prefix + '?conversation=' + seeded['conversations'][0]
            try:
                wait = driver.wait

                def cards(root=None):
                    return (root or driver).find_elements(By.CSS_SELECTOR, '[data-cited-context]')

                def summary(card):
                    return card.find_element(By.TAG_NAME, 'summary')

                def excerpt(card):
                    return card.find_element(By.CSS_SELECTOR, '[data-context-excerpt]')

                def open_card(card, key=Keys.ENTER):
                    summary(card).send_keys(key)
                    wait.until(lambda _: card.get_attribute('open') is not None)
                    wait.until(lambda _: excerpt(card).is_displayed() and bool(excerpt(card).text))

                def context_json(path):
                    return driver.execute_async_script('''
                        const done = arguments[arguments.length - 1];
                        fetch(arguments[0] + '?format=json', {cache: 'no-store', credentials: 'same-origin'})
                            .then(response => {
                                if (!response.ok) throw new Error('Synthetic context API request failed');
                                return response.json();
                            }).then(done, error => done({error: String(error)}));
                    ''', path)

                def no_overflow():
                    assert driver.execute_script('return document.documentElement.scrollWidth <= innerWidth'), 'Page overflows horizontally'
                    assert driver.execute_script('return [...document.querySelectorAll("[data-cited-context][open]")].every(e => e.scrollWidth <= e.clientWidth + 1)'), 'Comparison overflows horizontally'
                    assert driver.execute_script('return [...document.querySelectorAll(".workspace-main, .assistant-thread")].every(e => e.scrollWidth <= e.clientWidth + 1)'), 'Review pane overflows horizontally'

                def tab_to(selector, limit=180):
                    for _ in range(limit):
                        active = driver.switch_to.active_element
                        if driver.execute_script('return arguments[0].matches(arguments[1])', active, selector):
                            return active
                        active.send_keys(Keys.TAB)
                    raise AssertionError('Control is not keyboard reachable: ' + selector)

                def unobstructed(element):
                    return driver.execute_script('''const box = arguments[0].getBoundingClientRect();
                        const x = box.left + box.width / 2, y = box.top + box.height / 2;
                        const hit = document.elementFromPoint(x, y);
                        return x >= 0 && x < innerWidth && y >= 0 && y < innerHeight &&
                            (hit === arguments[0] || arguments[0].contains(hit));''', element)

                driver.go(conversation_path)
                assert len(cards()) == 4, 'Every claim and limitation citation needs its own comparison'
                assert not context_reads, 'Collapsed comparisons must not request excerpts'
                assert all(not excerpt(card).text for card in cards())
                record('Four distinct claim and limitation comparisons start collapsed without fetching or retaining excerpts')

                # Reach the first native disclosure from the document's initial focus.
                focus = tab_to('[data-cited-context] > summary')
                network['fail_next'] = True
                focus.send_keys(Keys.ENTER)
                first = cards()[0]
                retry = wait.until(lambda _: first.find_element(By.CSS_SELECTOR, '[data-context-retry]')
                                   if first.find_element(By.CSS_SELECTOR, '[data-context-retry]').is_displayed() else None)
                assert not excerpt(first).text
                tab_to('[data-context-retry]', limit=15)
                network['hold_next'] = True
                retry.send_keys(Keys.ENTER)
                wait.until(lambda _: network['holding'])
                assert 'Checking access' in first.find_element(By.CSS_SELECTOR, '[data-context-status]').text
                assert not excerpt(first).text
                network['holding'] = False
                wait.until(lambda _: excerpt(first).is_displayed() and bool(excerpt(first).text))
                record('Native Tab and Enter open the comparison; a temporary failure exposes reachable retry and loading status')

                long_excerpt = excerpt(first)
                displayed = long_excerpt.get_attribute('textContent')
                expected = SOURCES[0][:6_000].replace(CONTROL_TEXT, PRESENTED_CONTROL_TEXT)
                assert displayed == expected and len(displayed) == 6_000
                assert displayed.endswith('😀'), 'The prefix must not split a supplementary character'
                assert CONTROL_TEXT not in displayed and PRESENTED_CONTROL_TEXT in displayed
                assert MARKUP in displayed
                assert not long_excerpt.find_elements(By.CSS_SELECTOR, 'script, img')
                assert driver.execute_script('return window.syntheticInjection !== true')
                assert len(context_reads) == 2
                # Fetch the structured response independently of its DOM projection:
                # controls and the full-unit digest must retain the saved source basis.
                raw_context = context_json(first.get_attribute('data-context-url'))
                assert raw_context.get('state') == 'available', raw_context
                assert raw_context['excerpt'] == seeded['exact_excerpt'] == SOURCES[0][:6_000]
                assert CONTROL_TEXT in raw_context['excerpt'] and CONTROL_TEXT not in displayed
                assert raw_context['excerpt_digest'] == seeded['exact_digest']
                assert raw_context['excerpt_digest'] == seeded['payload']['claims'][0]['citations'][0]['excerpt_digest']
                for card, statement in zip(cards()[1:], STATEMENTS[1:], strict=True):
                    open_card(card, Keys.SPACE)
                    assert statement in excerpt(card).text
                assert len({card.find_element(By.CSS_SELECTOR, '[data-context-source]').text for card in cards()}) == 4
                record('Each source context remains separate; Space opens disclosures, long text is bounded, controls keep word boundaries, Unicode stays intact, raw context and digest stay exact, and source markup is escaped')

                long_excerpt.send_keys(Keys.HOME)
                before_scroll = driver.execute_script('return arguments[0].scrollTop', long_excerpt)
                long_excerpt.send_keys(Keys.PAGE_DOWN)
                wait.until(lambda _: driver.execute_script('return arguments[0].scrollTop', long_excerpt) > before_scroll)
                long_excerpt.send_keys(Keys.TAB)
                assert driver.switch_to.active_element == first.find_element(By.CSS_SELECTOR, '[data-context-source-link]')
                assert driver.switch_to.active_element.is_displayed()
                no_overflow()
                driver.execute_script('arguments[0].scrollIntoView({block:"start",behavior:"instant"})', first)
                driver.screenshot('cited-context-desktop.png')
                record('Keyboard users can scroll the bounded long excerpt and reach its full-source link on desktop')

                for width in (390, 320):
                    driver.viewport(width, 844)
                    no_overflow()
                    summary(first).send_keys(Keys.ENTER)
                    open_card(first)
                    long_excerpt = excerpt(first)
                    long_excerpt.send_keys(Keys.PAGE_DOWN)
                    long_excerpt.send_keys(Keys.TAB)
                    assert driver.switch_to.active_element == first.find_element(By.CSS_SELECTOR, '[data-context-source-link]')
                    assert driver.switch_to.active_element.is_displayed()
                    no_overflow()
                    wait.until(lambda _: unobstructed(driver.switch_to.active_element), 'Focused source link is obscured')
                    driver.execute_script('arguments[0].scrollIntoView({block:"start",behavior:"instant"})', first)
                    no_overflow()
                    driver.screenshot(f'cited-context-{width}.png')
                fallback = first.get_attribute('data-context-url')
                first.find_element(By.CSS_SELECTOR, '[data-context-source-link]').send_keys(Keys.ENTER)
                wait.until(lambda _: '/sources/' in driver.current_url)
                assert STATEMENTS[0] in driver.body()
                record('Expanded comparisons fit 390- and 320-pixel widths; the unobstructed keyboard link opens the full current source')

                metadata_context = context_json(seeded['metadata_path'])
                assert metadata_context['state'] == 'unavailable'
                assert metadata_context['source_name'] == METADATA_NAME
                assert metadata_context['location'] == METADATA_LOCATION
                assert metadata_context['excerpt_digest'] == seeded['exact_digest']
                assert not metadata_context['excerpt'] and not metadata_context['source_href']
                driver.execute_cdp_cmd('Emulation.setScriptExecutionDisabled', {'value': True})
                driver.go(fallback)
                assert STATEMENTS[0] in driver.body()
                assert '&lt;script&gt;window.syntheticInjection=true&lt;/script&gt;' in driver.page_source
                assert not driver.all_css('img[src="x"]')
                assert driver.css('.cited-context-excerpt').get_attribute('textContent') == expected
                assert driver.all_css('main.cited-context-page h2')[1].get_attribute('textContent') == (
                    raw_context['source_name'] + ' · ' + raw_context['location'])
                assert [item.get_attribute('textContent') for item in driver.all_css('main.cited-context-page details code')] == [raw_context['source_version_id'], seeded['exact_digest']]
                driver.go(seeded['metadata_path'])
                assert driver.all_css('main.cited-context-page h2')[1].get_attribute('textContent') == (
                    PRESENTED_METADATA_NAME + ' · ' + PRESENTED_METADATA_LOCATION)
                assert not driver.all_css('.cited-context-excerpt')
                saved_metadata = app.state.workbench.workspace.messages(
                    app.state.workbench.matter(seeded['slug'], ACTOR).matter_id, seeded['metadata_conversation'])[-1]
                assert saved_metadata.message_id == seeded['metadata_message']
                assert saved_metadata.payload == seeded['metadata_payload']
                driver.execute_cdp_cmd('Emulation.setScriptExecutionDisabled', {'value': False})
                record('The direct comparison page projects excerpts and historical display metadata without JavaScript, escapes markup, and preserves raw JSON, digest and saved citation basis')

                driver.execute_cdp_cmd('Emulation.clearDeviceMetricsOverride', {})
                # Full-source navigation can remember its default chat; reset only
                # this synthetic origin's preferences so the next explicit choice
                # changes the selected conversation rather than selecting it again.
                driver.execute_script('localStorage.clear()')
                driver.go(prefix + '/notebook?conversation=' + seeded['conversations'][0])
                dock = driver.css('[data-assistant-dock]')
                if not driver.css('[data-assistant-conversation-picker]').is_displayed():
                    driver.css('[data-assistant-expand]').send_keys(Keys.ENTER)
                before_requests = len(context_reads)
                Select(driver.css('[data-assistant-conversation-picker]')).select_by_value(seeded['conversations'][1])
                wait_for_replacement(driver, wait, dock)
                dock = driver.css('[data-assistant-dock]')
                assert len(cards(dock)) == 4
                assert len(context_reads) == before_requests
                open_card(cards(dock)[2], Keys.SPACE)
                assert STATEMENTS[2] in excerpt(cards(dock)[2]).text
                no_overflow()
                driver.screenshot('cited-context-assistant.png')
                record('Switching saved chats replaces the assistant fragment and preserves all lazily loaded comparison controls')

                for width in (390, 320):
                    driver.viewport(width, 844)
                    # A breakpoint change updates the saved assistant display state.
                    # Let its media-query callback and layout finish before deciding
                    # whether the native keyboard expansion is needed.
                    driver.execute_async_script('const done = arguments[arguments.length - 1]; requestAnimationFrame(() => requestAnimationFrame(() => done()));')
                    if not summary(cards(dock)[0]).is_displayed():
                        driver.css('[data-assistant-expand]').send_keys(Keys.ENTER)
                    wait.until(lambda _: summary(cards(dock)[0]).is_displayed())
                    long_card = cards(dock)[0]
                    if long_card.get_attribute('open') is not None:
                        summary(long_card).send_keys(Keys.ENTER)
                    open_card(long_card)
                    long_excerpt = excerpt(long_card)
                    long_excerpt.send_keys(Keys.PAGE_DOWN)
                    long_excerpt.send_keys(Keys.TAB)
                    assert driver.switch_to.active_element == long_card.find_element(By.CSS_SELECTOR, '[data-context-source-link]')
                    wait.until(lambda _: unobstructed(driver.switch_to.active_element), 'Assistant source link is obscured')
                    no_overflow()
                    driver.screenshot(f'cited-context-assistant-{width}.png')
                record('The replaced assistant comparison fits 390 and 320 pixels, with independently scrollable excerpt and unobstructed keyboard source link')

                driver.execute_cdp_cmd('Emulation.clearDeviceMetricsOverride', {})
                driver.go(conversation_path)
                first = cards()[0]
                open_card(first)
                summary(first).send_keys(Keys.ENTER)
                bench = app.state.workbench
                matter = bench.matter(seeded['slug'], ACTOR)
                store = bench.source_store(matter)
                with store.mutation_guard():
                    document = store.get(seeded['document_id'])
                    document.version_id = 'f' * 32
                    store._save()
                    bench._sync_source_catalog(matter, tuple(store.documents.values()))
                before_requests = len(context_reads)
                summary(first).send_keys(Keys.SPACE)
                wait.until(lambda _: len(context_reads) > before_requests)
                wait.until(lambda _: not excerpt(first).is_displayed() and
                           'Checking access' not in first.find_element(By.CSS_SELECTOR, '[data-context-status]').text)
                assert not excerpt(first).get_attribute('textContent')
                assert not first.find_element(By.CSS_SELECTOR, '[data-context-source-link]').is_displayed()
                open_card(cards()[1])
                assert STATEMENTS[1] in excerpt(cards()[1]).text
                saved = bench.workspace.messages(matter.matter_id, seeded['conversations'][1])[-1]
                assert saved.payload == seeded['payload']
                driver.execute_script('arguments[0].scrollIntoView({block:"start",behavior:"instant"})', first)
                driver.screenshot('cited-context-changed.png')
                record('Reopening revalidates the historical version, clears changed context, leaves sibling citations usable and preserves stored answers')

                answer_anchor = '#answer-support-' + seeded['transcript_message']
                transcript_path = prefix + '?conversation=' + seeded['transcript_conversation']
                driver.go(transcript_path + answer_anchor)
                transcript_card = next(card for card in cards()
                    if '/messages/' + seeded['transcript_message'] + '/' in card.get_attribute('data-context-url'))
                open_card(transcript_card)
                assert RECOLLECTION in excerpt(transcript_card).text
                comparison_path = transcript_card.get_attribute('data-context-url')
                source_link = transcript_card.find_element(By.CSS_SELECTOR, '[data-context-source-link]')
                source_url = urlparse(source_link.get_attribute('href'))
                source_query = parse_qs(source_url.query)
                assert source_query.get('start_ms') == ['500']
                assert source_url.fragment == 'segment-1'
                assert source_query.get('entity_return_to') == [transcript_path + answer_anchor]
                source_link.send_keys(Keys.ENTER)
                wait.until(lambda _: driver.all_css('[data-media-review]'))
                assert driver.css('[data-media-review]').get_attribute('data-start-ms') == '500'
                assert urlparse(driver.current_url).fragment == 'segment-1'
                wait.until(lambda _: driver.execute_script('''const player=document.querySelector('[data-media-player]');
                    return player && player.readyState >= 1 && Math.abs(player.currentTime-.5) < .02;'''))
                collapse = driver.all_css('[data-assistant-collapse]')
                if collapse and collapse[0].is_displayed():
                    collapse[0].send_keys(Keys.ENTER)
                segment = driver.by_id('segment-1')
                assert segment.get_attribute('data-start-ms') == '500'
                wait.until(lambda _: RECOLLECTION in ' '.join(segment.text.split()))
                driver.screenshot('cited-context-transcript-moment.png')
                record('A real synthetic WAV and saved transcript citation open the current viewer at the cited 500ms moment and segment anchor')

                return_link = driver.find_element(By.LINK_TEXT, 'Return to review context')
                assert urlparse(return_link.get_attribute('href')).fragment == answer_anchor[1:]
                return_link.send_keys(Keys.ENTER)
                wait.until(lambda _: urlparse(driver.current_url).fragment == answer_anchor[1:])
                wait.until(lambda _: unobstructed(driver.by_id(answer_anchor[1:])),
                    'The source return did not reveal the compared answer')
                assert driver.by_id('answer-support-' + seeded['newer_message'])
                driver.go(comparison_path)
                return_answer = driver.find_element(By.LINK_TEXT, 'Return to answer')
                assert urlparse(return_answer.get_attribute('href')).fragment == answer_anchor[1:]
                return_answer.send_keys(Keys.ENTER)
                wait.until(lambda _: urlparse(driver.current_url).fragment == answer_anchor[1:])
                wait.until(lambda _: unobstructed(driver.by_id(answer_anchor[1:])),
                    'The comparison return did not reveal the compared answer')
                driver.screenshot('cited-context-answer-return.png')
                record('Both the full-source return and comparison-page return select the exact historical answer even after a newer response exists')

            except Exception:
                print(json.dumps(driver.execute_script('''const pane=document.activeElement.closest('.assistant-thread') || document.scrollingElement;
                        const composer=document.querySelector('.composer-wrap, .assistant-composer');
                        const rect=e => e ? ({x:e.getBoundingClientRect().x,y:e.getBoundingClientRect().y,
                            width:e.getBoundingClientRect().width,height:e.getBoundingClientRect().height}) : null;
                        return {focus:rect(document.activeElement),composer:rect(composer),pane:rect(pane),
                            scrollTop:pane?.scrollTop,clientHeight:pane?.clientHeight,
                            scrollPadding:pane&&getComputedStyle(pane).scrollPaddingBottom,
                            paneWidth:pane&&[pane.clientWidth,pane.scrollWidth],
                            overflowing:pane?[...pane.querySelectorAll('*')].filter(e=>e.clientWidth>1 && e.scrollWidth>e.clientWidth+1)
                                .slice(0,12).map(e=>({tag:e.tagName,classes:e.className,width:e.clientWidth,scroll:e.scrollWidth})):[]};''')), flush=True)
                raise
            finally:
                network['holding'] = False
        inspect_saved(app, args, journey, stale=True)

if __name__ == '__main__':
    main()
