"""Air-gapped offline Courtroom Binder export built on the shared export-readiness helper."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import html
import io
import json
from pathlib import Path, PurePosixPath
import re
import zipfile

from fastapi import Depends, Request
from fastapi.responses import PlainTextResponse

from .work_product_exports import ExportArtifact, ExportProblem
from .workspace_store import WorkspaceProblem

COURTROOM_BINDER_SCHEMA = "exculpata-courtroom-binder-v1"
MAX_COURTROOM_BINDER_BYTES = 250 * 1024 * 1024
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


def _render_offline_index(
    *,
    matter_name: str,
    matter_slug: str,
    generated_at: str,
    exhibits: list[dict[str, object]],
    work_product_members: list[str],
    checksums: list[dict[str, object]],
    trial_prep_dossiers: list[dict[str, object]] | None = None,
) -> bytes:
    """Render a 100% self-contained, zero-external-URL offline HTML courtroom binder."""
    exhibit_rows: list[str] = []
    for item in exhibits:
        path = str(item["path"])
        name = str(item["display_name"])
        media_type = str(item.get("media_type") or "")
        size_kb = max(1, int(item["bytes"]) // 1024)
        digest_short = str(item["sha256"])[:16]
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
        exhibit_rows.append(
            '<article class="card" data-filter-item>'
            f'<div class="card-head"><a href="{html.escape(path, quote=True)}"><strong>{html.escape(name)}</strong></a>'
            f'<span class="pill">{html.escape(media_type or "file")} · {size_kb} KiB</span></div>'
            f'<div class="meta">Path: <code>{html.escape(path)}</code> · SHA-256: <code>{html.escape(digest_short)}…</code></div>'
            f"{media_html}"
            "</article>"
        )

    dossier_items = list(trial_prep_dossiers or ())
    dossier_rows: list[str] = []
    for d in dossier_items:
        cat = str(d.get("category") or "general").strip()
        title = str(d.get("title") or "Untitled dossier").strip()
        detail = str(d.get("detail") or d.get("body") or "").strip()
        status = str(d.get("status") or "confirmed").strip()
        dossier_rows.append(
            f'<article class="card" data-dossier-cat="{html.escape(cat, quote=True)}">'
            f'<div class="card-head"><strong>{html.escape(title)}</strong>'
            f'<span class="pill">{html.escape(cat)} · {html.escape(status)}</span></div>'
            f'<p class="meta" style="white-space:pre-wrap;">{html.escape(detail)}</p>'
            "</article>"
        )
    dossier_section = ""
    if dossier_rows:
        dossier_section = (
            '<section style="margin-top:32px;" id="trial-prep-dossiers">'
            "<h2>Trial-Prep Dossiers (Witnesses, Elements &amp; Discovery Demands)</h2>"
            '<div class="tabs" style="display:flex;gap:8px;flex-wrap:wrap;margin:12px 0;">'
            '<button type="button" class="tab-btn" data-tab="all">All</button>'
            '<button type="button" class="tab-btn" data-tab="witness_dossier">Witness Dossiers</button>'
            '<button type="button" class="tab-btn" data-tab="element_map">Element Proof Maps</button>'
            '<button type="button" class="tab-btn" data-tab="discovery_demand">Discovery Demands</button>'
            '<button type="button" class="tab-btn" data-tab="investigation_plan">Investigation Plans</button>'
            "</div>"
            f'<div class="grid">{"".join(dossier_rows)}</div>'
            "</section>"
        )

    wp_rows = "".join(
        f'<li><a href="{html.escape(member, quote=True)}"><code>{html.escape(member)}</code></a></li>'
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

    document = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(matter_name)} — Offline Courtroom Binder</title>
<style>
:root {{ --bg:#0d1014; --panel:#161b22; --border:#2b323c; --text:#eef1f4; --muted:#9aa4b2; --accent:#22d3ee; }}
@media (prefers-color-scheme: light) {{
  :root {{ --bg:#f7f8fa; --panel:#ffffff; --border:#d8dee6; --text:#161b22; --muted:#57606a; --accent:#0b7285; }}
}}
* {{ box-sizing:border-box; }}
body {{ margin:0; font:15px/1.55 system-ui,-apple-system,Segoe UI,sans-serif; background:var(--bg); color:var(--text); }}
.wrap {{ max-width:1040px; margin:0 auto; padding:28px 20px 64px; }}
header {{ border-bottom:1px solid var(--border); padding-bottom:18px; margin-bottom:24px; }}
.badge {{ display:inline-block; padding:3px 9px; border-radius:999px; border:1px solid var(--accent); color:var(--accent); font:600 12px/1.3 ui-monospace,monospace; }}
h1 {{ margin:10px 0 6px; font-size:28px; }}
.sub {{ color:var(--muted); margin:0; font-size:13px; }}
.search {{ width:100%; padding:10px 12px; margin:16px 0; border-radius:8px; border:1px solid var(--border); background:var(--panel); color:var(--text); font:inherit; }}
.tab-btn {{ padding:6px 12px; border-radius:8px; border:1px solid var(--border); background:var(--panel); color:var(--text); cursor:pointer; font:600 12px/1.2 inherit; }}
.tab-btn:hover {{ border-color:var(--accent); color:var(--accent); }}
.grid {{ display:grid; gap:12px; }}
.card {{ padding:14px 16px; border:1px solid var(--border); border-radius:10px; background:var(--panel); }}
.card-head {{ display:flex; justify-content:space-between; gap:12px; flex-wrap:wrap; align-items:baseline; }}
.card a {{ color:var(--accent); text-decoration:none; }}
.card a:hover {{ text-decoration:underline; }}
.pill {{ font:12px/1.2 ui-monospace,monospace; color:var(--muted); }}
.meta {{ margin-top:6px; font-size:12px; color:var(--muted); }}
audio, video {{ width:100%; margin-top:10px; border-radius:8px; }}
table {{ width:100%; border-collapse:collapse; font-size:12px; background:var(--panel); border:1px solid var(--border); }}
th, td {{ text-align:left; padding:8px 10px; border-bottom:1px solid var(--border); word-break:break-all; }}
code {{ font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <span class="badge">AIR-GAPPED COURTROOM BINDER · {html.escape(COURTROOM_BINDER_SCHEMA)}</span>
    <h1>{html.escape(matter_name)}</h1>
    <p class="sub">Matter: <code>{html.escape(matter_slug)}</code> · Exported: {html.escape(generated_at)} · {len(exhibits)} original exhibit(s) · {len(checksums)} hash-verified file(s)</p>
  </header>
  <section>
    <h2>Original Exhibits &amp; Media</h2>
    <input class="search" type="search" id="exhibit-filter" placeholder="Filter exhibits by filename or hash…" aria-label="Filter exhibits">
    <div class="grid" id="exhibit-list">
      {"".join(exhibit_rows) or '<p class="sub">No original exhibits were retained in this matter.</p>'}
    </div>
  </section>
  {dossier_section}
  <section style="margin-top:32px;">
    <h2>Work Product, Reports &amp; Transcripts</h2>
    <ul>{wp_rows or '<li class="sub">No work-product files included.</li>'}</ul>
  </section>
  <section style="margin-top:32px;">
    <h2>Cryptographic Integrity Manifest (SHA-256)</h2>
    <p class="sub">Verify any file offline against <code>{html.escape(MANIFEST_MEMBER)}</code> using <code>sha256sum</code>.</p>
    <table>
      <thead><tr><th>Archive Path</th><th>Bytes</th><th>SHA-256</th></tr></thead>
      <tbody>{hash_rows}</tbody>
    </table>
  </section>
</div>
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
      document.querySelectorAll("[data-dossier-cat]").forEach((card) => {{
        card.hidden = Boolean(tab !== "all" && card.getAttribute("data-dossier-cat") !== tab);
      }});
    }});
  }});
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
    max_bytes: int = MAX_COURTROOM_BINDER_BYTES,
    trial_prep_dossiers: list[dict[str, object]] | None = None,
) -> ExportArtifact:
    """Package a self-contained offline Courtroom Binder ZIP with SHA-256 manifest."""
    generated_at = datetime.now(timezone.utc).isoformat()
    buffer = io.BytesIO()
    total_bytes = 0
    checksums: list[dict[str, object]] = []
    work_product_members: list[str] = []
    exhibits: list[dict[str, object]] = []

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

    store_root = Path(source_store.root).resolve()

    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as out_zip:
        # 1. Include all members from the authoritative prepared work-product bundle.
        with zipfile.ZipFile(io.BytesIO(base_artifact.body), mode="r") as base_zip:
            for info in base_zip.infolist():
                if info.is_dir():
                    continue
                member = f"work-product/{info.filename.lstrip('/')}"
                _write_member(out_zip, member, base_zip.read(info.filename))
                work_product_members.append(member)

        # 2. Include retained original source files from the matter's own SourceStore.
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
            exhibits.append(
                {
                    **entry,
                    "document_id": document.document_id,
                    "display_name": document.display_name,
                    "media_type": getattr(document, "media_type", ""),
                }
            )

        # 3. Render self-contained offline index.html referencing all exhibits & work product.
        index_bytes = _render_offline_index(
            matter_name=matter.display_name,
            matter_slug=matter.slug,
            generated_at=generated_at,
            exhibits=exhibits,
            work_product_members=work_product_members,
            checksums=list(checksums),
            trial_prep_dossiers=trial_prep_dossiers,
        )
        _write_member(out_zip, INDEX_MEMBER, index_bytes)

        # 4. Write cryptographic manifest covering every file in the binder.
        manifest = {
            "schema": COURTROOM_BINDER_SCHEMA,
            "matter_slug": matter.slug,
            "matter_name": matter.display_name,
            "generated_at": generated_at,
            "original_source_files_included": True,
            "total_files": len(checksums),
            "total_bytes": total_bytes,
            "files": checksums,
        }
        out_zip.writestr(MANIFEST_MEMBER, (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))

    filename = f"{matter.slug}-courtroom-binder.zip"
    return ExportArtifact(
        filename=filename,
        media_type="application/zip",
        body=buffer.getvalue(),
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
        dossiers.append({
            "category": category,
            "title": title,
            "detail": body,
            "status": status or "confirmed",
        })
    return dossiers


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
    def download_courtroom_binder(request: Request, slug: str):
        context = auth_context(request)
        matter = response_lease_matter(request, slug)
        lifecycle = bench.workspace.matter_lifecycle(matter.matter_id)
        if getattr(lifecycle, "state", "") == "purge_failed":
            return PlainTextResponse(
                "Courtroom binder export is unavailable while matter deletion recovery is pending; "
                "quarantined source files cannot be reopened.",
                status_code=409,
            )
        try:
            base_artifact = prepare_matter_work_product(request, slug)
            source_store = bench.source_store(matter)
            documents = list(source_store.documents.values())
            dossiers = _collect_trial_prep_dossiers(bench, matter.matter_id, context.principal_id)
            binder_artifact = build_courtroom_binder_artifact(
                matter=matter,
                base_artifact=base_artifact,
                source_store=source_store,
                documents=documents,
                trial_prep_dossiers=dossiers,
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
            details={"kind": "matter", "format": "zip"},
        )
        return download_response(request, binder_artifact)
