#!/usr/bin/env python3
"""Synthetic separate upload occurrences through Chrome and disposable loopback state."""
from browser_acceptance.runtime import ACTOR, Browser, By, Select, arguments, scratch
from browser_navigation import evidence_passage, pin_evidence, refresh_page
import argparse
import json
from urllib.parse import urlencode
from browser_acceptance.production import Library, foreign_matter, run_preview, work_product

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--verify-byte-matches', action='store_true')
    args = arguments(parser=parser)
    with scratch() as root:
        bodies = [b'Synthetic copper journal: the first vehicle arrived at noon.\n',
                  b'Synthetic copper journal: the first vehicle arrived at noon.\n',
                  b'Synthetic silver journal: the later vehicle arrived at dusk.\n']
        originals = []
        for index, body in enumerate(bodies):
            path = root / f'Generated-{index + 1}' / 'Records' / 'report.txt'
            path.parent.mkdir(parents=True)
            path.write_bytes(body)
            originals.append(path)

        def review(driver: Browser, bench, matter, downloads, checked):
            wait, prefix = driver.wait, f"/matters/{matter.slug}"

            go, click = driver.replace, driver.activate
            library = Library(driver, bench, matter)

            rows = library.rows

            from case_intelligence.intake_receipts import IntakeReceipts
            receipts = IntakeReceipts(bench.workspace)
            documents = []
            collections = []
            for index, original in enumerate(originals):
                title = f'Generated production {index + 1}'
                library.upload(original.parent, title, folder=True, total=index + 1)
                receipt = receipts.recent(matter.matter_id, ACTOR)[0]
                assert receipt['collection_name'] == title and receipt['counts']['searchable'] == 1
                click('[data-intake-receipt-open]')
                click(driver.find_element(By.LINK_TEXT, 'Open source'))
                assert bodies[index].decode().strip() in driver.body()
                collection = next(c for c in bench.workspace.source_collections(matter.matter_id) if c.name == title)
                listing = bench.source_library(matter, collection_id=collection.collection_id)
                assert listing.total == 1
                documents.append(bench.source_store(matter).get(listing.items[0].document_id))
                collections.append(collection)
            assert len({d.document_id for d in documents}) == 3
            assert len({d.version_id for d in documents}) == 3
            assert {d.relative_path for d in documents} == {'Records/report.txt'}
            checked('Three real folder confirmations retain separate same-path occurrences for equal and differing bytes')
            library.show()
            assert len(rows()) == 3
            assert all(c.name in driver.css('.source-library-table').text for c in collections)
            driver.screenshot('synthetic-separate-productions.png')
            for collection, body in zip(collections, bodies, strict=True):
                library.show(collection=collection.collection_id)
                assert len(rows()) == 1
                click('.source-open-action')
                assert body.decode().strip() in driver.body()
            checked('Each collection contains its own exact source and each receipt opens the matching received version')

            if args.verify_byte_matches:
                library.show(collection=collections[0].collection_id)
                assert len(rows()) == 1
                click('[data-source-byte-matches]')
                assert len(rows()) == 2  # Deliberate comparison crosses collections.
                assert collections[2].name not in driver.css('.source-library-table').text
                assert all(d.digest not in driver.page_source for d in documents)
                refresh_page(driver, wait)
                assert len(rows()) == 2
                Select(driver.find_element(By.NAME, 'matching_only')).select_by_value('true')
                click('.source-library-filters button[type=submit]')
                assert len(rows()) == 2 and 'same_content=' in driver.current_url
                click('[data-source-folder-nav] li a')
                assert len(rows()) == 2 and 'same_content=' in driver.current_url
                for width in (1440, 430):
                    driver.set_window_size(width, 1000)
                    if width < 901:
                        assert not driver.css('[data-matter-rail]').is_displayed()
                    assert driver.execute_script('return document.documentElement.scrollWidth <= innerWidth + 2')
                    assert 'identical bytes' in driver.css('[data-source-byte-comparison]').text
                    driver.execute_script('arguments[0].scrollIntoView({block:"start",behavior:"instant"});', driver.css('[data-source-byte-comparison]'))
                    driver.screenshot(f'synthetic-byte-comparison-{width}.png')
                    driver.execute_script('arguments[0].scrollIntoView({block:"start",behavior:"instant"});', driver.css('.source-library-table'))
                    assert all('files with identical bytes' in row.text for row in rows())
                    driver.screenshot(f'synthetic-byte-match-rows-{width}.png')
                driver.set_window_size(1440, 1000)
                byte_group = library.group("Generated identical byte review")
                assert byte_group.source_count == 2
                assert len(rows()) == 2 and 'same_content=' in driver.current_url
                library.show(source_set=byte_group.source_set_id)
                assert len(rows()) == 2
                click('.source-open-action')
                assert bodies[0].decode().strip() in driver.body()
                checked('Identical-byte comparison crosses collections and survives reload, filters, folder navigation, source grouping and exact source opening at desktop and narrow widths')

            library.show(collection=collections[0].collection_id)
            group = library.group("Generated first production review")
            query = '/exact-search?' + urlencode({'q': 'copper journal', 'advanced': 1, 'source_set': group.source_set_id})
            go(prefix + query)
            assert len(driver.all_css('.find-document')) == 1
            click('.find-document [data-evidence-drawer-link]', False)
            pin_evidence(driver, wait, 'the first vehicle arrived at noon')
            assert len(bench.workspace.all_notebook_items(matter.matter_id, ACTOR)) == 1
            checked('A source set selects one production occurrence and normal search saves its exact support to case notes')

            library.show(collection=collections[1].collection_id)
            assert len(rows()) == 1
            click('.source-table-row .remove-action')
            assert documents[0].document_id in bench.source_store(matter).documents
            assert documents[1].document_id not in bench.source_store(matter).documents
            assert documents[2].document_id in bench.source_store(matter).documents
            assert bench.workspace.source_set(matter.matter_id, group.source_set_id).source_count == 1
            go(prefix + query)
            click('.find-document [data-evidence-drawer-link]', False)
            evidence_passage(driver, 'the first vehicle arrived at noon')
            assert len(bench.workspace.all_notebook_items(matter.matter_id, ACTOR)) == 1
            checked('Removing one equal-content occurrence preserves the other source, its review group and saved support')
            if args.verify_byte_matches:
                removed_token = bench.source_store(matter).action_token(documents[1])
                library.show(same_content=removed_token)
                assert len(rows()) == 0 and 'comparison is unavailable' in driver.body()
                click('[data-source-byte-comparison] a')
                assert len(rows()) == 2 and not driver.all_css('[data-source-byte-matches]')
                checked('Removing a comparison reference gives an empty recoverable view and removes obsolete copy counts')

            foreign = foreign_matter(bench, 'Generated foreign occurrence canary')
            foreign_store = bench.source_store(foreign)
            import io
            hidden, _ = foreign_store.store_stream('report.txt', 'text/plain', io.BytesIO(b'Generated foreign source canary.\n'))
            go(f'/matters/{foreign.slug}/sources/{foreign_store.action_token(hidden)}')
            assert 'Generated foreign source canary.' not in driver.body()
            assert len(bench.source_store(matter).documents) == 2
            checked('An equal-basename foreign-matter source stays inaccessible')
            if args.verify_byte_matches:
                library.show(same_content=foreign_store.action_token(hidden))
                assert len(rows()) == 0 and 'comparison is unavailable' in driver.body()
                assert 'Generated foreign source canary.' not in driver.page_source
                checked('A foreign-matter comparison token cannot disclose sources or broaden the list')

            with work_product(driver, prefix, downloads) as archive:
                selected = [json.loads(archive.read(name)) for name in archive.namelist()
                            if name.startswith('intake/') and name.endswith('.json')]
                assert {r['collection_name'] for r in selected} == {c.name for c in collections}
                assert all(r['counts']['received'] == 1 for r in selected)
                removed = next(r for r in selected if r['collection_name'] == collections[1].name)
                assert removed['counts']['unavailable'] == 1
                assert 'the first vehicle arrived at noon' in archive.read('notebook/matter-notebook.md').decode()
                assert not any(name.startswith('originals/') for name in archive.namelist())
                assert all(archive.read(name) not in bodies for name in archive.namelist() if not name.endswith('/'))

        run_preview(args, root, 'Synthetic production occurrences', review,
                    dict(zip(originals, bodies, strict=True)),
                    'Final bundle retains all three production receipts and exact notes; owner closure preserves every external original')

if __name__ == "__main__":
    main()
