"""Air-gapped offline Courtroom Binder 2.0 export built on the shared export-readiness helper."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import html
import io
import json
from pathlib import Path, PurePosixPath
import re
import tempfile
import zipfile

from fastapi import Depends, Request
from fastapi.responses import PlainTextResponse

from .work_product_exports import ExportArtifact, ExportProblem
from .workspace_store import WorkspaceProblem

COURTROOM_BINDER_SCHEMA = "exculpata-courtroom-binder-v1"
MAX_COURTROOM_BINDER_BYTES = 250 * 1024 * 1024
_SPOOL_THRESHOLD_BYTES = 32 * 1024 * 1024
INDEX_MEMBER = PurePosixPath("index").with_suffix(".html").as_posix()
MANIFEST_MEMBER = PurePosixPath("manifest").with_suffix(".json").as_posix()


def _safe_exhibit_filename(document_id: str, display_name: str) -> str:
    raw = (display_name or "exhibit").strip()
    parsed = PurePosixPath(raw)
    raw_suffix = parsed.suffix if len(parsed.suffix) <= 16 and re.fullmatch(r"\.[A-Za-z0-9]+", parsed.suffix) else ""
    raw_stem = raw[: -len(raw_suffix)] if raw_suffix else raw
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_stem).strip("._") or "exhibit"
    prefix = re.sub(r"[^A-Za-z0-9_-]+", "", document_id)[:24] or "doc"
    max_stem = max(1, 96 - len(raw_suffix))
    return f"{prefix}_{stem[:max_stem]}{raw_suffix}"


def _format_ms_label(ms: int) -> str:
    total_sec = max(int(ms), 0) // 1000
    hours, rem = divmod(total_sec, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def _stage_kind_and_src(item: dict[str, object]) -> tuple[str, str]:
    preview = str(item.get("preview_path") or "").strip()
    path = str(item.get("path") or "")
    media_type = str(item.get("media_type") or "").casefold()
    if preview:
        return "image/png", preview
    if media_type.startswith("image/") and not media_type.endswith(("tiff", "tif")):
        return media_type, path
    if media_type.startswith("audio/"):
        return media_type, path
    if media_type.startswith("video/"):
        return media_type, path
    if media_type in {"application/pdf", "text/plain", "text/csv", "text/tab-separated-values", "application/json", "text/html"}:
        return media_type, path
    lower = path.casefold()
    if lower.endswith((".pdf", ".txt", ".md", ".csv", ".json", ".html")):
        return "application/pdf" if lower.endswith(".pdf") else "text/plain", path
    if lower.endswith((".png", ".jpg", ".jpeg", ".webp")):
        return "image/png", path
    return media_type or "application/octet-stream", path


def _exhibit_buttons_html(doc_ids: list[str], doc_map: dict[str, dict[str, object]]) -> str:
    buttons: list[str] = []
    seen: set[str] = set()
    for doc_id in doc_ids:
        if doc_id in seen or doc_id not in doc_map:
            continue
        seen.add(doc_id)
        ex = doc_map[doc_id]
        st_type, st_src = _stage_kind_and_src(ex)
        label = str(ex.get("display_name") or doc_id)
        buttons.append(
            f'<button type="button" class="mini-btn" data-stage-src="{html.escape(st_src, quote=True)}" '
            f'data-stage-type="{html.escape(st_type, quote=True)}" '
            f'data-stage-title="{html.escape(label, quote=True)}">'
            f'Open {html.escape(label)}</button>'
        )
    return f'<div class="link-row">{"".join(buttons)}</div>' if buttons else ""


def _render_offline_index(
    *,
    matter_name: str,
    matter_slug: str,
    generated_at: str,
    exhibits: list[dict[str, object]],
    work_product_members: list[str],
    checksums: list[dict[str, object]],
    trial_prep_dossiers: list[dict[str, object]] | None = None,
    rendered_clips: list[dict[str, object]] | None = None,
    triage_proposals: list[dict[str, object]] | None = None,
    scope: str = "all",
) -> bytes:
    """Render a 100% self-contained, zero-external-URL offline split-pane HTML courtroom binder."""
    doc_map = {str(ex.get("document_id") or ""): ex for ex in exhibits if ex.get("document_id")}
    clip_items = list(rendered_clips or ())
    dossier_items = list(trial_prep_dossiers or ())
    triage_items = list(triage_proposals or ())

    exhibit_rows: list[str] = []
    for idx, item in enumerate(exhibits):
        path = str(item["path"])
        name = str(item["display_name"])
        media_type = str(item.get("media_type") or "")
        size_kb = max(1, int(item["bytes"]) // 1024)
        digest_short = str(item["sha256"])[:16]
        st_type, st_src = _stage_kind_and_src(item)
        media_html = ""
        if media_type.startswith("audio/"):
            media_html = (
                f'<audio controls preload="metadata" src="{html.escape(path, quote=True)}">'
                "Offline audio playback unavailable in this browser.</audio>"
            )
        elif media_type.startswith("video/"):
            media_html = (
                f'<video controls preload="metadata" src="{html.escape(path, quote=True)}">'
                "Offline video playback unavailable in this browser.</video>"
            )
        preview_badge = ' · TIFF preview ready' if item.get("preview_path") else ""
        exhibit_rows.append(
            f'<article class="card" data-filter-item data-exhibit-card data-exhibit-idx="{idx}">'
            f'<div class="card-head"><a href="{html.escape(path, quote=True)}" '
            f'data-stage-src="{html.escape(st_src, quote=True)}" '
            f'data-stage-type="{html.escape(st_type, quote=True)}" '
            f'data-stage-title="{html.escape(name, quote=True)}"><strong>{html.escape(name)}</strong></a>'
            f'<span class="pill">{html.escape(media_type or "file")} · {size_kb} KiB{preview_badge}</span></div>'
            f'<div class="meta">Path: <code>{html.escape(path)}</code> · SHA-256: <code>{html.escape(digest_short)}…</code></div>'
            f'<div class="link-row"><button type="button" class="mini-btn" '
            f'data-stage-src="{html.escape(st_src, quote=True)}" '
            f'data-stage-type="{html.escape(st_type, quote=True)}" '
            f'data-stage-title="{html.escape(name, quote=True)}">Open in Stage</button>'
            f'<a class="mini-link" href="{html.escape(path, quote=True)}" download>Original File</a></div>'
            f"{media_html}"
            "</article>"
        )

    clip_rows: list[str] = []
    for clip in clip_items:
        cpath = str(clip["path"])
        ctitle = str(clip.get("title") or cpath)
        ctype = str(clip.get("media_type") or "audio/wav")
        src_name = str(clip.get("source_name") or "")
        span_lbl = f"{_format_ms_label(int(clip.get('start_ms') or 0))}–{_format_ms_label(int(clip.get('end_ms') or 0))}"
        tag_html = (
            f'<video controls preload="metadata" src="{html.escape(cpath, quote=True)}">'
            "Offline clip video unavailable.</video>"
            if ctype.startswith("video/")
            else f'<audio controls preload="metadata" src="{html.escape(cpath, quote=True)}">'
            "Offline clip audio unavailable.</audio>"
        )
        clip_rows.append(
            '<article class="card" data-filter-item>'
            f'<div class="card-head"><strong>{html.escape(ctitle)}</strong>'
            f'<span class="pill">{html.escape(span_lbl)} · {html.escape(ctype)}</span></div>'
            f'<div class="meta">Source: {html.escape(src_name)} · Path: <code>{html.escape(cpath)}</code></div>'
            f'<div class="link-row"><button type="button" class="mini-btn" '
            f'data-stage-src="{html.escape(cpath, quote=True)}" '
            f'data-stage-type="{html.escape(ctype, quote=True)}" '
            f'data-stage-title="{html.escape(ctitle, quote=True)}">Play on Stage</button></div>'
            f"{tag_html}"
            "</article>"
        )
    clips_section = ""
    if clip_rows:
        clips_section = (
            '<section class="section" id="binder-clips">'
            f'<h2>Verified Media Clips ({len(clip_rows)})</h2>'
            f'<div class="grid">{"".join(clip_rows)}</div>'
            "</section>"
        )

    dossier_rows: list[str] = []
    for d in dossier_items:
        cat = str(d.get("category") or "general").strip()
        title = str(d.get("title") or "Untitled dossier").strip()
        detail = str(d.get("detail") or d.get("body") or "").strip()
        status = str(d.get("status") or "confirmed").strip()
        linked_docs = [str(did) for did in (d.get("document_ids") or ()) if did]
        dossier_rows.append(
            f'<article class="card" data-dossier-cat="{html.escape(cat, quote=True)}">'
            f'<div class="card-head"><strong>{html.escape(title)}</strong>'
            f'<span class="pill">{html.escape(cat)} · {html.escape(status)}</span></div>'
            f'<p class="meta pre">{html.escape(detail)}</p>'
            f"{_exhibit_buttons_html(linked_docs, doc_map)}"
            "</article>"
        )
    dossier_section = ""
    if dossier_rows:
        dossier_section = (
            '<section class="section" id="trial-prep-dossiers">'
            "<h2>Trial-Prep Dossiers (Witnesses, Elements &amp; Discovery Demands)</h2>"
            '<div class="tabs">'
            '<button type="button" class="tab-btn active" data-tab="all">All</button>'
            '<button type="button" class="tab-btn" data-tab="witness_dossier">Witness Dossiers</button>'
            '<button type="button" class="tab-btn" data-tab="element_map">Element Proof Maps</button>'
            '<button type="button" class="tab-btn" data-tab="discovery_demand">Discovery Demands</button>'
            '<button type="button" class="tab-btn" data-tab="investigation_plan">Investigation Plans</button>'
            "</div>"
            f'<div class="grid">{"".join(dossier_rows)}</div>'
            "</section>"
        )

    triage_rows: list[str] = []
    for prop in triage_items:
        p_label = str(prop.get("label") or prop.get("category") or "Triage").strip()
        p_title = str(prop.get("title") or "Discovery Triage Finding").strip()
        p_detail = str(prop.get("detail") or "").strip()
        p_cites = [c for c in (prop.get("citations") or ()) if isinstance(c, dict)]
        cite_doc_ids = [str(c.get("document_id") or "") for c in p_cites if c.get("document_id")]
        cite_summary = ", ".join(
            f"{c.get('source_name') or c.get('document_id')} ({c.get('location') or ''})"
            for c in p_cites[:4]
        )
        triage_rows.append(
            '<article class="card">'
            f'<div class="card-head"><strong>{html.escape(p_title)}</strong>'
            f'<span class="pill">{html.escape(p_label)}</span></div>'
            f'<p class="meta pre">{html.escape(p_detail)}</p>'
            + (f'<div class="meta">Citations: {html.escape(cite_summary)}</div>' if cite_summary else "")
            + _exhibit_buttons_html(cite_doc_ids, doc_map)
            + "</article>"
        )
    triage_section = ""
    if triage_rows:
        triage_section = (
            '<section class="section" id="triage-proposals">'
            f"<h2>Discovery Completeness &amp; Missing-Record Gaps ({len(triage_rows)})</h2>"
            f'<div class="grid">{"".join(triage_rows)}</div>'
            "</section>"
        )

    wp_rows = "".join(
        '<li>'
        f'<a href="{html.escape(member, quote=True)}" '
        f'data-stage-src="{html.escape(member, quote=True)}" '
        f'data-stage-type="{"text/html" if member.casefold().endswith(".html") else "text/plain"}" '
        f'data-stage-title="{html.escape(member, quote=True)}">'
        f'<code>{html.escape(member)}</code></a>'
        "</li>"
        for member in work_product_members
    )
    hash_rows = "".join(
        "<tr>"
        f"<td><code>{html.escape(str(row['path']))}</code></td>"
        f"<td>{int(row['bytes']):,}</td>"
        f"<td><code>{html.escape(str(row['sha256']))}</code></td>"
        "</tr>"
        for row in checksums
    )
    scope_badge = "Cited Exhibits Only" if scope == "cited" else "All Retained Exhibits"

    document = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(matter_name)} — Offline Courtroom Binder 2.0</title>
<style>
:root {{ --bg:#0d1014; --panel:#161b22; --panel2:#0f141b; --border:#2b323c; --text:#eef1f4; --muted:#9aa4b2; --accent:#22d3ee; }}
@media (prefers-color-scheme: light) {{
  :root {{ --bg:#f7f8fa; --panel:#ffffff; --panel2:#f1f5f9; --border:#d8dee6; --text:#161b22; --muted:#57606a; --accent:#0b7285; }}
}}
* {{ box-sizing:border-box; }}
body {{ margin:0; font:14px/1.5 system-ui,-apple-system,Segoe UI,sans-serif; background:var(--bg); color:var(--text); }}
.topbar {{ position:sticky; top:0; z-index:20; display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; padding:12px 20px; background:var(--panel); border-bottom:1px solid var(--border); }}
.brand {{ display:flex; flex-direction:column; gap:2px; }}
.badge {{ display:inline-block; padding:2px 8px; border-radius:999px; border:1px solid var(--accent); color:var(--accent); font:600 11px/1.3 ui-monospace,monospace; width:fit-content; }}
h1 {{ margin:2px 0 0; font-size:20px; }}
h2 {{ margin:0 0 10px; font-size:16px; }}
.sub {{ color:var(--muted); margin:0; font-size:12px; }}
.actions {{ display:flex; gap:8px; flex-wrap:wrap; }}
.btn, .tab-btn, .mini-btn, .mini-link {{ padding:6px 11px; border-radius:7px; border:1px solid var(--border); background:var(--panel2); color:var(--text); cursor:pointer; font:600 12px/1.2 inherit; text-decoration:none; display:inline-flex; align-items:center; gap:4px; }}
.btn:hover, .tab-btn:hover, .mini-btn:hover, .mini-link:hover, .tab-btn.active {{ border-color:var(--accent); color:var(--accent); }}
.layout {{ display:grid; grid-template-columns:minmax(340px,450px) 1fr; gap:16px; max-width:1680px; margin:0 auto; padding:16px 20px 48px; align-items:start; }}
.sidebar {{ display:flex; flex-direction:column; gap:20px; min-width:0; }}
.section {{ background:var(--panel); border:1px solid var(--border); border-radius:10px; padding:14px; }}
.search {{ width:100%; padding:9px 11px; margin-bottom:10px; border-radius:8px; border:1px solid var(--border); background:var(--bg); color:var(--text); font:inherit; }}
.tabs {{ display:flex; gap:6px; flex-wrap:wrap; margin:8px 0 10px; }}
.grid {{ display:grid; gap:10px; }}
.card {{ padding:11px 12px; border:1px solid var(--border); border-radius:8px; background:var(--panel2); }}
.card.is-active {{ border-color:var(--accent); box-shadow:0 0 0 1px var(--accent); }}
.card-head {{ display:flex; justify-content:space-between; gap:8px; flex-wrap:wrap; align-items:baseline; }}
.card a {{ color:var(--accent); text-decoration:none; }}
.card a:hover {{ text-decoration:underline; }}
.pill {{ font:11px/1.2 ui-monospace,monospace; color:var(--muted); }}
.meta {{ margin-top:5px; font-size:12px; color:var(--muted); }}
.pre {{ white-space:pre-wrap; }}
.link-row {{ display:flex; gap:6px; flex-wrap:wrap; margin-top:8px; }}
audio, video {{ width:100%; margin-top:8px; border-radius:8px; }}
.stage-panel {{ position:sticky; top:78px; background:var(--panel); border:1px solid var(--border); border-radius:10px; overflow:hidden; display:flex; flex-direction:column; min-height:76vh; }}
.stage-bar {{ display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap; padding:10px 14px; border-bottom:1px solid var(--border); background:var(--panel2); }}
.stage-title {{ font:600 13px/1.3 inherit; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; max-width:48ch; }}
.stage-body {{ flex:1; display:flex; align-items:center; justify-content:center; padding:12px; background:var(--bg); overflow:auto; min-height:66vh; }}
.stage-body iframe {{ width:100%; height:70vh; border:0; background:#ffffff; border-radius:6px; }}
.stage-body img {{ max-width:100%; max-height:70vh; transform-origin:top center; border-radius:6px; transition:transform 120ms ease; }}
.stage-empty {{ color:var(--muted); text-align:center; max-width:42ch; }}
.wp-list {{ margin:0; padding-left:18px; display:grid; gap:6px; }}
table {{ width:100%; border-collapse:collapse; font-size:11px; background:var(--panel2); border:1px solid var(--border); }}
th, td {{ text-align:left; padding:7px 9px; border-bottom:1px solid var(--border); word-break:break-all; }}
code {{ font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:11px; }}
body.is-presenting .layout {{ grid-template-columns:1fr; max-width:none; padding:8px; }}
body.is-presenting .sidebar {{ display:none; }}
body.is-presenting .stage-panel {{ position:static; min-height:88vh; }}
body.is-presenting .stage-body iframe, body.is-presenting .stage-body img {{ height:82vh; max-height:82vh; }}
@media (max-width: 960px) {{
  .layout {{ grid-template-columns:1fr; }}
  .stage-panel {{ position:static; min-height:55vh; }}
}}
@media print {{
  .topbar .actions, .stage-panel, .search, .link-row, .tabs {{ display:none !important; }}
  .layout {{ display:block; }}
}}
</style>
</head>
<body>
<header class="topbar">
  <div class="brand">
    <span class="badge">AIR-GAPPED COURTROOM BINDER 2.0 · {html.escape(COURTROOM_BINDER_SCHEMA)} · {html.escape(scope_badge)}</span>
    <h1>{html.escape(matter_name)}</h1>
    <p class="sub">Matter: <code>{html.escape(matter_slug)}</code> · Exported: {html.escape(generated_at)} · {len(exhibits)} exhibit(s) · {len(clip_items)} clip(s) · {len(checksums)} verified file(s)</p>
  </div>
  <div class="actions">
    <button type="button" class="btn" id="present-btn">Present View</button>
    <button type="button" class="btn" id="print-btn">Print Index</button>
  </div>
</header>
<main class="layout">
  <div class="sidebar">
    <section class="section">
      <h2>Original Exhibits &amp; Media</h2>
      <input class="search" type="search" id="exhibit-filter" placeholder="Filter exhibits &amp; clips (j/k to step)…" aria-label="Filter exhibits">
      <div class="grid" id="exhibit-list">
        {"".join(exhibit_rows) or '<p class="sub">No original exhibits were retained in this matter.</p>'}
      </div>
    </section>
    {clips_section}
    {dossier_section}
    {triage_section}
    <section class="section">
      <h2>Work Product, Reports &amp; Transcripts</h2>
      <ul class="wp-list">{wp_rows or '<li class="sub">No work-product files included.</li>'}</ul>
    </section>
    <section class="section">
      <h2>Cryptographic Integrity Manifest (SHA-256)</h2>
      <p class="sub">Verify any file offline against <code>{html.escape(MANIFEST_MEMBER)}</code> using <code>sha256sum</code>.</p>
      <table>
        <thead><tr><th>Archive Path</th><th>Bytes</th><th>SHA-256</th></tr></thead>
        <tbody>{hash_rows}</tbody>
      </table>
    </section>
  </div>
  <aside class="stage-panel" id="evidence-stage" aria-label="Offline Exhibit Stage">
    <div class="stage-bar">
      <span class="stage-title" id="stage-title">Select an exhibit, clip, or report to preview offline</span>
      <div class="actions">
        <button type="button" class="btn" id="prev-exhibit-btn" title="Previous exhibit (k)">Prev</button>
        <button type="button" class="btn" id="next-exhibit-btn" title="Next exhibit (j)">Next</button>
        <button type="button" class="btn" id="zoom-out-btn" hidden>-</button>
        <button type="button" class="btn" id="zoom-reset-btn" hidden>100%</button>
        <button type="button" class="btn" id="zoom-in-btn" hidden>+</button>
        <a class="mini-link" id="stage-raw-link" href="#evidence-stage" hidden target="_blank">Open Raw</a>
      </div>
    </div>
    <div class="stage-body" id="stage-body">
      <p class="stage-empty">Click any exhibit, TIFF preview, audio/video clip, or work-product link on the left to inspect it without network access.</p>
    </div>
  </aside>
</main>
<script>
(() => {{
  const input = document.getElementById("exhibit-filter");
  if (input) {{
    input.addEventListener("input", () => {{
      const q = input.value.trim().toLowerCase();
      document.querySelectorAll("[data-filter-item]").forEach((el) => {{
        el.hidden = Boolean(q && !el.textContent.toLowerCase().includes(q));
      }});
    }});
  }}
  document.querySelectorAll("[data-tab]").forEach((btn) => {{
    btn.addEventListener("click", () => {{
      const tab = btn.getAttribute("data-tab");
      document.querySelectorAll("[data-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll("[data-dossier-cat]").forEach((card) => {{
        card.hidden = Boolean(tab !== "all" && card.getAttribute("data-dossier-cat") !== tab);
      }});
    }});
  }});
  const stageBody = document.getElementById("stage-body");
  const stageTitle = document.getElementById("stage-title");
  const rawLink = document.getElementById("stage-raw-link");
  const zOut = document.getElementById("zoom-out-btn");
  const zReset = document.getElementById("zoom-reset-btn");
  const zIn = document.getElementById("zoom-in-btn");
  let zoom = 1;
  let activeImg = null;
  function setZoom(next) {{
    zoom = Math.max(0.5, Math.min(3, next));
    if (activeImg) activeImg.style.transform = "scale(" + zoom + ")";
    if (zReset) zReset.textContent = Math.round(zoom * 100) + "%";
  }}
  if (zOut) zOut.addEventListener("click", () => setZoom(zoom - 0.25));
  if (zReset) zReset.addEventListener("click", () => setZoom(1));
  if (zIn) zIn.addEventListener("click", () => setZoom(zoom + 0.25));
  function openOnStage(src, type, title) {{
    if (!stageBody || !src) return;
    stageBody.innerHTML = "";
    activeImg = null;
    if (stageTitle) stageTitle.textContent = title || src;
    if (rawLink) {{ rawLink.href = src; rawLink.hidden = false; }}
    const isImg = type.startsWith("image/");
    if (zOut) zOut.hidden = !isImg;
    if (zReset) zReset.hidden = !isImg;
    if (zIn) zIn.hidden = !isImg;
    if (isImg) {{
      const img = document.createElement("img");
      img.src = src;
      img.alt = title || "Exhibit image";
      activeImg = img;
      setZoom(1);
      stageBody.appendChild(img);
    }} else if (type.startsWith("audio/")) {{
      const audio = document.createElement("audio");
      audio.controls = true;
      audio.preload = "metadata";
      audio.src = src;
      stageBody.appendChild(audio);
    }} else if (type.startsWith("video/")) {{
      const video = document.createElement("video");
      video.controls = true;
      video.preload = "metadata";
      video.src = src;
      stageBody.appendChild(video);
    }} else if (type.includes("pdf") || type.startsWith("text/") || type.includes("json")) {{
      const frame = document.createElement("iframe");
      frame.src = src;
      frame.title = title || "Exhibit preview";
      stageBody.appendChild(frame);
    }} else {{
      const msg = document.createElement("p");
      msg.className = "stage-empty";
      msg.textContent = "Binary file (" + type + "). Use Open Raw above to launch locally.";
      stageBody.appendChild(msg);
    }}
  }}
  document.addEventListener("click", (ev) => {{
    const trigger = ev.target && ev.target.closest ? ev.target.closest("[data-stage-src]") : null;
    if (!trigger) return;
    if (ev.metaKey || ev.ctrlKey || ev.shiftKey) return;
    ev.preventDefault();
    const card = trigger.closest("[data-exhibit-card]");
    document.querySelectorAll("[data-exhibit-card]").forEach((c) => c.classList.remove("is-active"));
    if (card) card.classList.add("is-active");
    openOnStage(
      trigger.getAttribute("data-stage-src"),
      trigger.getAttribute("data-stage-type") || "",
      trigger.getAttribute("data-stage-title") || "",
    );
  }});
  const cards = Array.from(document.querySelectorAll("[data-exhibit-card]"));
  let currentIdx = -1;
  function selectExhibit(idx) {{
    if (!cards.length) return;
    currentIdx = (idx + cards.length) % cards.length;
    const card = cards[currentIdx];
    const btn = card.querySelector("[data-stage-src]");
    if (btn) btn.click();
  }}
  const prevBtn = document.getElementById("prev-exhibit-btn");
  const nextBtn = document.getElementById("next-exhibit-btn");
  if (prevBtn) prevBtn.addEventListener("click", () => selectExhibit(currentIdx <= 0 ? cards.length - 1 : currentIdx - 1));
  if (nextBtn) nextBtn.addEventListener("click", () => selectExhibit(currentIdx + 1));
  document.addEventListener("keydown", (ev) => {{
    const tag = ev.target && ev.target.tagName ? ev.target.tagName.toLowerCase() : "";
    if (tag === "input" || tag === "textarea") return;
    if (ev.key === "j") selectExhibit(currentIdx + 1);
    else if (ev.key === "k") selectExhibit(currentIdx <= 0 ? cards.length - 1 : currentIdx - 1);
  }});
  const presentBtn = document.getElementById("present-btn");
  if (presentBtn) {{
    presentBtn.addEventListener("click", () => {{
      const active = document.body.classList.toggle("is-presenting");
      presentBtn.textContent = active ? "Exit Present" : "Present View";
    }});
  }}
  const printBtn = document.getElementById("print-btn");
  if (printBtn) printBtn.addEventListener("click", () => window.print());
  if (cards.length) selectExhibit(0);
}})();
</script>
</body>
</html>
"""
    return document.encode("utf-8")


def build_courtroom_binder_artifact(
    *,
    matter,
    base_artifact: ExportArtifact,
    source_store,
    documents: list,
    bench=None,
    max_bytes: int = MAX_COURTROOM_BINDER_BYTES,
    trial_prep_dossiers: list[dict[str, object]] | None = None,
    clips: list[dict[str, object]] | None = None,
    triage_proposals: list[dict[str, object]] | None = None,
    scope: str = "all",
) -> ExportArtifact:
    """Package a self-contained offline Courtroom Binder ZIP with SHA-256 manifest."""
    from .modules.discovery_review.tiff_preview import TiffPreviewError, render_tiff_frame_bytes

    generated_at = datetime.now(timezone.utc).isoformat()
    total_bytes = 0
    checksums: list[dict[str, object]] = []
    work_product_members: list[str] = []
    exhibits: list[dict[str, object]] = []
    rendered_clips: list[dict[str, object]] = []
    triage_items = list(triage_proposals or ())

    def _write_member(zf: zipfile.ZipFile, member_path: str, payload: bytes) -> dict[str, object]:
        nonlocal total_bytes
        total_bytes += len(payload)
        if total_bytes > max_bytes:
            raise ExportProblem(
                f"Courtroom binder exceeds the {max_bytes // (1024 * 1024)} MiB offline export limit."
            )
        zf.writestr(member_path, payload)
        digest = hashlib.sha256(payload).hexdigest()
        entry = {"path": member_path, "bytes": len(payload), "sha256": digest}
        checksums.append(entry)
        return entry

    def _write_file_member(zf: zipfile.ZipFile, member_path: str, file_path: Path) -> dict[str, object]:
        nonlocal total_bytes
        remaining = max_bytes - total_bytes
        file_size = file_path.stat().st_size
        if file_size > remaining:
            raise ExportProblem(
                f"Courtroom binder exceeds the {max_bytes // (1024 * 1024)} MiB offline export limit."
            )
        hasher = hashlib.sha256()
        written = 0
        with file_path.open("rb") as src, zf.open(member_path, "w") as dst:
            while chunk := src.read(65536):
                written += len(chunk)
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    raise ExportProblem(
                        f"Courtroom binder exceeds the {max_bytes // (1024 * 1024)} MiB offline export limit."
                    )
                hasher.update(chunk)
                dst.write(chunk)
        entry = {"path": member_path, "bytes": written, "sha256": hasher.hexdigest()}
        checksums.append(entry)
        return entry

    store_root = Path(source_store.root).resolve()

    with tempfile.SpooledTemporaryFile(max_size=_SPOOL_THRESHOLD_BYTES) as spool:
        with zipfile.ZipFile(spool, mode="w", compression=zipfile.ZIP_DEFLATED) as out_zip:
            with zipfile.ZipFile(io.BytesIO(base_artifact.body), mode="r") as base_zip:
                for info in base_zip.infolist():
                    if info.is_dir():
                        continue
                    member = f"work-product/{info.filename.lstrip('/')}"
                    _write_member(out_zip, member, base_zip.read(info.filename))
                    work_product_members.append(member)

            seen_paths: set[str] = set()
            for document in documents:
                try:
                    source_path = Path(
                        source_store.source_path(document.document_id, verify_digest=True)
                    ).resolve()
                except (KeyError, OSError, ValueError) as exc:
                    raise ExportProblem(
                        f"Original source verification failed for exhibit '{document.display_name}'; "
                        "cannot produce a complete courtroom binder."
                    ) from exc
                if not source_path.is_file() or not source_path.is_relative_to(store_root):
                    raise ExportProblem(
                        f"Original source file is missing or outside managed storage for exhibit '{document.display_name}'."
                    )
                remaining = max_bytes - total_bytes
                file_size = source_path.stat().st_size
                if file_size > remaining:
                    raise ExportProblem(
                        f"Courtroom binder exceeds the {max_bytes // (1024 * 1024)} MiB offline export limit."
                    )
                with source_path.open("rb") as handle:
                    payload = handle.read(remaining + 1)
                if len(payload) > remaining:
                    raise ExportProblem(
                        f"Courtroom binder exceeds the {max_bytes // (1024 * 1024)} MiB offline export limit."
                    )
                expected_digest = getattr(document, "digest", "") or getattr(document, "sha256", "") or ""
                if expected_digest and hashlib.sha256(payload).hexdigest() != expected_digest:
                    raise ExportProblem(
                        f"Original source bytes changed during export for exhibit '{document.display_name}'; "
                        "cannot produce a verified courtroom binder."
                    )
                member_name = _safe_exhibit_filename(document.document_id, document.display_name)
                member = f"originals/{member_name}"
                if member in seen_paths:
                    continue
                seen_paths.add(member)
                entry = _write_member(out_zip, member, payload)
                media_type = str(getattr(document, "media_type", "") or "")
                preview_path = ""
                if media_type.casefold() in {"image/tiff", "image/tif"} or member_name.casefold().endswith((".tif", ".tiff")):
                    try:
                        preview_png, _frames = render_tiff_frame_bytes(payload, frame=1)
                        preview_member = f"previews/{PurePosixPath(member_name).stem}_p1.png"
                        if preview_member not in seen_paths and (total_bytes + len(preview_png) <= max_bytes):
                            _write_member(out_zip, preview_member, preview_png)
                            seen_paths.add(preview_member)
                            preview_path = preview_member
                    except (TiffPreviewError, ValueError):
                        preview_path = ""
                exhibits.append(
                    {
                        **entry,
                        "document_id": document.document_id,
                        "display_name": document.display_name,
                        "media_type": media_type,
                        "preview_path": preview_path,
                    }
                )

            if clips is not None:
                for idx, clip in enumerate(clips, 1):
                    clip_bytes = clip.get("bytes")
                    if not isinstance(clip_bytes, (bytes, bytearray)) or not clip_bytes:
                        continue
                    clip_name = _safe_exhibit_filename(
                        str(clip.get("clip_id") or f"clip-{idx}"),
                        str(clip.get("filename") or f"clip_{idx}.wav"),
                    )
                    clip_member = f"clips/{clip_name}"
                    if clip_member in seen_paths:
                        continue
                    seen_paths.add(clip_member)
                    clip_entry = _write_member(out_zip, clip_member, bytes(clip_bytes))
                    rendered_clips.append({
                        **clip_entry,
                        "clip_id": str(clip.get("clip_id") or ""),
                        "document_id": str(clip.get("document_id") or ""),
                        "source_name": str(clip.get("source_name") or ""),
                        "title": str(clip.get("title") or clip_name),
                        "start_ms": int(clip.get("start_ms") or 0),
                        "end_ms": int(clip.get("end_ms") or 0),
                        "media_type": str(clip.get("media_type") or "audio/wav"),
                    })
            elif bench is not None:
                from .local_tools import resolve_binary
                from .media_evidence import render_clip

                if resolve_binary("ffmpeg"):
                    with tempfile.TemporaryDirectory(prefix="exculpata-binder-clips-") as tmp_dir:
                        tmp_root = Path(tmp_dir)
                        for doc in documents:
                            media_type = str(getattr(doc, "media_type", "") or "").casefold()
                            if not (media_type.startswith("audio/") or media_type.startswith("video/")):
                                continue
                            try:
                                doc_clips = bench.workspace.media_clips(matter.matter_id, doc.document_id, doc.version_id)
                            except (KeyError, AttributeError, WorkspaceProblem):
                                continue
                            if not doc_clips:
                                continue
                            try:
                                src_path = Path(source_store.source_path(doc.document_id, verify_digest=True)).resolve()
                            except (KeyError, OSError, ValueError):
                                continue
                            if not src_path.is_file() or not src_path.is_relative_to(store_root):
                                continue
                            has_video = media_type.startswith("video/")
                            suffix = ".mp4" if has_video else ".wav"
                            for clip in doc_clips:
                                if total_bytes >= max_bytes:
                                    raise ExportProblem(
                                        f"Courtroom binder exceeds the {max_bytes // (1024 * 1024)} MiB offline export limit."
                                    )
                                safe_name = _safe_exhibit_filename(clip.clip_id, f"{clip.title or 'clip'}{suffix}")
                                clip_member = f"clips/{safe_name}"
                                if clip_member in seen_paths:
                                    clip_member = f"clips/{len(rendered_clips)}_{safe_name}"
                                out_path = tmp_root / PurePosixPath(clip_member).name
                                try:
                                    try:
                                        render_clip(src_path, clip, has_video=has_video, output=out_path)
                                    except (ValueError, RuntimeError, OSError):
                                        continue
                                    if not out_path.is_file() or out_path.stat().st_size == 0:
                                        continue
                                    seen_paths.add(clip_member)
                                    clip_entry = _write_file_member(out_zip, clip_member, out_path)
                                    rendered_clips.append({
                                        **clip_entry,
                                        "clip_id": clip.clip_id,
                                        "document_id": doc.document_id,
                                        "source_name": doc.display_name,
                                        "title": clip.title or out_path.name,
                                        "start_ms": int(clip.start_ms),
                                        "end_ms": int(clip.end_ms),
                                        "media_type": "video/mp4" if has_video else "audio/wav",
                                    })
                                finally:
                                    out_path.unlink(missing_ok=True)

            index_bytes = _render_offline_index(
                matter_name=matter.display_name,
                matter_slug=matter.slug,
                generated_at=generated_at,
                exhibits=exhibits,
                work_product_members=work_product_members,
                checksums=list(checksums),
                trial_prep_dossiers=trial_prep_dossiers,
                rendered_clips=rendered_clips,
                triage_proposals=triage_items,
                scope=scope,
            )
            _write_member(out_zip, INDEX_MEMBER, index_bytes)

            manifest = {
                "schema": COURTROOM_BINDER_SCHEMA,
                "matter_slug": matter.slug,
                "matter_name": matter.display_name,
                "generated_at": generated_at,
                "scope": scope,
                "original_source_files_included": True,
                "clip_count": len(rendered_clips),
                "triage_proposal_count": len(triage_items),
                "total_files": len(checksums),
                "total_bytes": total_bytes,
                "files": checksums,
            }
            out_zip.writestr(MANIFEST_MEMBER, (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))

        spool.seek(0)
        zip_body = spool.read()

    filename = f"{matter.slug}-courtroom-binder.zip"
    return ExportArtifact(
        filename=filename,
        media_type="application/zip",
        body=zip_body,
    )


def _classify_dossier_category(title: str, body: str, item_type: str) -> str:
    text = f"{title} {body}".casefold()
    if any(k in text for k in ("witness dossier", "cross-examination dossier", "witness cross-examination")):
        return "witness_dossier"
    if any(k in text for k in ("element map", "element proof map", "proof matrix")):
        return "element_map"
    if any(k in text for k in ("discovery demand", "discovery deficiency", "supplemental demand", "missing bates")):
        return "discovery_demand"
    if any(k in text for k in ("investigation plan", "coverage checkpoint")):
        return "investigation_plan"
    return ""


def _collect_trial_prep_dossiers(bench, matter_id: str, actor_id: str) -> list[dict[str, object]]:
    items = bench.workspace.all_notebook_items(matter_id, actor_id)
    dossiers: list[dict[str, object]] = []
    for item in items:
        status = str(getattr(item, "status", "") or "").strip().casefold()
        if status == "dismissed":
            continue
        title = str(getattr(item, "title", "") or "").strip()
        body = str(getattr(item, "body", "") or "").strip()
        item_type = str(getattr(item, "item_type", "") or "").strip().casefold()
        category = _classify_dossier_category(title, body, item_type)
        if not category:
            continue
        doc_ids = sorted({
            str(getattr(ref, "document_id", "") or "")
            for ref in bench.workspace.notebook_references(matter_id, actor_id, item.item_id)
            if getattr(ref, "document_id", "")
        })
        dossiers.append({
            "category": category,
            "title": title,
            "detail": body,
            "status": status or "confirmed",
            "document_ids": doc_ids,
        })
    return dossiers


def _collect_triage_proposals(bench, matter_id: str, actor_id: str) -> list[dict[str, object]]:
    from .discovery_triage import build_discovery_triage_briefing
    from .workbench_assistant import WorkbenchToolBackend

    backend = WorkbenchToolBackend(bench, actor_id)
    briefing = build_discovery_triage_briefing(backend, matter_id, limit=25)
    return [
        {
            "proposal_id": p.proposal_id,
            "category": p.category,
            "label": p.label,
            "title": p.title,
            "detail": p.detail,
            "citations": [dict(c) for c in p.citations],
        }
        for p in briefing.proposals
    ]


def _extract_payload_doc_ids(value: object, out: set[str], *, depth: int = 0) -> None:
    if depth > 6:
        return
    if isinstance(value, dict):
        doc_id = value.get("document_id")
        if isinstance(doc_id, str) and doc_id:
            out.add(doc_id)
        for child in value.values():
            _extract_payload_doc_ids(child, out, depth=depth + 1)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _extract_payload_doc_ids(child, out, depth=depth + 1)


def _collect_cited_document_ids(bench, matter_id: str, actor_id: str, documents) -> set[str]:
    cited: set[str] = set()
    for item in bench.workspace.all_notebook_items(matter_id, actor_id, include_dismissed=False):
        for ref in bench.workspace.notebook_references(matter_id, actor_id, item.item_id):
            doc_id = str(getattr(ref, "document_id", "") or "")
            if doc_id:
                cited.add(doc_id)
    for conv in bench.workspace.conversations(matter_id):
        for msg in bench.workspace.messages(matter_id, conv.conversation_id):
            _extract_payload_doc_ids(getattr(msg, "payload", None), cited)
    for doc in documents:
        try:
            if bench.workspace.media_clips(matter_id, doc.document_id, doc.version_id):
                cited.add(doc.document_id)
        except (KeyError, AttributeError, WorkspaceProblem):
            continue
    return cited


def install_courtroom_binder_routes(
    app,
    *,
    bench,
    auth_context,
    require_matter_bundle_response_lease,
    response_lease_matter,
    prepare_matter_work_product,
    download_response,
    audit,
) -> None:
    """Register the opt-in offline Courtroom Binder download route."""

    @app.get(
        "/matters/{slug}/courtroom-binder",
        dependencies=[Depends(require_matter_bundle_response_lease)],
    )
    def download_courtroom_binder(request: Request, slug: str, scope: str = "all"):
        context = auth_context(request)
        matter = response_lease_matter(request, slug)
        lifecycle = bench.workspace.matter_lifecycle(matter.matter_id)
        if getattr(lifecycle, "state", "") == "purge_failed":
            return PlainTextResponse(
                "Courtroom binder export is unavailable while matter deletion recovery is pending; "
                "quarantined source files cannot be reopened.",
                status_code=409,
            )
        scope_mode = "cited" if scope.strip().casefold() == "cited" else "all"
        try:
            base_artifact = prepare_matter_work_product(request, slug)
            source_store = bench.source_store(matter)
            all_documents = list(source_store.documents.values())
            if scope_mode == "cited":
                cited_ids = _collect_cited_document_ids(bench, matter.matter_id, context.principal_id, all_documents)
                documents = [doc for doc in all_documents if doc.document_id in cited_ids]
            else:
                documents = all_documents
            dossiers = _collect_trial_prep_dossiers(bench, matter.matter_id, context.principal_id)
            triage = _collect_triage_proposals(bench, matter.matter_id, context.principal_id)
            binder_artifact = build_courtroom_binder_artifact(
                matter=matter,
                base_artifact=base_artifact,
                source_store=source_store,
                documents=documents,
                bench=bench,
                trial_prep_dossiers=dossiers,
                triage_proposals=triage,
                scope=scope_mode,
            )
        except (ExportProblem, WorkspaceProblem) as exc:
            return PlainTextResponse(str(exc), status_code=409)
        audit(
            request,
            "courtroom_binder_export",
            "success",
            context=context,
            matter=matter,
            object_type="matter",
            object_id=matter.matter_id,
            details={"kind": "matter", "format": "zip", "source_count": len(documents)},
        )
        return download_response(request, binder_artifact)
