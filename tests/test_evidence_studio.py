"""Synthetic regressions for the zero-build-step Split-Pane Evidence Studio (Track 3)."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from case_intelligence.workbench import create_workbench_app
from tests.test_saved_answer_report_support import cedar, save_answer  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = ROOT / "src" / "case_intelligence" / "static"


def test_evidence_studio_support_partial_serves_pdf_and_transcript_and_denies_cross_matter(
    cedar, monkeypatch
):
    client, _bench, matter, _documents = cedar
    _conversation, _message, citations = save_answer(cedar, monkeypatch, ("pdf", "transcript"))
    assert len(citations) >= 2
    pdf_citation = next(c for c in citations if c.evidence_kind != "transcript")
    audio_citation = next(c for c in citations if c.evidence_kind == "transcript")

    # Authorized PDF partial returns reusable support-pane HTML with no-store caching.
    pdf_partial = client.get(f"/matters/{matter.slug}/support/{pdf_citation.support_token}")
    assert pdf_partial.status_code == 200
    assert pdf_partial.headers.get("cache-control") == "no-store"
    assert 'id="support-pane"' in pdf_partial.text
    assert "data-evidence-close" in pdf_partial.text
    assert "Inspection note.pdf" in pdf_partial.text
    assert "<!doctype html>" not in pdf_partial.text.lower()
    assert f"/matters/{matter.slug}/support/" not in pdf_partial.text
    assert f"return_to=/matters/{matter.slug}%3Fsupport%3D{pdf_citation.support_token}" in pdf_partial.text

    # Authorized transcript partial includes media playback seeking attributes.
    audio_partial = client.get(
        f"/matters/{matter.slug}/support/{audio_citation.support_token}",
        params={"play": "1"},
    )
    assert audio_partial.status_code == 200
    assert audio_partial.headers.get("cache-control") == "no-store"
    assert "data-support-media" in audio_partial.text
    assert 'data-autoplay="true"' in audio_partial.text
    assert "data-support-play" in audio_partial.text

    # Unknown support token fails closed with 404.
    missing = client.get(f"/matters/{matter.slug}/support/{'0' * 40}")
    assert missing.status_code == 404

    # Base page renders command palette dialog, studio drawer, and versioned assets.
    home = client.get(f"/matters/{matter.slug}/home")
    assert home.status_code == 200
    assert "evidence-studio.css?v=" in home.text
    assert "evidence-studio.js?v=" in home.text
    assert "data-evidence-studio-drawer" in home.text
    assert "data-command-palette" in home.text

    # Cross-matter isolation: Matter A's support token cannot be opened under Matter B.
    other = client.post(
        "/matters",
        data={"name": "Synthetic Separate Matter"},
        follow_redirects=False,
    )
    assert other.status_code == 303
    other_slug = other.headers["location"].split("/matters/")[1].split("/")[0]
    denied = client.get(
        f"/matters/{other_slug}/support/{pdf_citation.support_token}",
        follow_redirects=False,
    )
    assert denied.status_code == 404


def test_evidence_studio_partial_requires_authentication(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    app = create_workbench_app(
        tmp_path / "runtime",
        auth_mode="preview",
        secure_cookie=False,
        learned_retrieval=False,
        background_ingestion=False,
        malware_scan_mode="disabled",
    )
    with TestClient(app) as client:
        anon = client.get("/matters/missing/support/" + "a" * 40, follow_redirects=False)
        assert anon.status_code == 303


def test_evidence_studio_assets_are_zero_hex_and_valid_javascript():
    css = (STATIC_DIR / "evidence-studio.css").read_text(encoding="utf-8")
    assert re.search(r"#[0-9a-fA-F]{3,8}\b", css) is None, "evidence-studio.css must use --x-* tokens, not hex colors"
    assert "rgba(" not in css and "rgb(" not in css
    assert "z-index: 125;" in css

    js_path = STATIC_DIR / "evidence-studio.js"
    js_text = js_path.read_text(encoding="utf-8")
    assert ".find-document" in js_text and ".source-table-row" in js_text
    assert "[data-discovery-review]" in js_text and "[data-review-row]" not in js_text
    assert "stopDrawerMedia" in js_text
    assert r"/^\/matters\/([^/]+)\/?$/" in js_text
    result = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"node --check failed: {result.stderr}"


_STUDIO_DOM_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");

const scenario = JSON.parse(process.argv[1]);
const scriptPath = process.argv[2];

class FakeClassList {
  constructor(initial = []) {
    this.tokens = new Set(initial);
  }
  add(...items) { items.forEach((item) => this.tokens.add(item)); }
  remove(...items) { items.forEach((item) => this.tokens.delete(item)); }
  toggle(item, force) {
    if (force === undefined) {
      if (this.tokens.has(item)) { this.tokens.delete(item); return false; }
      this.tokens.add(item); return true;
    }
    if (force) this.tokens.add(item); else this.tokens.delete(item);
    return Boolean(force);
  }
  contains(item) { return this.tokens.has(item); }
}

class FakeElement {
  constructor(tagName, { classes = [], attrs = {}, href = "" } = {}) {
    this.tagName = tagName.toUpperCase();
    this.classList = new FakeClassList(classes);
    this.attributes = { ...attrs };
    this.dataset = {};
    this.href = href;
    this.offsetParent = {};
    this.parent = null;
    this.listeners = {};
    this.innerHTML = "";
    this.focused = false;
    this.clicked = false;
    this.childMatches = {};
  }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  removeAttribute(k) { delete this.attributes[k]; }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  focus() { this.focused = true; }
  click() { this.clicked = true; }
  scrollIntoView() {}
  matches(selector) {
    return selector.split(",").map((s) => s.trim()).some((part) => {
      if (part === this.tagName.toLowerCase()) return true;
      if (part.startsWith(".")) return this.classList.contains(part.slice(1));
      const attrEq = part.match(/^\[([a-z0-9-]+)="([^"]+)"\]$/i);
      if (attrEq) return this.attributes[attrEq[1]] === attrEq[2];
      const attrAny = part.match(/^\[([a-z0-9-]+)\]$/i);
      if (attrAny) return Object.prototype.hasOwnProperty.call(this.attributes, attrAny[1]);
      if (part === 'a[href*="support="]') return this.tagName === "A" && this.href.includes("support=");
      if (part === "a[href]") return this.tagName === "A" && Boolean(this.href);
      return false;
    });
  }
  closest(selector) {
    let cur = this;
    while (cur) {
      if (cur.matches(selector)) return cur;
      cur = cur.parent;
    }
    return null;
  }
  querySelector(selector) {
    return this.childMatches[selector] || null;
  }
  querySelectorAll() { return []; }
}

global.Element = FakeElement;

const calls = {
  fetch: [],
  replaceState: [],
  navigated: [],
  paletteOpened: false,
  rowLinkClicked: false,
};

const drawer = new FakeElement("aside", { attrs: { "data-evidence-studio-drawer": "" } });
const closeBtn = new FakeElement("button", { attrs: { "data-evidence-close": "" } });
const heading = new FakeElement("h2", { attrs: { id: "support-heading" } });
drawer.childMatches["[data-evidence-close]"] = closeBtn;
drawer.childMatches["#support-heading"] = heading;
const scrim = new FakeElement("div", { attrs: { "data-evidence-studio-scrim": "" } });
const palette = new FakeElement("dialog", { attrs: { "data-command-palette": "" } });
palette.open = false;
palette.showModal = () => { palette.open = true; calls.paletteOpened = true; };
palette.close = () => { palette.open = false; };

const triageRow = new FakeElement("li", { classes: ["find-document"] });
const rowLink = new FakeElement("a", {
  href: "http://synthetic.test/matters/m-1?support=" + "b".repeat(32),
});
rowLink.click = () => { calls.rowLinkClicked = true; };
triageRow.childMatches['a[href*="support="], a[href]'] = rowLink;

const actionButton = new FakeElement("button");
actionButton.parent = triageRow;
const plainCell = new FakeElement("span");
plainCell.parent = triageRow;
const prodController = scenario.hasProductionReview
  ? new FakeElement("main", { attrs: { "data-discovery-review": "" } })
  : null;

const docListeners = {};
const initialHref = scenario.initialHref || "http://synthetic.test/matters/m-1?support=" + "a".repeat(32);

global.window = {
  location: {
    origin: "http://synthetic.test",
    pathname: "/matters/m-1",
    href: initialHref,
    assign(url) { calls.navigated.push(url); },
  },
  history: {
    replaceState(_state, _title, url) {
      calls.replaceState.push(url);
      global.window.location.href = url;
    },
  },
};
global.history = global.window.history;
global.document = {
  body: { dataset: { activeMatterSlug: "m-1" } },
  activeElement: null,
  contains() { return true; },
  querySelector(selector) {
    if (selector === "[data-evidence-studio-drawer]") return drawer;
    if (selector === "[data-evidence-studio-scrim]") return scrim;
    if (selector === "[data-command-palette]") return palette;
    if (selector === "[data-discovery-review]") return prodController;
    if (selector === ".is-triage-active") {
      return triageRow.classList.contains("is-triage-active") ? triageRow : null;
    }
    return null;
  },
  querySelectorAll(selector) {
    if (selector.includes(".find-document")) return [triageRow];
    return [];
  },
  addEventListener(type, fn) { (docListeners[type] ||= []).push(fn); },
};

let pendingReject = null;
global.fetch = (url, opts) => {
  calls.fetch.push(url);
  if (scenario.hangFetch) {
    return new Promise((_resolve, reject) => {
      pendingReject = reject;
      if (opts && opts.signal) {
        opts.signal.addEventListener("abort", () => {
          const err = new Error("aborted");
          err.name = "AbortError";
          reject(err);
        });
      }
    });
  }
  return Promise.resolve({ ok: true, text: async () => "<aside id='support-pane'></aside>" });
};

vm.runInThisContext(fs.readFileSync(scriptPath, "utf8"));

async function flush() {
  await new Promise((r) => setTimeout(r, 15));
}

function fireKey(key, target, extras = {}) {
  let prevented = false;
  const evt = {
    key,
    target,
    metaKey: false,
    ctrlKey: false,
    altKey: false,
    shiftKey: false,
    defaultPrevented: false,
    preventDefault() {
      prevented = true;
      evt.defaultPrevented = true;
    },
    ...extras,
  };
  (docListeners.keydown || []).forEach((fn) => fn(evt));
  return prevented;
}

function fireClick(anchor) {
  let prevented = false;
  const evt = {
    button: 0,
    metaKey: false,
    ctrlKey: false,
    shiftKey: false,
    altKey: false,
    defaultPrevented: false,
    target: anchor,
    preventDefault() {
      prevented = true;
      evt.defaultPrevented = true;
    },
  };
  (docListeners.click || []).forEach((fn) => fn(evt));
  return prevented;
}

(async () => {
  if (scenario.mode === "url-restore") {
    const linkB = new FakeElement("a", { href: "http://synthetic.test/matters/m-1?support=" + "b".repeat(32) });
    const linkC = new FakeElement("a", { href: "http://synthetic.test/matters/m-1?support=" + "c".repeat(32) });
    fireClick(linkB);
    await flush();
    fireClick(linkC);
    await flush();
    const afterOpenHref = global.window.location.href;
    fireKey("Escape", heading);
    process.stdout.write(JSON.stringify({
      replaceState: calls.replaceState,
      afterOpenHref,
      finalHref: global.window.location.href,
      drawerOpen: drawer.classList.contains("is-open"),
    }));
  } else if (scenario.mode === "abort-before-fetch") {
    const linkB = new FakeElement("a", { href: "http://synthetic.test/matters/m-1?support=" + "b".repeat(32) });
    fireClick(linkB);
    fireKey("Escape", drawer);
    await flush();
    process.stdout.write(JSON.stringify({
      replaceState: calls.replaceState,
      finalHref: global.window.location.href,
      drawerOpen: drawer.classList.contains("is-open"),
    }));
  } else if (scenario.mode === "enter-interactive") {
    fireKey("j", plainCell);
    const activeAfterJ = triageRow.classList.contains("is-triage-active");
    const buttonTarget = new FakeElement(scenario.interactiveTag || "button");
    if (scenario.interactiveRole) buttonTarget.setAttribute("role", scenario.interactiveRole);
    const preventedOnControl = fireKey("Enter", buttonTarget);
    await flush();
    const fetchAfterControl = calls.fetch.length;
    const preventedOnRow = fireKey("Enter", plainCell);
    await flush();
    process.stdout.write(JSON.stringify({
      activeAfterJ,
      preventedOnControl,
      fetchAfterControl,
      preventedOnRow,
      fetchAfterRow: calls.fetch.length,
    }));
  } else if (scenario.mode === "production-review-deferral") {
    const preventedJ = fireKey("j", plainCell);
    const activeAfterJ = triageRow.classList.contains("is-triage-active");
    const preventedEnter = fireKey("Enter", plainCell);
    const preventedCtrlK = fireKey("k", plainCell, { ctrlKey: true });
    process.stdout.write(JSON.stringify({
      preventedJ,
      activeAfterJ,
      preventedEnter,
      preventedCtrlK,
      paletteOpened: calls.paletteOpened,
      fetchCount: calls.fetch.length,
    }));
  }
})();
"""


def _run_studio_dom(**scenario):
    js_path = STATIC_DIR / "evidence-studio.js"
    result = subprocess.run(
        ["node", "-e", _STUDIO_DOM_HARNESS, json.dumps(scenario), str(js_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def test_evidence_studio_restores_underlying_url_and_ignores_aborted_open():
    initial_url = f"http://synthetic.test/matters/m-1?support={'a' * 32}"
    out = _run_studio_dom(mode="url-restore", initialHref=initial_url)
    assert out["afterOpenHref"].endswith(f"support={'c' * 32}")
    assert out["finalHref"] == initial_url
    assert out["drawerOpen"] is False
    assert out["replaceState"] == [
        f"http://synthetic.test/matters/m-1?support={'b' * 32}",
        f"http://synthetic.test/matters/m-1?support={'c' * 32}",
        initial_url,
    ]

    aborted = _run_studio_dom(mode="abort-before-fetch", initialHref=initial_url, hangFetch=True)
    assert aborted["replaceState"] == []
    assert aborted["finalHref"] == initial_url
    assert aborted["drawerOpen"] is False


@pytest.mark.parametrize(
    "tag,role",
    [("button", None), ("a", None), ("summary", None), ("span", "button")],
)
def test_evidence_studio_preserves_enter_on_focused_interactive_controls(tag, role):
    out = _run_studio_dom(mode="enter-interactive", interactiveTag=tag, interactiveRole=role)
    assert out["activeAfterJ"] is True
    assert out["preventedOnControl"] is False
    assert out["fetchAfterControl"] == 0
    assert out["preventedOnRow"] is True
    assert out["fetchAfterRow"] == 1


def test_evidence_studio_defers_triage_to_production_review_controller():
    out = _run_studio_dom(mode="production-review-deferral", hasProductionReview=True)
    assert out["preventedJ"] is False
    assert out["activeAfterJ"] is False
    assert out["preventedEnter"] is False
    assert out["fetchCount"] == 0
    assert out["preventedCtrlK"] is True
    assert out["paletteOpened"] is True

