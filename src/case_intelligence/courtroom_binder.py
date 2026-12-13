"""One case-note citation is one pin. Export only its revalidated source text."""
from dataclasses import asdict
from html import escape
import io
import json
from pathlib import Path
import zipfile

from . import binder_verifier
from .derived_text import presentation_text
from .report_materials import MAX_REFERENCES, resolve_saved_answer_units
from .store_records import WorkspaceProblem
from .work_product_exports import ExportArtifact, MAX_EXPORT_TEXT_CHARS, ZIP_MEDIA_TYPE


def _verify_original(bench, store, document):
    try:
        if document.origin == "registered":
            bench.source_registry.verify(document)
        else:
            store.source_path(document.document_id, verify_digest=True)
    except (ValueError, OSError, KeyError, RuntimeError) as exc:
        raise WorkspaceProblem("The original has changed or is unavailable. Check the source before pinning or exporting.") from exc


def _resolve(bench, matter, references, *, pinning=False):
    try:
        return resolve_saved_answer_units(bench, matter, references)
    except WorkspaceProblem as exc:
        if pinning:
            raise WorkspaceProblem("This passage could not be verified. Reopen the current source before pinning.") from exc
        raise WorkspaceProblem(
            "The binder could not verify every pin. In Case File, unpin changed or unavailable passages "
            "and pin the reviewed text again. For a large selection, try fewer passages.") from exc


def save_passage(bench, matter, actor, token, *, pin=False, digest="", document_id="", authorize=None):
    store = bench.source_store(matter)
    workspace = bench.workspace
    with store.mutation_guard():
        if pin:
            with workspace._lock:
                workspace.membership(matter.matter_id, actor)
                (verified,) = _resolve(bench, matter,
                    [{"support_token": token, "excerpt_digest": digest, "document_id": document_id}], pinning=True)
            reference, document, _, _ = verified
            _verify_original(bench, store, document)
        else:
            reference = bench.notebook_reference_from_support(matter, token, store=store)
        with workspace._lock:
            if authorize:
                authorize()
            item, created = workspace.create_notebook_item(
                matter.matter_id, actor, item_type="note", status="needs_review", pinned=pin,
                title=bench._notebook_title(f"{reference['source_name']} · {reference['location']}"),
                body=reference["excerpt"], origin="citation",
                dedupe_key=workspace._citation_key(matter.matter_id, token, reference["excerpt_digest"]),
                references=(reference,))
            if pin and not created:
                saved = workspace.notebook_references(matter.matter_id, actor, item.item_id)
                if item.status == "dismissed":
                    raise WorkspaceProblem("This passage was dismissed. Review the saved case note before pinning it.")
                expected = workspace._prepare_notebook_reference(reference)
                if (len(saved) != 1 or item.origin != "citation"
                        or not expected.items() <= asdict(saved[0]).items()):
                    raise WorkspaceProblem("The saved citation differs from this passage. Review it in Case File.")
                if not item.is_pinned:
                    item = workspace.update_notebook_item(
                        matter.matter_id, actor, item.item_id, expected_updated_at=item.updated_at,
                        item_type=item.item_type, status=item.status, title=item.title,
                        body=item.body, date_label=item.date_label, pinned=True)
            return item, created


def export_binder(bench, matter, actor, administrator_override):
    def selection():
        return bench.workspace.binder_references(matter.matter_id, actor,
            administrator_override=administrator_override, limit=MAX_REFERENCES)

    store = bench.source_store(matter)
    with store.mutation_guard():
        with bench.workspace._lock:
            pins = selection()
            if not pins:
                raise WorkspaceProblem("Pin a source passage to add it to the Courtroom Binder.")
            if any(not pin["excerpt_digest"] for pin in pins):
                raise WorkspaceProblem("A pinned passage has lost its support. Review pinned citations in Case File.")
            units = _resolve(bench, matter, pins)
        checked, passages = set(), []
        if sum(len(unit.text) for _, _, unit, _ in units) > MAX_EXPORT_TEXT_CHARS:
            raise WorkspaceProblem("The binder is too large. Select fewer passages and try again.")
        for pin, (ref, document, unit, _) in zip(pins, units, strict=True):
            if document.document_id not in checked:
                _verify_original(bench, store, document)
                checked.add(document.document_id)
            locator = unit.location_label or ref["location"]
            if ref["kind"] == "transcript":
                start = unit.start_ms if unit.start_ms is not None else unit.line_start
                end = unit.end_ms if unit.end_ms is not None else unit.line_end
                if start is None or end is None or not 0 <= start < end:
                    raise WorkspaceProblem("A pinned recording has no exact time range. Check its transcript.")
                locator = f"{start / 1000:.3f}–{end / 1000:.3f} s"
            else:
                start = end = None
            passages.append(dict(ref, excerpt=unit.text, source_sha256=document.digest, locator=locator,
                status=pin["status"], start_ms=start, end_ms=end, line_start=unit.line_start, line_end=unit.line_end))
        if selection() != pins:
            raise WorkspaceProblem("The selected passages changed. Review your pins and download again.")
    return _archive(matter.display_name, passages)


def _archive(name, passages):
    articles, contents = [], []
    for number, passage in enumerate(passages, 1):
        kind = "Transcript" if passage["kind"] == "transcript" else "Extracted text"
        label = f"{escape(passage['source_name'])} · {escape(passage['locator'])}"
        contents.append(f'<li><a href="#p{number}">{label}</a></li>')
        articles.append(f"""<article id="p{number}"><small>{number:02} · {kind} · {escape(passage['status'].replace('_', ' '))}</small>
<h2>{label}</h2>
<blockquote>{escape(presentation_text(passage['excerpt']))}</blockquote>
<details><summary>SHA-256 receipts</summary>Original <code>{escape(passage['source_sha256'])}</code>
Passage <code>{escape(passage['excerpt_digest'])}</code></details></article>""")
    page = f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Courtroom Binder</title>
<style>body{{max-width:48rem;margin:4vw auto;padding:0 1rem;font:16px/1.6 system-ui;color:#18272b;overflow-wrap:anywhere}}
h1,h2,blockquote{{font-family:Georgia,serif;font-weight:normal}}article{{border-top:1px solid #acc;padding:2rem 0}}
small,summary,a{{color:#35646b}}summary{{cursor:pointer}}code{{display:block;font-size:.9em}}
blockquote{{margin:1rem 0;font-size:1.15rem;white-space:pre-wrap}}@media print{{article{{break-before:page}}}}</style>
<small>Courtroom Binder · {len(passages)} pinned passage{'s' if len(passages) != 1 else ''}</small><h1>{escape(name)}</h1>
<p>Only selected passages are included. Check the original before relying on extracted text or transcripts.</p>
<details><summary>Contents</summary><ol>{''.join(contents)}</ol></details>
<details><summary>Verify this copy offline</summary><p>From a trusted copy of the verifier, run
<code>python3 -I verify.py courtroom-binder.zip</code> To check against a separately recorded ZIP digest,
append <code>--sha256 DIGEST</code> Internal checks alone cannot establish authorship.
The complete extracted text is in proof.json. Display replaces unsupported controls with spaces.</p></details>
{''.join(articles)}</html>"""
    index, proof, verifier = binder_verifier.FILES
    files = {
        index: page.encode(),
        proof: json.dumps({"matter": name, "passages": passages}, ensure_ascii=False).encode(),
        verifier: Path(binder_verifier.__file__).read_bytes(),
    }
    files["SHA256SUMS"] = binder_verifier.checksums(files.__getitem__)
    if sum(map(len, files.values())) + 4096 > binder_verifier.LIMIT:
        raise WorkspaceProblem("The binder is too large. Select fewer passages and try again.")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for filename, content in files.items():
            archive.writestr(zipfile.ZipInfo(filename), content)
    return ExportArtifact(output.getvalue(), ZIP_MEDIA_TYPE, "courtroom-binder.zip")
