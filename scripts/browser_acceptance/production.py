"""Shared browser path from an external selection through owner closure."""
from urllib.parse import urlencode
from zipfile import ZipFile
from browser_case_exit import BrowserCaseExit, completed_zip, preview_login
from .runtime import ACTOR, Browser, Select, downloads_in, record_into, serve, synthetic_app

def foreign_matter(bench, title, owner="generated-foreign-owner"):
    bench.workspace.upsert_principal("test", owner, "Generated foreign owner", owner, preferred_principal_id=owner)
    return bench.create_matter(title, "", owner)

class Library:
    def __init__(self, driver, bench, matter):
        self.driver, self.bench, self.matter = driver, bench, matter
        self.setup = f"/matters/{matter.slug}/setup"

    def upload(self, path, title, count=1, *, folder=False, total=None, attention=False):
        driver, workspace, key = self.driver, self.bench.workspace, self.matter.matter_id
        driver.replace(self.setup)
        selector = "[data-folder-input]" if folder else "[data-file-input]"
        driver.wait.until(lambda d: d.css(selector).is_enabled())
        driver.fill("[data-upload-collection-name]", title)
        driver.css(selector).send_keys(str(path))
        button = "[data-upload-preflight-confirm]"
        caption = "Upload 1 ready file" if count == 1 else f"Upload {count} ready files"
        driver.wait.until(lambda d: d.css(button).text == caption)
        driver.activate(button, False)

        def received():
            return (workspace.matter_readiness(key).attention_count == 1 if attention
                    else len(self.bench.source_store(self.matter).documents) == (total or count))

        driver.wait.until(lambda _: received() and not any(workspace.active_matter_work_counts(key).values()))

    def show(self, **filters):
        self.driver.replace(self.setup + "?" + urlencode(dict(view="list", **filters)))

    def rows(self):
        return self.driver.all_css(".source-table-row")

    def group(self, name):
        driver = self.driver
        driver.activate("[data-source-select-all]", False)
        Select(driver.css("[data-source-bulk-action]")).select_by_value("create_set")
        driver.css("[data-bulk-set-name]").send_keys(name)
        driver.activate("[data-source-bulk-submit]")
        return next(g for g in self.bench.workspace.source_sets(self.matter.matter_id) if g.name == name)

def work_product(driver: Browser, prefix, downloads):
    driver.replace(prefix + "/settings")
    before = set(downloads.iterdir())
    driver.activate(f'a[href="{prefix}/export"]', False)
    return ZipFile(driver.wait.until(lambda _: completed_zip(downloads, before)))

def run_preview(args, root, title, review, originals, outcome, **settings):
    result_file = args.output / "result.json"
    downloads = downloads_in(args.output)
    report = {"synthetic_only": True, "passed": False, "checks": []}
    checked = record_into(report["checks"])
    app = synthetic_app(root / "runtime", auth_mode="preview", ingestion_workers=1, background_ingestion=True, **settings)
    with serve(app, args, startup_timeout=15) as host, host.record(report, result_file, html=True):
        driver = host.browser(flags=("--disable-gpu",), strategy="none", downloads=downloads, timeout=30)
        preview_login(driver, host.base)
        bench = app.state.workbench
        matter = bench.matter(driver.new_matter(title), ACTOR)
        review(driver, bench, matter, downloads, checked)
        BrowserCaseExit(driver, host.base, app, matter, downloads, preview_subject="taylor-morgan").complete()
        assert originals and all(path.read_bytes() == body for path, body in originals.items())
        checked(outcome)
        report["passed"] = True
