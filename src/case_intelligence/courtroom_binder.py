"""Air-gapped offline Courtroom Binder 4.0 export built on the shared export-readiness helper."""
from __future__ import annotations

import base64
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

from .courtroom_disclosure import build_snapshot, package_opening, public_digest, review_material
from .courtroom_deck import collect_slides, render_slides
from .courtroom_integrity import (
    COURTROOM_BINDER_SCHEMA, INDEX_MEMBER, MANIFEST_MEMBER, MAX_COURTROOM_BINDER_BYTES,
    canonical, safe_member, verify_bound_proof,
)
from .portable_proof import JURY_MEMBER, PROOF_MEMBER, verify_zip
from .source_roles import export_role_snapshot
from .export_contracts import ExportArtifact, ExportProblem
from .store_records import WorkspaceProblem

_SPOOL_THRESHOLD_BYTES = 32 * 1024 * 1024
_STATIC = Path(__file__).with_name("static")


def _asset(stem: str, extension: str) -> str:
    if not re.fullmatch(r"[a-z-]+", stem) or extension not in (".css", ".js"):
        raise ValueError("Invalid binder asset")
    return (_STATIC / stem).with_suffix(extension).read_text(encoding="utf-8")


def _jury_asset():
    script = _asset("courtroom-merkle", ".js") + "\n" + _asset("courtroom-jury", ".js")
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode("ascii")
    css = _asset("courtroom-jury", ".css")
    body = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; connect-src 'none'; base-uri 'none'; form-action 'none'; img-src blob:; media-src blob:; style-src 'unsafe-inline'; script-src 'sha256-{digest}'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Exhibit display</title><style>{css}</style></head>
<body><main id="screen"></main><script>{script}</script></body></html>"""
    return body.encode(), digest


def _offline_styles():
    tokens = _asset("theme-tokens", ".css")
    # Reuse the approved palettes, dropping every font URL for disconnected viewing.
    tokens = tokens[tokens.index(":root"):]
    return tokens + _asset("courtroom-binder", ".css")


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
    total_sec, fraction = divmod(max(int(ms), 0), 1000)
    hours, rem = divmod(total_sec, 3600)
    minutes, seconds = divmod(rem, 60)
    hours_part = f"{hours:02d}:" if hours else ""
    return f"{hours_part}{minutes:02d}:{seconds:02d}.{fraction:03d}"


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
    evidence: dict,
    proofs: list[dict],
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
                f'<audio controls preload="metadata" data-media-src="{html.escape(path, quote=True)}">'
                "Offline audio playback unavailable in this browser.</audio>"
            )
        elif media_type.startswith("video/"):
            media_html = (
                f'<video controls preload="metadata" data-media-src="{html.escape(path, quote=True)}">'
                "Offline video playback unavailable in this browser.</video>"
            )
        preview_badge = ' · Preview ready' if item.get("preview_path") else ""
        exhibit_rows.append(
            f'<article class="card" data-filter-item data-exhibit-card data-exhibit-idx="{idx}">'
            '<div class="card-head"><a href="#evidence-stage" '
            f'data-stage-src="{html.escape(st_src, quote=True)}" '
            f'data-stage-type="{html.escape(st_type, quote=True)}" '
            f'data-stage-title="{html.escape(name, quote=True)}"><strong>{html.escape(name)}</strong></a>'
            f'<span class="pill">{html.escape(media_type or "file")} · {size_kb} KiB{preview_badge}</span></div>'
            f'<div class="meta">Path: <code>{html.escape(path)}</code> · SHA-256: <code>{html.escape(digest_short)}…</code></div>'
            f'<div class="link-row"><button type="button" class="mini-btn" '
            f'data-stage-src="{html.escape(st_src, quote=True)}" '
            f'data-stage-type="{html.escape(st_type, quote=True)}" '
            f'data-stage-title="{html.escape(name, quote=True)}">Open in Stage</button>'
            f'<a class="mini-link" data-original="{html.escape(path, quote=True)}" download hidden>Original File</a></div>'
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
            f'<video controls preload="metadata" data-media-src="{html.escape(cpath, quote=True)}">'
            "Offline clip video unavailable.</video>"
            if ctype.startswith("video/")
            else f'<audio controls preload="metadata" data-media-src="{html.escape(cpath, quote=True)}">'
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
            f'<h2>Rendered Media Clips ({len(clip_rows)})</h2>'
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
            for c in p_cites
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
        '<a href="#evidence-stage" '
        f'data-stage-src="{html.escape(member, quote=True)}" '
        f'data-stage-type="{"text/html" if member.casefold().endswith(".html") else "text/plain"}" '
        f'data-stage-title="{html.escape(member, quote=True)}">'
        f'<code>{html.escape(member)}</code></a>'
        "</li>"
        for member in work_product_members
    )
    hash_rows = "".join(
        "<tr>"
        f"<td><code>{html.escape(str(row['path']))}</code>"
        f'<br><output data-member="{html.escape(str(row["path"]), quote=True)}">Unchecked</output></td>'
        f"<td>{int(row['bytes']):,}</td>"
        f"<td><code>{html.escape(str(row['sha256']))}</code></td>"
        "</tr>"
        for row in checksums
    )
    scope_badge = "Cited Exhibits Only" if scope == "cited" else "All Retained Exhibits"

    compiled_section = ""
    if any(item["path"] == "review/discovery.json" for item in evidence["files"]):
        compiled_section = (
            '<section class="section"><h2>Compiled discovery</h2>'
            '<p>Private review leads and conditional models. Verify the originals, assumptions and gaps.</p>'
            '<a href="review/discovery.json" download>Save cited findings and calculation steps (JSON)</a>'
            f'<p>{len(evidence["solver_gaps"])} open review gaps</p></section>'
        )
    evidence_digest = hashlib.sha256(canonical(evidence)).hexdigest()
    payload = base64.b64encode(canonical({"evidence": evidence, "proofs": proofs})).decode("ascii")
    script = "\n".join(_asset(asset, ".js") for asset in (
        "courtroom-integrity", "courtroom-replay", "courtroom-merkle", "courtroom-console",
        "courtroom-supplement", "courtroom-binder",
    ))
    script_digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode("ascii")
    jury_hash = _jury_asset()[1]
    document = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="evidence-sha256" content="{evidence_digest}">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; connect-src 'none'; base-uri 'none'; form-action 'none'; img-src file: blob:; media-src file: blob:; frame-src file: blob:; style-src 'unsafe-inline'; script-src 'sha256-{script_digest}' 'sha256-{jury_hash}'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(matter_name)} — Offline Courtroom Binder 4.0</title>
<style>{_offline_styles()}</style>
</head>
<body>
<header class="topbar">
  <div class="brand">
    <span class="badge">AIR-GAPPED COURTROOM BINDER 4.0 · {html.escape(COURTROOM_BINDER_SCHEMA)} · {html.escape(scope_badge)}</span>
    <h1>{html.escape(matter_name)}</h1>
    <p class="sub">Matter: <code>{html.escape(matter_slug)}</code> · Exported: {html.escape(generated_at)} · {len(exhibits)} exhibit(s) · {len(clip_items)} clip(s) · {len(proofs)} proof(s) · {evidence["omitted_proof_count"]} out of scope</p>
  </div>
  <div class="actions">
    <button type="button" class="btn" id="verify-btn">Verify folder</button>
    <input id="folder" type="file" webkitdirectory multiple hidden>
    <button type="button" class="btn" id="present-btn" disabled>Present deck · {len(evidence["deck"])}</button>
    <button type="button" class="btn" id="print-btn">Print Index</button>
  </div>
</header>
<main class="layout">
  <div class="sidebar">
    <section class="section integrity">
      <h2>Chain of custody</h2>
      <label for="trusted-root">Independent Merkle root</label>
      <input class="search" id="trusted-root" autocomplete="off" spellcheck="false" maxlength="64" placeholder="Paste 64 hexadecimal characters">
      <output id="merkle-state" aria-live="polite">Locked · Enter a trusted root and verify the folder</output>
      <output id="proof-state" aria-live="polite">Checking embedded proof chains…</output>
      <output id="folder-state" aria-live="polite">Files unchecked</output>
      <p class="sub">Choose the extracted folder to check every file locally. Browser verification checks file hashes,
      manifest binding, support tokens, coverage and calculation receipts. The standalone verifier replays
      the portable proof. Reopen the original in the application to check extraction and claim wording.
      Compare the manifest hash with a separately retained copy before presenting. Integrity checks cannot establish the truth of an account.</p>
      <code id="root-hash"></code>
      <details id="proof-list"><summary>Review calculations and gaps</summary></details>
    </section>
    <section class="section" id="supplement">
      <h2>Compare a supplement</h2>
      <p class="sub">Verify this folder first. Choose an earlier full binder for the same matter and scope.
        Use the two roots retained separately. The comparison stays on this device.</p>
      <label for="previous-root">Earlier Merkle root</label>
      <input class="search" id="previous-root" autocomplete="off" spellcheck="false" maxlength="64">
      <label for="previous-folder">Earlier binder folder</label>
      <input type="file" id="previous-folder" webkitdirectory multiple>
      <label for="saved-diff">Saved receipt to check (optional)</label>
      <input type="file" id="saved-diff" accept=".json,application/json">
      <button class="btn" type="button" id="compare-folders" disabled>Compare verified folders</button>
      <p id="comparison-state" class="sub" role="status">Waiting for both folders and roots.</p>
      <div id="comparison-report"></div>
      <a id="comparison-save" download="supplement-receipt.json" hidden>Save private comparison receipt</a>
    </section>
    <section class="section" id="counsel">
      <h2>Cross-examination · private</h2>
      <select class="search" id="chapter" aria-label="Chapter" disabled></select>
      <p id="question"></p><p id="question-cite" class="meta pre"></p>
      <div class="actions"><button class="btn" id="admits" disabled>Admits</button>
      <button class="btn" id="denies" disabled>Denies or forgets</button></div>
      <label for="notes">Counsel notes · cleared on reload</label>
      <textarea id="notes" class="search" rows="3" autocomplete="off"></textarea>
      <details><summary>Calculation chains and clock conflicts</summary><div id="math"></div></details>
    </section>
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
    {compiled_section}
    <section class="section">
      <h2>Work Product, Reports &amp; Transcripts</h2>
      <ul class="wp-list">{wp_rows or '<li class="sub">No work-product files included.</li>'}</ul>
    </section>
    <section class="section">
      <h2>Cryptographic Integrity Manifest (SHA-256)</h2>
      <p class="sub">Hashes are listed in <code>{html.escape(MANIFEST_MEMBER)}</code>.</p>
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
        <a class="mini-link" id="stage-raw-link" download hidden>Download file</a>
      </div>
    </div>
    <div class="stage-bar" id="projection">
      <div class="actions">
        <button class="btn" id="launch" disabled>Launch Jury Display</button>
        <button class="btn" id="blank" disabled>Blank display</button>
        <output id="projection-state" aria-live="polite">Display offline</output>
      </div>
      <div class="actions">
        <select id="primary" aria-label="First exhibit" disabled></select>
        <select id="secondary" aria-label="Second exhibit" disabled></select>
      </div>
      <div class="actions">
        <button class="btn" id="publish" disabled>Publish Exhibit</button>
        <button class="btn" id="zoom" disabled>Zoom Callout Box</button>
        <button class="btn" id="pair" disabled>Side-by-Side Impeachment</button>
        <button class="btn" id="play" disabled>Play Synchronized Clips</button>
      </div>
      <label class="sub" for="sync"><input type="checkbox" id="sync" disabled>
        I verified from the source clocks that these two clip starts coincide.</label>
    </div>
    <div class="stage-body" id="stage-body">
      <p class="stage-empty">Click any exhibit, TIFF preview, audio/video clip, or work-product link on the left to inspect it without network access.</p>
    </div>
  </aside>
</main>
<dialog id="deck" aria-labelledby="deck-title">
  <header class="stage-bar">
    <h2 id="deck-title"></h2>
    <div class="actions">
      <button class="btn" id="deck-back">Previous</button>
      <span id="deck-position" aria-live="polite"></span>
      <button class="btn" id="deck-forward">Next</button>
      <button class="btn" id="deck-close">Exit</button>
    </div>
  </header>
  <div id="deck-panels"></div>
  <footer id="deck-clock"></footer>
</dialog>
<script type="application/octet-stream" id="binder-data">{payload}</script>
<script>{script}</script>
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
    actor_id: str | None = None,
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
    deck, clip_requests = (collect_slides(bench, matter, source_store, actor_id, documents)
                           if actor_id else ([], {}))
    paths = set()

    def _admit(member):
        key = member.casefold()
        if not safe_member(member) or key in paths:
            raise ExportProblem("The export contains an unsafe or duplicate archive path.")
        paths.add(key)

    def _write_member(zf: zipfile.ZipFile, member_path: str, payload: bytes) -> dict[str, object]:
        nonlocal total_bytes
        _admit(member_path)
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
        _admit(member_path)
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

    from .workbench_assistant_vision import _load_verified_original_bytes
    from .modules.discovery_review.production.repository import document_bates_label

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
                remaining = max_bytes - total_bytes
                if document.size > remaining:
                    raise ExportProblem(
                        f"Courtroom binder exceeds the {max_bytes // (1024 * 1024)} MiB offline export limit."
                    )
                payload, _ = _load_verified_original_bytes(bench, source_store, document, max_bytes=remaining)
                if (not document.version_id or not document.digest or payload is None
                        or len(payload) != document.size or hashlib.sha256(payload).hexdigest() != document.digest):
                    raise ExportProblem("Original source verification failed. Check each exhibit before exporting.")
                member_name = _safe_exhibit_filename(document.document_id, document.display_name)
                member = f"originals/{member_name}"
                seen_paths.add(member)
                entry = _write_member(out_zip, member, payload)
                media_type = str(getattr(document, "media_type", "") or "")
                label = document_bates_label(
                    bench.workspace.connection, bench.workspace._lock, matter.matter_id, document.document_id,
                    store=source_store,
                ) if bench else ""
                entry.update(document_id=document.document_id, source_version_id=document.version_id,
                             display_name=document.display_name, bates=label, media_type=media_type)
                preview_path = ""
                if media_type.casefold() in {"image/tiff", "image/tif"} or member_name.casefold().endswith((".tif", ".tiff")):
                    try:
                        preview_png, _frames = render_tiff_frame_bytes(payload, frame=1)
                        preview_member = f"previews/{PurePosixPath(member_name).stem}_p1.png"
                        if preview_member not in seen_paths and (total_bytes + len(preview_png) <= max_bytes):
                            _write_member(out_zip, preview_member, preview_png).update(
                                document_id=document.document_id, source_version_id=document.version_id,
                                source_sha256=entry["sha256"], page_number=1,
                            )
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

            catalog = {entry["document_id"]: entry for entry in exhibits}
            selected, chapters, solver_rows, gaps, roles = set(catalog), [], [], [], {}
            if actor_id:
                selected, chapters, solver_rows, gaps, roles, compiled = review_material(
                    bench, matter, actor_id, documents)
                if compiled:
                    _write_member(out_zip, "review/discovery.json", canonical(compiled))
            if chapters:
                from .courtroom_deck import add_chapter_intervals
                add_chapter_intervals(matter, actor_id, chapters, clip_requests)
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
                            doc_clips = list(bench.workspace.media_clips(
                                matter.matter_id, doc.document_id, doc.version_id,
                            ))
                            saved = {(c.start_ms, c.end_ms) for c in doc_clips}
                            doc_clips.extend(clip for key, clip in clip_requests.get(doc.document_id, {}).items()
                                             if key not in saved)
                            if not doc_clips:
                                continue
                            # Decode the exact exported snapshot, never reopen a mutable input for FFmpeg.
                            src_path = tmp_root / "recording"
                            src_path.write_bytes(out_zip.read(catalog[doc.document_id]["path"]))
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
                                    clip_entry.update(document_id=doc.document_id, source_version_id=doc.version_id,
                                                      source_sha256=doc.digest, start_ms=clip.start_ms, end_ms=clip.end_ms)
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

            def write(name, data):
                return _write_member(out_zip, name, data)

            if bench:
                render_slides(bench, matter, source_store, documents, exhibits, deck, rendered_clips, write, chapters)
            proofs, omitted = [], 0
            if actor_id:
                for proof in _saved_proofs(bench, matter, actor_id):
                    if scope == "cited" and any(source["document_id"] not in catalog for source in proof["inventory"]):
                        omitted += 1
                        continue
                    population = (proof["inventory"] if any(
                        r["operation"] in {"reference_audit", "production_summary"} for r in proof["receipts"]
                    ) else proof["spans"])
                    with tempfile.TemporaryDirectory(prefix="exculpata-proof-") as staging:
                        originals = {}
                        for source in population:
                            key = source["document_id"]
                            if key in catalog and key not in originals:
                                member = catalog[key]["path"]
                                path = Path(staging) / PurePosixPath(member).name
                                path.write_bytes(out_zip.read(member))
                                originals[key] = path
                        if not verify_bound_proof(proof, matter.matter_id, catalog, originals,
                                                  expected_root=proof["root_sha256"]):
                            raise ExportProblem("Assistant proof verification failed. Review the cited versions.")
                    proofs.append(proof)
                    write(f"proofs/{len(proofs):04d}.json", canonical(proof)).update(root_sha256=proof["root_sha256"])

            write(JURY_MEMBER, _jury_asset()[0])
            write("verify_exculpata_proof.py", Path(__file__).with_name("portable_proof.py").read_bytes())
            evidence = {
                "chapters": chapters, "solver_gaps": gaps, "source_roles": roles,
                "schema": COURTROOM_BINDER_SCHEMA, "matter_id": getattr(matter, "matter_id", None),
                "matter_slug": matter.slug, "matter_name": matter.display_name,
                "generated_at": generated_at, "scope": scope, "original_source_files_included": True,
                "clip_count": len(rendered_clips), "triage_proposal_count": len(triage_items),
                "proof_count": len(proofs), "omitted_proof_count": omitted,
                "deck": deck, "files": list(checksums),
            }
            index_bytes = _render_offline_index(
                evidence=evidence, proofs=proofs,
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

            metadata = {**evidence, "evidence_sha256": hashlib.sha256(canonical(evidence)).hexdigest(),
                        "files": list(checksums)}
            snapshot = build_snapshot(metadata, proofs, selected, solver_rows)
            write(PROOF_MEMBER, canonical(snapshot))
            manifest = {**metadata, "total_files": len(checksums), "total_bytes": total_bytes, "files": checksums}
            encoded = canonical(manifest)
            if total_bytes + len(encoded) > max_bytes:
                raise ExportProblem("Courtroom binder exceeds the offline export limit.")
            out_zip.writestr(MANIFEST_MEMBER, encoded)

        spool.seek(0)
        zip_body = spool.read()

    try:
        verify_zip(zip_body, expected_root=snapshot["root_sha256"])
    except ValueError as exc:
        raise ExportProblem("The completed binder could not be verified. Prepare a new copy.") from exc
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

    proposals = []
    while True:
        backend = WorkbenchToolBackend(bench, actor_id)
        briefing = build_discovery_triage_briefing(backend, matter_id, limit=100, offset=len(proposals))
        proposals.extend({
            "proposal_id": p.proposal_id, "category": p.category, "label": p.label,
            "title": p.title, "detail": p.detail, "citations": [dict(c) for c in p.citations],
        } for p in briefing.proposals)
        if not briefing.has_more:
            return proposals
        if not briefing.proposals:
            raise ExportProblem("The triage export could not advance. Review the source inventory.")


def _unpack_proof(raw: dict):
    from .proof_bundle import unpack_proof

    try:
        return unpack_proof(raw)
    except (KeyError, TypeError, ValueError) as exc:
        raise ExportProblem("Saved proof data is invalid.") from exc


def _saved_proofs(bench, matter, actor_id):
    from .workbench_proof import replay_saved_proof

    workspace, matter_id = bench.workspace, matter.matter_id
    for conversation in workspace.conversations(matter_id):
        for message in workspace.messages(matter_id, conversation.conversation_id):
            assistant = message.payload.get("case_assistant")
            if message.role == "assistant" and isinstance(assistant, dict) and assistant.get("proof_bundle"):
                try:
                    yield replay_saved_proof(bench, matter, actor_id, message.payload)
                except (TypeError, IndexError, KeyError, ValueError, OSError) as exc:
                    raise ExportProblem("Saved proof no longer matches the evidence or answer.") from exc


def _extract_payload_doc_ids(value: object, out: set[str], *, depth: int = 0) -> None:
    if depth > 6:
        return
    if isinstance(value, dict):
        doc_id = value.get("document_id")
        if isinstance(doc_id, str) and doc_id:
            out.add(doc_id)
        for name, child in value.items():
            # Coverage may list the entire population. Only actual citations widen cited-only scope.
            if name == "proof_bundle" and isinstance(child, dict):
                out.update(s["document_id"] for s in _unpack_proof(child)["spans"])
            else:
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
    def download_courtroom_binder(request: Request, slug: str, scope: str = "all", disclose: str | None = None):
        context = auth_context(request)
        matter = response_lease_matter(request, slug)
        lifecycle = bench.workspace.matter_lifecycle(matter.matter_id)
        if getattr(lifecycle, "state", "") == "purge_failed":
            return PlainTextResponse(
                "Courtroom binder export is unavailable while matter deletion recovery is pending; "
                "quarantined source files cannot be reopened.",
                status_code=409,
            )
        if disclose is not None and (not disclose or len(request.query_params.getlist("disclose")) != 1):
            return PlainTextResponse("Choose one evidence record.", status_code=422)
        scope_mode = scope.strip().casefold()
        if scope_mode not in {"cited", "all"} or len(request.query_params.getlist("scope")) > 1:
            return PlainTextResponse("Choose one scope, all or cited.", status_code=422)
        try:
            initial_roles = export_role_snapshot(bench.workspace, matter.matter_id, context.principal_id)
            source_store = bench.source_store(matter)
            with source_store.mutation_guard():
                all_documents = list(source_store.documents.values())
                snapshot = {d.document_id: (d.version_id, d.digest) for d in all_documents}
            base_artifact = prepare_matter_work_product(request, slug)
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
                actor_id=context.principal_id,
                trial_prep_dossiers=dossiers,
                triage_proposals=triage,
                scope=scope_mode,
            )
            with zipfile.ZipFile(io.BytesIO(binder_artifact.body)) as exported:
                manifest = exported.read(MANIFEST_MEMBER)
                roles = json.loads(manifest)["source_roles"]
                digest = hashlib.sha256(manifest).hexdigest()
                proof = json.loads(exported.read(PROOF_MEMBER))
                if disclose is not None:
                    binder_artifact = package_opening(exported, proof, disclose)
                    digest = public_digest(binder_artifact.body)
            from .workbench_assistant import _verify_original_integrity

            with source_store.mutation_guard():
                current = {d.document_id: (d.version_id, d.digest) for d in source_store.documents.values()}
                if current != snapshot:
                    raise ExportProblem("Sources changed during export. Prepare the binder again.")
                try:
                    for doc in documents:
                        _verify_original_integrity(bench, source_store, doc.document_id)
                except (OSError, ValueError, KeyError) as exc:
                    raise ExportProblem("Original source verification failed during export.") from exc
                ids = {doc.document_id for doc in documents}
                final_roles = export_role_snapshot(bench.workspace, matter.matter_id, context.principal_id)
                current_roles = {r["document_id"]: r["source_role"] for r in final_roles if r["document_id"] in ids}
                if final_roles != initial_roles or roles != current_roles:
                    raise ExportProblem("Source roles changed. Prepare the export again.")
                bench.workspace.membership(matter.matter_id, context.principal_id)
        except (KeyError, PermissionError):
            return PlainTextResponse("Matter not found", status_code=404)
        except (ExportProblem, WorkspaceProblem) as exc:
            return PlainTextResponse(str(exc), status_code=409)
        except ValueError:
            return PlainTextResponse("The evidence changed or could not be verified. Review the sources.", status_code=409)
        audit(
            request,
            "courtroom_disclosure_export" if disclose is not None else "courtroom_binder_export",
            "success",
            context=context,
            matter=matter,
            object_type="matter",
            object_id=matter.matter_id,
            details={"kind": "matter", "format": "zip",
                     "source_count": len(documents)},
        )
        response = download_response(request, binder_artifact)
        response.headers["X-Exculpata-Root-SHA256"] = proof["root_sha256"]
        if disclose is not None:
            response.headers["X-Exculpata-Root-Kind"] = "independent-disclosure"
            response.headers["X-Exculpata-Proof-SHA256"] = digest
        else:
            response.headers["X-Exculpata-Root-Kind"] = "private-binder"
            response.headers["X-Courtroom-Manifest-SHA256"] = digest
        return response
