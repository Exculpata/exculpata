"""Exercise resume and cancellation against actual synthetic reservations."""
import json
from selenium.webdriver.support.ui import WebDriverWait
from browser_navigation import refresh_page
from .runtime import ACTOR, Browser
from .selections import check, plan_fingerprint, replace_selection, select_files, synthetic_selection, wait_until
from .upload_probe import FILES, PANEL, STATE, UploadProbe

def descriptor(path, size):
    return dict(display_name=path.split("/")[-1], relative_path=path, media_type="text/plain", expected_size=size)

def manifest(start, stop, size=128):
    return [descriptor(f"Production/record-{i:05d}.txt", size) for i in range(start, stop)]

def posted(body, session="", collection="", *, count=None, first=None):
    check((body["resume_session_id"], body["collection_id"]) == (session, collection), "Wrong resumed session or collection")
    if count is not None:
        check(len(body["files"]) == count, "Wrong batch size")
    if first is not None:
        check(body["files"][0]["relative_path"] == f"Production/record-{first:05d}.txt", "Wrong batch start")

class Checkpoint(UploadProbe):
    """One new matter per scenario. Read back both browser and server state."""

    def __init__(self, driver: Browser, bench, name):
        super().__init__(driver)
        self.matter = bench.create_matter(f"Synthetic {name} matter", "Generated upload retry", ACTOR)
        self.workspace = bench.workspace
        self.scope = (self.matter.matter_id, ACTOR)
        self.key = f"case-intelligence:upload:{self.matter.slug}"
        self.until = WebDriverWait(driver, 30).until
        self.open()

    def open(self):
        self.driver.go(f"/matters/{self.matter.slug}/setup", page_load_timeout=20, readiness_timeout=20)
        self.picker = self.driver.wait.until(lambda d: d.css(FILES))

    def refresh(self):
        refresh_page(self.driver, self.driver.wait)
        self.picker = self.driver.wait.until(lambda d: d.css(FILES))

    def choose(self, files, *, replace=False):
        if replace:
            replace_selection(self.driver, self.picker, files)
        else:
            select_files(self.picker, files)
        self.ready(len(files), enabled=replace)

    def batch(self, count=5, *, enabled=False):
        synthetic_selection(self.driver, self.picker, count, file_size=128 if count == 5 else 1)
        self.ready(count, timeout=60 if count > 2000 else 20, enabled=enabled)

    def attempt(self, *args, **kwargs):
        self.observe(*args, **kwargs)
        self.confirm()

    def sessions(self):
        return self.workspace.recent_upload_sessions(*self.scope, limit=20)

    def session(self, identity):
        return self.workspace.upload_session(*self.scope, identity)[0]

    def pending(self):
        return self.workspace.pending_upload_bytes(self.matter.matter_id)

    def event_order(self, *expected):
        events = [{"kind": name, **({"body": ""} if name == "cancel" else {})} for name in expected]
        actual = self.read("events")
        check(actual == events, f"Expected {events}, saw {actual}")

    def completed_batch(self):
        completed = wait_until(lambda: next((s for s in self.sessions()[:1] if s.state == "complete"), None),
                               "Completed checkpoint did not finish")
        self.driver.wait.until(lambda _: self.idle())
        return completed

    def saved_bytes(self):
        return self.until(lambda _: self.stored(self.key))

    def wait_for_status(self):
        self.until(lambda _: {"kind": "status"} in self.read("events") and (self.idle() or self.read("bodies")))

    def wait_for_write(self):
        self.until(lambda _: self.read("pending"))

    def legacy(self, fingerprint, session, collection, batch=0):
        value = json.dumps(dict(version=3, plan_fingerprint=fingerprint, session_id=session,
                                collection_id=collection, batch_index=batch))
        self.save(self.key, value)
        return value

def cancelled_retry(driver: Browser, bench):
    page = Checkpoint(driver, bench, "multi-batch checkpoint")
    page.batch(2001)
    fingerprint = plan_fingerprint(driver, page.picker)
    stale, _ = bench.create_upload_session(page.matter, ACTOR, "Synthetic cancelled retry", manifest(512, 1024, 1))
    sid, cid = stale.upload_session_id, stale.collection_id
    page.workspace.cancel_upload_session(*page.scope, sid)
    check(page.session(sid).state == "cancelled", "Cancellation did not persist")
    collections, sessions = page.workspace.source_collections(page.matter.matter_id), page.sessions()
    original = page.workspace.source_collection(page.matter.matter_id, cid)
    page.legacy(fingerprint, "", cid, 1)
    page.attempt("reject")
    body, = page.await_bodies(idle=True)
    posted(body, first=0)
    check(page.workspace.source_collections(page.matter.matter_id) == collections and page.sessions() == sessions
          and page.read("bodies") == [body], "Collection-only checkpoint mutated durable work")
    page.release()
    page.batch(2001, enabled=True)
    page.legacy(fingerprint, sid, cid, 1)
    page.attempt("cancelled")
    resumed, fresh = page.await_bodies(2)
    saved = page.await_saved(page.key, after=sid)
    posted(resumed, sid, cid, first=512)
    posted(fresh, first=0)
    check(saved["batch_index"] == 0 and saved["collection_id"] != cid and len(page.sessions()) == len(sessions) + 1
          and page.workspace.source_collection(page.matter.matter_id, cid) == original, "Wrong retry of cancelled batch")

def partial_retry(driver: Browser, bench):
    page = Checkpoint(driver, bench, "partial checkpoint")
    page.batch()
    fingerprint = plan_fingerprint(driver, page.picker)
    partial, items = bench.create_upload_session(page.matter, ACTOR, "Synthetic partial batch", manifest(0, 4))
    sid, cid = partial.upload_session_id, partial.collection_id
    for item in items:
        page.workspace.fail_upload_item(*page.scope, sid, item.upload_item_id, "Synthetic completed-batch failure")
    partial, items = page.workspace.upload_session(*page.scope, sid)
    check(partial.state == "partial" and all(i.state == "failed" for i in items), "Missing partial checkpoint")
    page.legacy(fingerprint, sid, cid)
    page.attempt("partial")
    resumed, following = page.await_bodies(2)
    saved = page.await_saved(page.key, after=sid)
    posted(resumed, sid, cid, count=4)
    posted(following, collection=cid, count=1, first=4)
    check(saved["batch_index"] == 1 and saved["collection_id"] == cid and saved["session_id"] != sid
          and page.session(sid).state == "partial" and len(page.sessions()) == 2, "Incorrect partial advancement")

def capacity_accounting(driver: Browser, bench):
    page = Checkpoint(driver, bench, "capacity-bound resume")
    page.batch()
    page.attempt("bootstrap")
    binding = page.await_saved(page.key, version=4)
    page.workspace.cancel_upload_session(*page.scope, binding["session_id"])
    # A legacy checkpoint predates receipt binding.
    page.clear(page.key + ":selection-receipt")
    page.refresh()
    matter, store = page.matter, bench.source_store(page.matter)
    completed, items = bench.create_upload_session(matter, ACTOR, "Synthetic completed capacity batch", manifest(0, 4))
    for index, item in enumerate(items):
        key = item.upload_item_id
        size = store.append_resumable_chunk(key, offset=0, expected_size=item.expected_size, chunk=bytes([65 + index]) * 128)
        saved = page.workspace.set_upload_item_offset(*page.scope, completed.upload_session_id, key, 0, size)
        document = store.finalize_resumable_upload(key, display_name=saved.display_name, relative_path=saved.relative_path,
            content_type=saved.media_type, expected_size=saved.expected_size)
        page.workspace.finish_upload_item(*page.scope, completed.upload_session_id, key, document.document_id, queue_ingestion=False)
        store.discard_resumable_upload(key)
    current, _ = bench.create_upload_session(matter, ACTOR, "Synthetic open capacity batch", manifest(4, 5),
                                             collection_id=completed.collection_id)
    for batch in range(7):
        filler = [descriptor(f"Reserved/reserved-{batch:02d}-{i:02d}.txt", 128) for i in range(4 if batch < 6 else 3)]
        bench.create_upload_session(matter, ACTOR, f"Synthetic capacity reservation {batch + 1}", filler)
    count = len(page.sessions())
    sid, cid = current.upload_session_id, current.collection_id
    check(page.session(completed.upload_session_id).state == "complete" and current.state == "open"
          and bench.storage.matter_payload_usage_bytes(matter.matter_id) == 512 and page.pending() == 3584,
          "Near-quota fixture has incorrect reservations")
    expected = dict(binding, session_id=sid, collection_id=cid, batch_index=1)
    page.legacy(binding["plan_fingerprint"], sid, cid, 1)
    synthetic_selection(driver, page.picker, 5, file_size=128)
    driver.wait.until(lambda d: d.css(PANEL).get_attribute("aria-busy") is None and d.css(STATE).text == "Selection review paused")
    check(page.session(sid).state == "open" and len(page.sessions()) == count, "Legacy resume changed the frozen plan")
    page.save(page.key, expected)
    synthetic_selection(driver, page.picker, 5, file_size=128)
    page.rows(5, label="Upload 5 ready files")
    page.attempt("capacity", sid)
    page.wait_for_write()
    page.event_order("session-post", "put")
    body, = page.read("bodies")
    posted(body, sid, cid, count=1)
    check(body["files"][0]["relative_path"] == "Production/record-00004.txt", "Wrong resumed file")
    check(json.loads(page.stored(page.key)) == expected, "Capacity resume changed the saved checkpoint")
    page.release()
    check(page.session(sid).state == "open" and page.session(completed.upload_session_id).state == "complete"
          and len(page.sessions()) == count and {doc.relative_path for doc in store.documents.values()}
          == {item["relative_path"] for item in manifest(0, 4)}, "Capacity accounting restarted a completed batch")

def terminal_status(driver: Browser, bench, files):
    driver.set_window_size(1536, 1024)
    page = Checkpoint(driver, bench, "terminal checkpoint")
    page.choose(files[:1])
    fingerprint = plan_fingerprint(driver, page.picker)
    page.confirm()
    completed = page.completed_batch()
    check(page.pending() == 0, "Completed checkpoint retained reservations")

    def retry(sid, cid, *, state=None, fault="actual"):
        if state != "complete":
            page.open()
            # Earlier selections must never donate a receipt to a legacy retry.
            page.clear(page.key + ":selection-receipt")
        checkpoint = page.legacy(fingerprint, sid, cid)
        page.choose(files[:2], replace=state == "complete")
        pending, count = page.pending(), len(page.sessions())
        page.attempt("status", sid, cid, fault)
        if fault != "actual":
            page.wait_for_status()
            page.event_order("status")
            check(not page.read("bodies") and page.stored(page.key) == checkpoint and page.pending() == pending
                  and len(page.sessions()) == count, f"{fault} status failure lost a checkpoint or started work")
            page.release()
            return
        saved = page.await_saved(page.key, after=sid)
        body, = page.await_bodies()
        page.event_order("status", "create")
        posted(body)
        check(page.read("bodies") == [body] and page.stored(page.key) is not None, "Stale checkpoint retried twice")
        page.release()
        fresh = page.session(saved["session_id"])
        check(fresh.state == "open" and fresh.collection_id == saved["collection_id"] and saved["session_id"] != sid
              and len(page.sessions()) == count + 1 and page.pending() == pending + sum(f.stat().st_size for f in files[:2]),
              f"Wrong batch-zero recovery from {state or 'missing'}")
        if state:
            check(page.session(sid).state == state, f"Retry changed the {state} session")
        page.refresh()
        page.workspace.cancel_upload_session(*page.scope, saved["session_id"])
        page.clear(page.key)

    retry(completed.upload_session_id, completed.collection_id, state="complete")
    for state in ("partial", "cancelled"):
        session, items = bench.create_upload_session(page.matter, ACTOR, f"Synthetic terminal {state} checkpoint",
            [descriptor(f"terminal/{state}.txt", 12)])
        sid = session.upload_session_id
        if state == "partial":
            page.workspace.fail_upload_item(*page.scope, sid, items[0].upload_item_id, "Synthetic terminal partial state")
        else:
            page.workspace.cancel_upload_session(*page.scope, sid)
        check(page.session(sid).state == state, f"Missing {state} checkpoint")
        retry(sid, session.collection_id, state=state)
    retry("upload-session-" + "d" * 32, "source-collection-" + "d" * 32)
    for i, fault in enumerate(("network", "server", "malformed", "wrong-session", "wrong-collection"), 1):
        retry(f"upload-session-{i:032x}", f"source-collection-{i:032x}", fault=fault)

def refresh_recovery(driver: Browser, bench, files):
    page = Checkpoint(driver, bench, "cross-refresh resume")
    page.choose(files[:1])
    page.attempt("hold")
    raw = page.saved_bytes()
    saved = json.loads(raw)
    check(saved["version"] == 4 and saved["eligible_indexes"] == [0] and saved["batch_count"] == 1
          and saved["batch_index"] == 0, "Incorrect saved plan")
    for key in ("raw_selection_fingerprint", "structure_fingerprint", "plan_fingerprint"):
        check(len(saved[key]) == 64, f"Missing {key}")
    sid, cid = saved["session_id"], saved["collection_id"]
    for fault in (False, True):
        page.refresh()
        attempt = dict(saved, session_id="upload-session-" + "f" * 32) if fault else saved
        if fault:
            page.save(page.key, attempt)
        page.choose(files[:1])
        page.attempt("retry" if fault else "resume")
        body, = page.await_bodies(idle=fault)
        posted(body, attempt["session_id"], cid)
        check(len(page.sessions()) == 1, "Retry created a second session")
        if fault:
            check(page.stored(page.key) == json.dumps(attempt), "Wrong session discarded the v4 checkpoint")

    page.refresh()
    page.save(page.key, raw)
    page.choose(files[:2])
    count, stale, pending = len(page.sessions()), page.session(sid), page.pending()
    check(stale.state == "open" and pending >= stale.total_bytes > 0, "Changed plan lacks a live reservation")
    page.attempt("changed", sid, fault="cancel")
    page.wait_for_status()
    page.event_order("status", "cancel")
    check(page.read("bodies") == [] and page.stored(page.key) == raw and page.session(sid).state == "open"
          and page.pending() == pending and len(page.sessions()) == count, "Failed cancellation lost a reservation")
    page.release()
    page.choose(files[:2], replace=True)
    page.attempt("changed", sid)
    body, = page.await_bodies()
    page.event_order("status", "cancel", "create")
    posted(body)
    changed = page.await_saved(page.key, after=sid)
    check(body["files"][0]["relative_path"] == "incident-notes.txt" and changed["collection_id"] != cid
          and changed["session_id"] != sid and page.session(sid).state == "cancelled"
          and page.pending() == pending - stale.total_bytes + sum(f.stat().st_size for f in files[:2])
          and len(page.sessions()) == count + 1 and page.read("bodies") == [body],
          "Changed plan failed to release the stale reservation before recovery")
