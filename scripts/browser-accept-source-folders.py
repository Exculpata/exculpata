#!/usr/bin/env python3
"""Synthetic folder navigation through Chrome and disposable loopback state."""
from browser_acceptance.runtime import ACTOR, Browser, By, Keys, Select, arguments, scratch
from browser_navigation import refresh_page, wait_for_replacement
from urllib.parse import parse_qs, urlparse
from browser_acceptance.production import Library, foreign_matter, run_preview, work_product

def main():
    args = arguments()
    with scratch() as root:
        folder = root / 'Generated collection'
        fixtures = {
            'North/report.txt': b'Synthetic copper journal: the north vehicle arrived at noon.\n',
            'North/Sub/notes.txt': b'Synthetic nested northern interview notes.\n',
            'Northwest/report.txt': b'Synthetic northwest distinct source.\n',
            'South/report.txt': b'Synthetic southern distinct source.\n',
            'North-reference.txt': b'Synthetic root reference distinct source.\n',
            'Café/证据/report.txt': b'Synthetic unicode folder source.\n',
            '100%_batch/memo.txt': b'Synthetic literal punctuation folder source.\n',
        }
        for relative, body in fixtures.items():
            path = folder / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)

        def review(driver: Browser, bench, matter, downloads, checked):
            wait, prefix = driver.wait, f"/matters/{matter.slug}"
            ready = driver.ready

            go, click = driver.replace, driver.activate
            library = Library(driver, bench, matter)

            def child(name):
                filters = driver.css('.source-filter-panel')
                if not filters.get_attribute('open'):
                    click(filters.find_element(By.TAG_NAME, 'summary'), False)
                link = next(a for a in driver.all_css('.source-folder-list a')
                    if a.find_element(By.TAG_NAME, 'span').text == name)
                click(link)

            rows = library.rows

            library.upload(folder, "Synthetic source-folders collection", count=7, folder=True)
            library.show()
            child('Generated collection')
            assert len(rows()) == 7
            child('North')
            assert len(rows()) == 2
            assert all('Generated collection/North' in row.text for row in rows())
            assert 'Northwest' not in driver.css('.source-library-table').text
            north_url = driver.current_url
            child('Sub')
            assert len(rows()) == 1 and 'notes.txt' in rows()[0].text
            old = driver.find_element(By.TAG_NAME, 'html')
            refresh_page(driver, wait)
            wait_for_replacement(driver, wait, old)
            assert len(rows()) == 1
            click('.source-folder-parent')
            assert len(rows()) == 2
            driver.back()
            wait.until(lambda d: parse_qs(urlparse(d.current_url).query).get('folder') == ['Generated collection/North/Sub'])
            ready()
            assert len(rows()) == 1
            go(urlparse(north_url).path + '?' + urlparse(north_url).query)
            checked('Actual nested upload, exact sibling boundaries, reload, parent and browser back')

            # Reuse existing staff group actions; no second organization model.
            group = library.group("Generated northern review")
            library.show(folder="Generated collection/North", source_set=group.source_set_id, status="ready")
            assert len(rows()) == 2
            Select(driver.css('.source-library-filters select[name=sort]')).select_by_value('name')
            click('.source-library-filters button')
            query = parse_qs(urlparse(driver.current_url).query)
            assert query['folder'] == ['Generated collection/North']
            assert query['source_set'] == [group.source_set_id] and query['status'] == ['ready']
            assert len(rows()) == 2 and bench.workspace.source_set(matter.matter_id, group.source_set_id).source_count == 2
            checked('Existing bulk source-set creation and Apply preserve folder, source set and status')

            click('.source-open-action')
            if driver.css('[data-review-queue-toggle]').get_attribute("aria-expanded") != "true":
                click('[data-review-queue-toggle]', False)
            source_links = driver.all_css('[data-source-browser] nav[aria-label="Source list"] li a')
            assert len(source_links) == 2
            assert source_links[0].get_attribute('aria-current') == 'page'
            active = source_links[0]
            for key, index in ((Keys.ARROW_DOWN, 1), (Keys.HOME, 0), (Keys.END, 1)):
                active.send_keys(key)
                active = driver.switch_to.active_element
                assert active == source_links[index]
            old = driver.find_element(By.TAG_NAME, 'html')
            driver.switch_to.active_element.send_keys(Keys.ENTER)
            wait_for_replacement(driver, wait, old)
            assert 'nested northern interview notes' in driver.body()
            assert driver.css('[data-source-browser] a[aria-current]').text.startswith('notes.txt')
            assert driver.css('.review-sequence .next.disabled').is_displayed()

            def capture(selector, name):
                for width in (1440, 390):
                    driver.set_window_size(width, 1000)
                    if width == 390 and driver.css('[data-rail-toggle]').get_attribute('aria-expanded') == 'true':
                        click('[data-rail-toggle]', False)
                    wait.until(lambda d: not d.execute_script('return document.getAnimations().some(a => a.playState === "running")'))
                    panel = driver.css(selector)
                    driver.execute_script('arguments[0].scrollIntoView({block:"start",behavior:"instant"});window.scrollBy(0,-75);', panel)
                    assert driver.execute_script('return document.documentElement.scrollWidth <= innerWidth')
                    driver.screenshot(f'synthetic-{name}-{width}.png')
                driver.set_window_size(1440, 1000)

            capture("[data-source-browser]", "continuous")
            click('.review-sequence .previous')
            assert 'north vehicle arrived at noon' in driver.body()
            click('[data-source-browser] > a')
            query = parse_qs(urlparse(driver.current_url).query)
            assert query['folder'] == ['Generated collection/North']
            assert query['source_set'] == [group.source_set_id] and query['status'] == ['ready']
            assert query['sort'] == ['name'] and len(rows()) == 2
            checked('Continuous source list, keyboard focus and Enter, previous/next boundaries, retained filters and responsive viewer')

            capture("[data-source-folder-nav]", "folders")
            checked('Desktop and narrow layout retain visible folder navigation without horizontal overflow')

            for folders, expected in ((("Café", "证据"), "Synthetic unicode folder source."),
                                      (("100%_batch",), "Synthetic literal punctuation folder source.")):
                library.show()
                for name in ("Generated collection", *folders):
                    child(name)
                assert len(rows()) == 1
                click(".source-open-action")
                assert expected in driver.body()
            checked('Unicode and percent/underscore folder links open their exact source passages')

            go(prefix + '/home')
            driver.by_id('one-box-question').send_keys('"copper journal"')
            click('[data-one-box-form] button[type=submit]')
            click('.find-open-source')
            assert 'the north vehicle arrived at noon' in driver.body()
            go(prefix + '?q=copper+journal')
            click('.open-support-link', False)
            wait.until(lambda d: 'the north vehicle arrived at noon' in d.css('[data-support-pane], #support-pane').text)
            click('.support-save-button')
            wait.until(lambda _: len(bench.workspace.all_notebook_items(matter.matter_id, ACTOR)) == 1)
            checked('Normal search opens exact northern source support and saves it to case notes')

            foreign = foreign_matter(bench, 'Generated foreign folder canary')
            go(f'/matters/{foreign.slug}/setup?folder=Generated')
            assert 'Generated foreign folder canary' not in driver.body()
            go(prefix + '/setup?folder=Unknown')
            assert len(rows()) == 0 and driver.css('.source-folder-parent').is_displayed()
            checked('Foreign matter stays inaccessible; unknown folder has an empty view and parent recovery')

            with work_product(driver, prefix, downloads) as archive:
                assert 'the north vehicle arrived at noon' in archive.read('notebook/matter-notebook.md').decode()
                assert not any(name.startswith('originals/') for name in archive.namelist())
                assert all(archive.read(name) not in fixtures.values() for name in archive.namelist() if not name.endswith('/'))

        run_preview(args, root, 'Synthetic folder acceptance', review,
                    {folder / relative: body for relative, body in fixtures.items()},
                    'Final browser bundle retains source-supported notes; deliberate close preserves every external original')

if __name__ == "__main__":
    main()
