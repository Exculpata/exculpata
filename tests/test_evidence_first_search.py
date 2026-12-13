"""Synthetic regressions for the evidence-first discovery search slice."""
from __future__ import annotations

from email.message import EmailMessage
import html
import io
from pathlib import Path
import re
import time
import zipfile

from fastapi.testclient import TestClient

from case_intelligence.case_assistant import AssistantTurn
from case_intelligence.extended_extract import extract_email, extract_email_attachments
from case_intelligence.generation_errors import GenerationUnavailable
from case_intelligence.managed_storage import StoragePolicy
from case_intelligence.matter_search import NO_HITS_NOTICE
from case_intelligence.workbench import create_workbench_app
from tests.test_review_tools import ACTOR, CleanScanner, _matter


def _make_eml_with_attachment(
    *,
    subject: str,
    body: str,
    attachment_name: str,
    attachment_bytes: bytes,
    attachment_maintype: str = "text",
    attachment_subtype: str = "plain",
    message_id: str = "<msg-001@example.test>",
    in_reply_to: str = "<msg-000@example.test>",
) -> bytes:
    msg = EmailMessage()
    msg["From"] = "sender@example.test"
    msg["To"] = "reviewer@example.test"
    msg["Date"] = "Wed, 14 Mar 2035 16:48:00 +0000"
    msg["Message-ID"] = message_id
    msg["In-Reply-To"] = in_reply_to
    msg["References"] = in_reply_to
    msg["Subject"] = subject
    msg.set_content(body)
    msg.add_attachment(
        attachment_bytes,
        maintype=attachment_maintype,
        subtype=attachment_subtype,
        filename=attachment_name,
    )
    return msg.as_bytes()


def _make_large_csv(target_row: int = 165) -> bytes:
    lines = ["tx_date,vendor,account_code,amount_usd,status"]
    for idx in range(1, 210):
        if idx == target_row:
            lines.append("2035-03-14,Harborline Advisory LLC,ACCT-9042,185000.00,single_terminal_override")
        elif idx == 42:
            lines.append("2035-03-14,Harborline Advisory LLC,ACCT-9043,185050.00,cancelled_draft")
        elif idx == 88:
            lines.append("2035-03-13,Harborline Advisory LLC,ACCT-9041,184950.00,routine_retainer")
        else:
            lines.append(f"2035-02-{(idx % 28) + 1:02d},Northwind Logistics LLC,ACCT-{1000 + idx},{12000 + idx * 10}.00,approved")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _make_xlsx(rows: list[tuple[str, str, str]]) -> bytes:
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg_rel = "http://schemas.openxmlformats.org/package/2006/relationships"
    row_xml = []
    for r_idx, vals in enumerate(rows, 1):
        cells = "".join(
            f'<c r="{chr(65 + c_idx)}{r_idx}" t="inlineStr"><is><t>{html.escape(val)}</t></is></c>'
            for c_idx, val in enumerate(vals)
        )
        row_xml.append(f'<row r="{r_idx}">{cells}</row>')
    sheet_xml = f'<worksheet xmlns="{ns}"><sheetData>{"".join(row_xml)}</sheetData></worksheet>'
    wb_xml = f'<workbook xmlns="{ns}" xmlns:r="{rel_ns}"><sheets><sheet name="WireLedger" sheetId="1" r:id="rId1"/></sheets></workbook>'
    rels_xml = f'<Relationships xmlns="{pkg_rel}"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


def test_email_thread_headers_and_buried_attachment_searchable_and_openable(tmp_path):
    """Buried named MIME attachment is indexed separately without leaking into parent email body."""
    eml_bytes = _make_eml_with_attachment(
        subject="Weekly dispatch note",
        body="Routine schedule update with no mention of the vault key.",
        attachment_name="gate_audit_addendum.txt",
        attachment_bytes=b"Gate audit addendum: badge B-7741 opened Vault 4 at 03:12 UTC, contradicting the witness statement.\n",
    )
    eml_path = tmp_path / "thread_reply.eml"
    eml_path.write_bytes(eml_bytes)

    # Parent email extraction preserves thread headers and keeps attachment text out of parent body.
    parent_sections = extract_email(eml_path)
    parent_text = "\n".join(sec.text for sec in parent_sections)
    assert "In-Reply-To: <msg-000@example.test>" in parent_text
    assert "References: <msg-000@example.test>" in parent_text
    assert "B-7741" not in parent_text

    # Dedicated attachment extractor retrieves the buried named document attachment cleanly.
    att_result = extract_email_attachments(eml_path)
    assert len(att_result.attachments) == 1
    assert att_result.attachments[0].filename == "gate_audit_addendum.txt"
    assert "B-7741" in att_result.attachments[0].sections[0].text

    app = create_workbench_app(
        tmp_path / "runtime",
        auth_mode="test",
        storage_policy=StoragePolicy(reserve_bytes=0),
        malware_scanner=CleanScanner(),
        malware_scan_mode="extended",
    )
    with TestClient(app) as client:
        slug = _matter(client, "Synthetic Buried Attachment Review")
        resp = client.post(
            f"/matters/{slug}/uploads",
            files=[
                ("files", ("thread_reply.eml", eml_bytes, "message/rfc822")),
                ("files", ("witness_interview.txt", b"Witness claimed Vault 4 remained sealed all night.\n", "text/plain")),
            ],
        )
        assert resp.status_code == 200
        res = client.get(
            f"/matters/{slug}/search",
            params={"q": "B-7741 Vault 4"},
            headers={"Accept": "application/json"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["outcome"] == "leads_found"
        assert body["coverage"]["extracted_attachment_count"] == 1
        top = body["leads"][0]
        assert top["source_name"] == "thread_reply.eml"
        assert top["attachment_name"] == "gate_audit_addendum.txt"
        assert "Attachment: gate_audit_addendum.txt" in top["location"]
        assert "B-7741" in top["excerpt"]

        # One-click link opens the extracted attachment in the source viewer.
        opened = client.get(top["open_href"])
        assert opened.status_code == 200
        assert "data-email-attachment-viewer" in opened.text
        assert "gate_audit_addendum.txt" in opened.text
        assert "B-7741" in opened.text


def test_exact_wire_amount_buried_table_row_unreadable_and_honest_no_hit(tmp_path):
    """Exact dollar amount beats near matches, buried row >100 keeps exact row location, unreadable is disclosed, and no-hit returns 0."""
    csv_bytes = _make_large_csv(target_row=165)
    xlsx_rows = [("Date", "Payee", "Notes")] + [(f"2035-01-{(i % 28) + 1:02d}", f"Vendor {i}", "Standard") for i in range(1, 130)]
    xlsx_rows[119] = ("2035-03-14", "Harborline Advisory LLC", "Supplemental reversal code REV-8821")
    xlsx_bytes = _make_xlsx(xlsx_rows)

    app = create_workbench_app(
        tmp_path / "runtime",
        auth_mode="test",
        storage_policy=StoragePolicy(reserve_bytes=0),
        malware_scanner=CleanScanner(),
        malware_scan_mode="extended",
    )
    with TestClient(app) as client:
        slug = _matter(client, "Synthetic Ledger and Coverage")
        bench = app.state.workbench
        matter = bench.matter(slug, ACTOR)
        store = bench.source_store(matter)
        store.store_stream("wire_ledger.csv", "text/csv", io.BytesIO(csv_bytes))
        store.store_stream(
            "supplemental.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            io.BytesIO(xlsx_bytes),
        )
        store.store_stream(
            "damaged_scan.pdf",
            "application/pdf",
            io.BytesIO(b"%PDF-1.4\ncorrupt body\n%%EOF\n"),
            retain_extraction_failure=True,
        )
        bench._sync_source_catalog(matter, list(store.documents.values()))

        # 1. Exact wire amount ($185,000.00 formatted with $ and commas matches 185000.00 at Row 166, beating near matches 185050/184950)
        wire = client.get(
            f"/matters/{slug}/search",
            params={"q": "March 14, 2035 $185,000.00 wire to Harborline Advisory"},
            headers={"Accept": "application/json"},
        )
        assert wire.status_code == 200
        wire_data = wire.json()
        assert wire_data["outcome"] == "leads_found"
        assert wire_data["leads"][0]["source_name"] == "wire_ledger.csv"
        assert wire_data["leads"][0]["location"] == "Delimited table, Row 166"
        assert "exact_amount" in wire_data["leads"][0]["matched_signals"]
        assert any("damaged_scan.pdf" in item["source_name"] for item in wire_data["coverage"]["unsearched_items"])

        # One-click open of exact row works
        row_page = client.get(wire_data["leads"][0]["open_href"])
        assert row_page.status_code == 200
        assert "185000.00" in row_page.text

        # 2. Buried XLSX row past row 100 reports exact sheet & row location
        xlsx_hit = client.get(
            f"/matters/{slug}/search",
            params={"q": "REV-8821 reversal"},
            headers={"Accept": "application/json"},
        )
        assert xlsx_hit.status_code == 200
        xlsx_data = xlsx_hit.json()
        assert xlsx_data["leads"][0]["location"] == "WireLedger, Row 120"

        # 3. Genuine no-hit query returns 0 hits with honest wording & unreadable disclosure
        no_hit = client.get(
            f"/matters/{slug}/search",
            params={"q": "Kowalski Helicopter Charter invoice $913,440.00"},
            headers={"Accept": "application/json"},
        )
        assert no_hit.status_code == 200
        nh_data = no_hit.json()
        assert nh_data["outcome"] == "no_hits_in_searched_material"
        assert nh_data["leads"] == []
        assert NO_HITS_NOTICE in nh_data["notice"]
        assert any("damaged_scan.pdf" in item["source_name"] for item in nh_data["coverage"]["unsearched_items"])

        # HTML search page renders Leads badge, coverage, unreadable file, and honest no-hit wording
        html_page = client.get(f"/matters/{slug}", params={"mode": "search", "q": "$185,000.00 Harborline"})
        assert html_page.status_code == 200
        assert "Lead #1" in html_page.text
        assert "Delimited table, Row 166" in html_page.text
        assert "damaged_scan.pdf" in html_page.text

        # 4. Per-matter isolation: a second matter cannot see the first matter's search leads
        other_slug = _matter(client, "Isolated Second Matter")
        client.post(f"/matters/{other_slug}/uploads", files=[("files", ("other.txt", b"Unrelated parking ticket.\n", "text/plain"))])
        isolated = client.get(
            f"/matters/{other_slug}/search",
            params={"q": "$185,000.00 Harborline REV-8821"},
            headers={"Accept": "application/json"},
        )
        assert isolated.status_code == 200
        assert isolated.json()["leads"] == []


class _AbstainingAssistantModel:
    available = True
    schema_server = "openai"

    def complete_turn(self, messages, *, tools):
        return AssistantTurn(
            content='{"answerable": false, "summary": "Insufficient verified basis.", "findings": [], "gaps": ["Missing signed form."], "competing_accounts": [], "proposals": []}'
        )


class _TimingOutAssistantModel:
    available = True
    schema_server = "openai"

    def complete_turn(self, messages, *, tools):
        raise GenerationUnavailable("Model request timed out after 30s.")


def test_retrieved_leads_remain_visible_on_abstention_and_timeout_after_reload(tmp_path, monkeypatch):
    """When the model abstains or times out, ranked search leads & source links persist across page reload."""
    monkeypatch.setenv("CASE_INTELLIGENCE_CASE_ASSISTANT", "1")
    for label, model in (("abstention", _AbstainingAssistantModel()), ("timeout", _TimingOutAssistantModel())):
        app = create_workbench_app(
            tmp_path / f"runtime-{label}",
            generator=model,
            auth_mode="test",
            storage_policy=StoragePolicy(reserve_bytes=0),
        )
        with TestClient(app) as client:
            slug = _matter(client, f"Synthetic Lead Survival {label}")
            client.post(
                f"/matters/{slug}/uploads",
                files=[
                    ("files", ("wire_notice.txt", b"Terminal T-09 wired $185,000.00 to Harborline Advisory LLC on 2035-03-14.\n", "text/plain")),
                ],
            )
            page = client.get(f"/matters/{slug}")
            conv_id = re.search(r'name="conversation" value="([^"]+)"', page.text).group(1)
            ask = client.post(
                f"/matters/{slug}/ask",
                data={
                    "conversation": conv_id,
                    "question": "What does the record show about the $185,000.00 Harborline wire?",
                    "request_key": "answer-request-" + ("a" if label == "abstention" else "b") * 32,
                },
                headers={"Accept": "application/json"},
            )
            assert ask.status_code == 202
            status_url = ask.json()["status_url"]
            deadline = time.monotonic() + 10
            while True:
                st = client.get(status_url).json()
                if st["state"] in {"succeeded", "failed", "cancelled"}:
                    break
                assert time.monotonic() < deadline
                time.sleep(0.02)
            assert st["state"] == "succeeded", st

            # Reload conversation page and verify retrieved leads + clickable links survived!
            reloaded = client.get(f"/matters/{slug}", params={"conversation": conv_id})
            assert reloaded.status_code == 200
            assert "data-saved-search-leads" in reloaded.text
            assert "not verified findings" in reloaded.text
            assert "wire_notice.txt" in reloaded.text
            assert "$185,000.00" in reloaded.text
            assert 'data-answer-mode="generated"' not in reloaded.text


def test_evidence_search_and_attachment_viewer_enforce_matter_access_and_safe_names(tmp_path):
    """Non-members cannot search or open email attachments; traversal names fail closed."""
    eml_bytes = _make_eml_with_attachment(
        subject="Dispatch update",
        body="See attached ledger note.",
        attachment_name="ledger_note.txt",
        attachment_bytes=b"Attachment ledger note referencing badge B-9912.\n",
    )
    app = create_workbench_app(
        tmp_path / "runtime",
        auth_mode="test",
        storage_policy=StoragePolicy(reserve_bytes=0),
        malware_scanner=CleanScanner(),
        malware_scan_mode="extended",
    )
    with TestClient(app) as client:
        bench = app.state.workbench
        # Create a matter owned solely by another principal (current test actor is not a member).
        other_principal = bench.workspace.upsert_principal(
            "local", "synthetic-other-counsel", "Other Counsel", "other-counsel@example.test",
        )
        private_matter = bench.create_matter("Private Counsel Matter", "", other_principal.principal_id)
        private_store = bench.source_store(private_matter)
        private_doc, _ = private_store.store_stream("private_thread.eml", "message/rfc822", io.BytesIO(eml_bytes))
        bench._sync_source_catalog(private_matter, [private_doc])
        private_token = private_store.action_token(private_doc)

        denied_search = client.get(
            f"/matters/{private_matter.slug}/search",
            params={"q": "B-9912"},
            headers={"Accept": "application/json"},
        )
        assert denied_search.status_code == 404

        denied_att = client.get(
            f"/matters/{private_matter.slug}/sources/{private_token}",
            params={"attachment": "ledger_note.txt"},
        )
        assert denied_att.status_code == 404

        # On an authorized matter, path-traversal attachment values fail closed without rendering an attachment viewer.
        own_slug = _matter(client, "Authorized Attachment Traversal Check")
        upload = client.post(
            f"/matters/{own_slug}/uploads",
            files=[("files", ("own_thread.eml", eml_bytes, "message/rfc822"))],
        )
        assert upload.status_code == 200
        res = client.get(
            f"/matters/{own_slug}/search",
            params={"q": "B-9912"},
            headers={"Accept": "application/json"},
        )
        assert res.status_code == 200
        lead = res.json()["leads"][0]
        base_source_url = lead["open_href"].split("?", 1)[0]
        traversal = client.get(base_source_url, params={"attachment": "../../etc/passwd"})
        assert traversal.status_code == 200
        assert "data-email-attachment-viewer" not in traversal.text
        assert "root:" not in traversal.text


def _make_two_sheet_xlsx() -> bytes:
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg_rel = "http://schemas.openxmlformats.org/package/2006/relationships"
    s1 = (
        f'<worksheet xmlns="{ns}"><sheetData>'
        '<row r="1"><c r="A1" t="inlineStr"><is><t>Code</t></is></c><c r="B1" t="inlineStr"><is><t>Note</t></is></c></row>'
        '<row r="2"><c r="A2" t="inlineStr"><is><t>TX-7788</t></is></c><c r="B2" t="inlineStr"><is><t>Alpha wire release</t></is></c></row>'
        "</sheetData></worksheet>"
    )
    s2 = (
        f'<worksheet xmlns="{ns}"><sheetData>'
        '<row r="1"><c r="A1" t="inlineStr"><is><t>Code</t></is></c><c r="B1" t="inlineStr"><is><t>Note</t></is></c></row>'
        '<row r="2"><c r="A2" t="inlineStr"><is><t>TX-7788</t></is></c><c r="B2" t="inlineStr"><is><t>Beta reversal entry</t></is></c></row>'
        "</sheetData></worksheet>"
    )
    wb = (
        f'<workbook xmlns="{ns}" xmlns:r="{rel_ns}"><sheets>'
        '<sheet name="WireSheet" sheetId="1" r:id="rId1"/>'
        '<sheet name="ReversalSheet" sheetId="2" r:id="rId2"/>'
        "</sheets></workbook>"
    )
    rels = (
        f'<Relationships xmlns="{pkg_rel}">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
        "</Relationships>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/workbook.xml", wb)
        zf.writestr("xl/_rels/workbook.xml.rels", rels)
        zf.writestr("xl/worksheets/sheet1.xml", s1)
        zf.writestr("xl/worksheets/sheet2.xml", s2)
    return buf.getvalue()


def test_codex_round1_regressions_attachment_support_multisheet_small_semantic_eviction_timeout_and_archive(tmp_path, monkeypatch):
    """Regressions for 1c059aa findings: attachment support identity, 2-sheet XLSX attachment dedupe, small-pop semantic, concurrent eviction, PDF attachment timeout isolation, and preservation archive projection."""
    import subprocess
    from case_intelligence import extended_extract
    from case_intelligence.matter_archive import build_matter_archive
    from case_intelligence.matter_search import MatterSearchService, SearchBudget

    xlsx_att_eml = _make_eml_with_attachment(
        subject="Attached dual-sheet workbook",
        body="See attached multi-sheet workbook.",
        attachment_name="dual_ledger.xlsx",
        attachment_bytes=_make_two_sheet_xlsx(),
        attachment_maintype="application",
        attachment_subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    pdf_att_eml = _make_eml_with_attachment(
        subject="Slow PDF attachment",
        body="Routine parent email note.",
        attachment_name="slow_scan.pdf",
        attachment_bytes=b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n",
        attachment_maintype="application",
        attachment_subtype="pdf",
    )

    app = create_workbench_app(
        tmp_path / "runtime",
        auth_mode="test",
        storage_policy=StoragePolicy(reserve_bytes=0),
        malware_scanner=CleanScanner(),
        malware_scan_mode="extended",
    )
    with TestClient(app) as client:
        slug = _matter(client, "Codex Round 1 Regressions")
        bench = app.state.workbench
        matter = bench.matter(slug, ACTOR)
        upload = client.post(
            f"/matters/{slug}/uploads",
            files=[
                ("files", ("dual_workbook.eml", xlsx_att_eml, "message/rfc822")),
                ("files", ("readable_memo.txt", b"Standalone readable memo confirming TX-7788 transfer.\n", "text/plain")),
            ],
        )
        assert upload.status_code == 200

        # 1 & 2: Two-sheet XLSX attachment retains BOTH Row 2 matches (no dedupe collision)
        #        AND attachment leads omit misleading parent Email headers support_token/support_href.
        res = client.get(
            f"/matters/{slug}/search",
            params={"q": "TX-7788"},
            headers={"Accept": "application/json"},
        )
        assert res.status_code == 200
        leads = res.json()["leads"]
        att_leads = [ld for ld in leads if ld["attachment_name"] == "dual_ledger.xlsx"]
        assert len(att_leads) == 2
        att_locs = {ld["location"] for ld in att_leads}
        assert any("WireSheet, Row 2" in loc for loc in att_locs)
        assert any("ReversalSheet, Row 2" in loc for loc in att_locs)
        for ld in att_leads:
            assert ld["support_token"] == ""
            assert ld["support_href"] == ""
            assert "attachment=dual_ledger.xlsx" in ld["open_href"]

        # 3: Concurrent index eviction keeps an active reader's SQLite index alive until released.
        store = bench.source_store(matter)
        svc = MatterSearchService(max_cached_matters=2)
        all_docs = list(store.documents.values())
        idx_all = svc._get_index(matter.matter_id, store)
        try:
            # Building a scoped index for the same matter retires idx_all from cache while idx_all is held.
            scoped = svc.search(
                matter.matter_id,
                store,
                "TX-7788",
                document_ids=frozenset({all_docs[0].document_id}),
            )
            assert scoped.leads
            # idx_all must still serve FTS queries without ProgrammingError: Cannot operate on a closed database!
            fts_rows, _ = idx_all.fts_match('"TX"', limit=5)
            assert fts_rows
        finally:
            idx_all.release()

        # 4: Small-population (<7 passages) semantic search admits a cosine=1.0 match cleanly.
        class _UnitEmbedder:
            def embed(self, texts):
                return tuple((1.0, 0.0, 0.0) for _ in texts)

        single_doc_id = next(d.document_id for d in all_docs if d.display_name == "readable_memo.txt")
        sem_res = svc.search(
            matter.matter_id,
            store,
            "standalone transfer",
            document_ids=frozenset({single_doc_id}),
            retrieval_mode="semantic",
            embedder=_UnitEmbedder(),
            embedder_key="unit-test-embedder",
            budget=SearchBudget(max_subqueries=1, max_results=5),
        )
        assert sem_res.coverage.semantic_active is True
        assert sem_res.leads and sem_res.leads[0].source_name == "readable_memo.txt"

        # 5: PDF attachment subprocess timeout is isolated to unsearched_items without breaking search of readable files.
        store.store_stream("slow_pdf.eml", "message/rfc822", io.BytesIO(pdf_att_eml))
        bench._sync_source_catalog(matter, list(store.documents.values()))
        orig_run = extended_extract.subprocess.run

        def _timeout_pdf_run(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd=args[0], timeout=15)

        monkeypatch.setattr(extended_extract.subprocess, "run", _timeout_pdf_run)
        try:
            isolated_res = client.get(
                f"/matters/{slug}/search",
                params={"q": "TX-7788"},
                headers={"Accept": "application/json"},
            )
            assert isolated_res.status_code == 200
            body = isolated_res.json()
            assert body["leads"]
            unsearched_names = [u["source_name"] for u in body["coverage"]["unsearched_items"]]
            assert any("slow_scan.pdf" in name for name in unsearched_names)
        finally:
            monkeypatch.setattr(extended_extract.subprocess, "run", orig_run)

        # 6: Preservation archive projection accepts saved answers carrying search_leads/search_coverage/search_subqueries
        #    while scrubbing open_href/support_href and pseudonymizing unit_support_token.
        bench.answers.close()
        conv = bench.workspace.get_conversation(matter.matter_id)
        lead_rows, cov_dict, subqs, _ = bench.evidence_search_payload(matter, "TX-7788")
        job, _ = bench.workspace.queue_answer_job(
            matter.matter_id, conv.conversation_id, ACTOR, "What does TX-7788 show?", "answer-request-" + "c" * 32
        )
        claimed = bench.workspace.claim_answer_job("synthetic-worker")
        assert claimed is not None and claimed.job_id == job.job_id
        bench.workspace.finish_answer_job(
            job.job_id,
            content="No verified summary.",
            payload={
                "kind": "not-supported",
                "answerable": False,
                "model_called": False,
                "introduction": "Direct leads.",
                "claims": [],
                "limitation": None,
                "missing_information": "Direct leads.",
                "search_leads": lead_rows,
                "search_coverage": cov_dict,
                "search_subqueries": subqs,
            },
        )
        from datetime import timedelta
        import hashlib as _hashlib
        import uuid as _uuid
        from case_intelligence.matter_archive import cleanup_archive

        expires = bench.workspace._timestamp(bench.workspace.current_time() + timedelta(hours=1))
        sess = bench.workspace.create_session(ACTOR, _hashlib.sha256(_uuid.uuid4().bytes).hexdigest(), "test", expires, expires)
        bench.workspace.case_lifecycle.begin_exit(matter.slug, ACTOR, session_id=sess.session_id)
        artifact = build_matter_archive(bench, matter, ACTOR, source_store=store)
        try:
            assert artifact.path.is_file()
            with zipfile.ZipFile(artifact.path) as zf:
                msg_member = next(name for name in zf.namelist() if name.endswith("workbench_message.jsonl"))
                messages_blob = zf.read(msg_member).decode("utf-8")
                assert "search_leads" in messages_blob
                assert "open_href" not in messages_blob
                assert "support_href" not in messages_blob
        finally:
            cleanup_archive(artifact)


def test_codex_round2_regressions_attachments_pdf_images_embedder_and_fts_cap(tmp_path: Path, monkeypatch) -> None:
    """Synthetic regressions for Codex Round 2 findings on commit 7e61fc2."""
    import json as _json
    import subprocess
    from case_intelligence import extended_extract

    # Multi-attachment EML with duplicate filenames and case-differing filenames
    dup_msg = EmailMessage()
    dup_msg["From"] = "clerk@example.test"
    dup_msg["To"] = "counsel@example.test"
    dup_msg["Date"] = "Fri, 16 Mar 2035 11:00:00 -0500"
    dup_msg["Subject"] = "Attached ledger revisions"
    dup_msg.set_content("Parent email covering three ledger text attachments.\n")
    dup_msg.add_attachment(
        b"Part one record: ALPHA-1111 shared_ledger_token initial entry.\n",
        maintype="text", subtype="plain", filename="ledger.txt",
    )
    dup_msg.add_attachment(
        b"Part two record: BETA-2222 shared_ledger_token revised entry.\n",
        maintype="text", subtype="plain", filename="ledger.txt",
    )
    dup_msg.add_attachment(
        b"Part three record: GAMMA-3333 shared_ledger_token capitalized file.\n",
        maintype="text", subtype="plain", filename="Ledger.txt",
    )

    mixed_pdf_eml = _make_eml_with_attachment(
        subject="Scanned appendix packet",
        body="See attached mixed PDF packet.",
        attachment_name="mixed_scan.pdf",
        attachment_bytes=b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n",
        attachment_maintype="application",
        attachment_subtype="pdf",
    )

    # Oversized single-unit text file (>130 windows) + separate concise file for FTS dedupe-before-limit check
    huge_windows = "\n\n".join(
        f"Window {i:03d}: harborline_signal routine boilerplate paragraph " + ("padding " * 80)
        for i in range(140)
    )
    # 140 distinct CSV rows to exercise the 120-distinct-unit FTS lane cap disclosure
    cap_csv_rows = ["row_id,tag,note"] + [
        f"ROW-{i:03d},cap_marker_99,Entry number {i}" for i in range(1, 145)
    ]

    app = create_workbench_app(
        tmp_path / "runtime",
        auth_mode="test",
        storage_policy=StoragePolicy(reserve_bytes=0),
        malware_scanner=CleanScanner(),
        malware_scan_mode="extended",
    )
    with TestClient(app) as client:
        slug = _matter(client, "Codex Round 2 Regressions")
        bench = app.state.workbench
        matter = bench.matter(slug, ACTOR)
        upload = client.post(
            f"/matters/{slug}/uploads",
            files=[
                ("files", ("duplicate_attachments.eml", dup_msg.as_bytes(), "message/rfc822")),
                ("files", ("huge_transcript.txt", huge_windows.encode("utf-8"), "text/plain")),
                ("files", ("second_source.txt", b"Concise note mentioning harborline_signal once.\n", "text/plain")),
                ("files", ("cap_rows.csv", ("\n".join(cap_csv_rows) + "\n").encode("utf-8"), "text/csv")),
            ],
        )
        assert upload.status_code == 200

        # 1: Duplicate/case-differing attachment filenames stay distinct and open their exact MIME part.
        res_shared = client.get(
            f"/matters/{slug}/search",
            params={"q": "shared_ledger_token"},
            headers={"Accept": "application/json"},
        )
        assert res_shared.status_code == 200
        shared_leads = [
            ld
            for ld in res_shared.json()["leads"]
            if ld["source_name"] == "duplicate_attachments.eml" and ld["attachment_name"]
        ]
        assert len(shared_leads) == 3
        parts_seen = {(ld["attachment_name"], ld["attachment_part_index"]) for ld in shared_leads}
        assert parts_seen == {("ledger.txt", 1), ("ledger.txt", 2), ("Ledger.txt", 3)}

        by_part = {ld["attachment_part_index"]: ld for ld in shared_leads}
        assert "attachment_part=1" in by_part[1]["open_href"]
        assert "attachment_part=2" in by_part[2]["open_href"]
        assert "attachment_part=3" in by_part[3]["open_href"]

        open_p1 = client.get(by_part[1]["open_href"])
        open_p2 = client.get(by_part[2]["open_href"])
        open_p3 = client.get(by_part[3]["open_href"])
        assert open_p1.status_code == 200 and "ALPHA-1111" in open_p1.text and "BETA-2222" not in open_p1.text
        assert open_p2.status_code == 200 and "BETA-2222" in open_p2.text and "ALPHA-1111" not in open_p2.text
        assert open_p3.status_code == 200 and "GAMMA-3333" in open_p3.text and "ALPHA-1111" not in open_p3.text

        # 2: DeterministicEmbeddingAdapter is excluded from local_semantic_embedder(), falling back cleanly to exact_fts.
        for requested_mode in ("semantic", "hybrid"):
            sem_fallback = client.get(
                f"/matters/{slug}/search",
                params={"q": "BETA-2222", "retrieval_mode": requested_mode},
                headers={"Accept": "application/json"},
            )
            assert sem_fallback.status_code == 200
            fb_body = sem_fallback.json()
            assert fb_body["coverage"]["retrieval_mode"] == "exact_fts"
            assert fb_body["coverage"]["semantic_active"] is False
            assert fb_body["leads"] and fb_body["leads"][0]["attachment_part_index"] == 2

        # 3: Multi-window huge unit does NOT crowd out second_source.txt from FTS5 candidates.
        res_crowd = client.get(
            f"/matters/{slug}/search",
            params={"q": "harborline_signal"},
            headers={"Accept": "application/json"},
        )
        assert res_crowd.status_code == 200
        crowd_sources = {ld["source_name"] for ld in res_crowd.json()["leads"]}
        assert "huge_transcript.txt" in crowd_sources
        assert "second_source.txt" in crowd_sources

        # 4: Exceeding 120 distinct FTS5 dedupe units sets results_capped=True and discloses truncation.
        res_cap = client.get(
            f"/matters/{slug}/search",
            params={"q": "cap_marker_99", "limit": 25},
            headers={"Accept": "application/json"},
        )
        assert res_cap.status_code == 200
        cap_cov = res_cap.json()["coverage"]
        assert cap_cov["results_capped"] is True
        assert any("120-unit" in item for item in cap_cov["truncated_items"])

        # 5: Mixed PDF attachment with native text + high image_coverage searches native text AND discloses unsearched images.
        store = bench.source_store(matter)
        store.store_stream("mixed_pdf.eml", "message/rfc822", io.BytesIO(mixed_pdf_eml))
        bench._sync_source_catalog(matter, list(store.documents.values()))
        orig_run = extended_extract.subprocess.run

        def _fake_mixed_pdf_run(cmd, *args, **kwargs):
            if any("pdf_extract_helper.py" in str(arg) for arg in cmd):
                payload = {
                    "pages": [
                        {
                            "page_number": 1,
                            "text": "Cover memo reference PDF-9041 native text.",
                            "image_coverage": 0.64,
                            "image_evidence_known": True,
                        },
                        {
                            "page_number": 2,
                            "text": "",
                            "image_coverage": 0.92,
                            "image_evidence_known": True,
                        },
                    ]
                }
                return subprocess.CompletedProcess(
                    args=cmd,
                    returncode=0,
                    stdout=_json.dumps(payload).encode("utf-8"),
                    stderr=b"",
                )
            return orig_run(cmd, *args, **kwargs)

        monkeypatch.setattr(extended_extract.subprocess, "run", _fake_mixed_pdf_run)
        try:
            res_pdf = client.get(
                f"/matters/{slug}/search",
                params={"q": "PDF-9041"},
                headers={"Accept": "application/json"},
            )
            assert res_pdf.status_code == 200
            pdf_body = res_pdf.json()
            assert any(ld["attachment_name"] == "mixed_scan.pdf" for ld in pdf_body["leads"])
            unsearched = pdf_body["coverage"]["unsearched_items"]
            assert any(
                "mixed_scan.pdf" in u["source_name"] and "pages: 1, 2" in u["reason"]
                for u in unsearched
            )
        finally:
            monkeypatch.setattr(extended_extract.subprocess, "run", orig_run)


def test_codex_round3_regressions_stale_passage_exports_and_vector_norm(tmp_path: Path, monkeypatch) -> None:
    """Synthetic regressions for Codex Round 3 findings on commit 4226464."""
    from dataclasses import replace as _replace
    from case_intelligence.matter_search import MatterSearchService, SearchBudget
    from case_intelligence.work_product_exports import _answer_blocks, _portable_message
    from case_intelligence.workspace_store import MessageRecord

    app = create_workbench_app(
        tmp_path / "runtime",
        auth_mode="test",
        storage_policy=StoragePolicy(reserve_bytes=0),
        malware_scanner=CleanScanner(),
        malware_scan_mode="extended",
    )
    with TestClient(app) as client:
        slug = _matter(client, "Codex Round 3 Regressions")
        bench = app.state.workbench
        matter = bench.matter(slug, ACTOR)
        upload = client.post(
            f"/matters/{slug}/uploads",
            files=[
                ("files", ("transcript_note.txt", b"Original line reporting EVT-4821 at dock four.\n", "text/plain")),
            ],
        )
        assert upload.status_code == 200
        store = bench.source_store(matter)
        doc = next(iter(store.documents.values()))

        # 1: Non-unit embedding vectors (0.1 scale) match via cosine similarity; zero query vector fails closed cleanly.
        svc = MatterSearchService(max_cached_matters=2)

        class _ScaledEmbedder:
            def embed(self, texts):
                return tuple((0.1, 0.0, 0.0) for _ in texts)

        scaled_res = svc.search(
            matter.matter_id,
            store,
            "dock four event",
            retrieval_mode="semantic",
            embedder=_ScaledEmbedder(),
            embedder_key="scaled-0.1",
            budget=SearchBudget(max_subqueries=1, max_results=5),
        )
        assert scaled_res.coverage.semantic_active is True
        assert scaled_res.leads and scaled_res.leads[0].source_name == "transcript_note.txt"

        class _ZeroQueryEmbedder:
            def __init__(self):
                self.calls = 0

            def embed(self, texts):
                self.calls += 1
                if self.calls == 1:
                    return tuple((0.2, 0.0, 0.0) for _ in texts)
                return tuple((0.0, 0.0, 0.0) for _ in texts)

        zero_res = svc.search(
            matter.matter_id,
            store,
            "dock four event",
            retrieval_mode="semantic",
            embedder=_ZeroQueryEmbedder(),
            embedder_key="zero-query",
            budget=SearchBudget(max_subqueries=1, max_results=5),
        )
        assert zero_res.outcome == "no_hits_in_searched_material"
        assert zero_res.leads == ()

        # 2: Concurrent in-place unit correction between index build and lead enrichment discards stale lead
        #    instead of pairing old EVT-4821 excerpt with a mutated EVT-9999 support citation.
        orig_search_with_index = bench.matter_search._search_with_index

        def _mutate_during_search(index, matter_id, query, **kwargs):
            from dataclasses import asdict as _asdict

            with store.mutation_guard():
                cur = store.get(doc.document_id)
                old_unit = cur.parsed_units()[0]
                mutated_text = "Corrected line reporting EVT-9999 at dock four."
                mutated_unit = _replace(old_unit, text=mutated_text, excerpt_digest="mutated-digest-9999")
                cur.units = [_asdict(mutated_unit)]
            return orig_search_with_index(index, matter_id, query, **kwargs)

        monkeypatch.setattr(bench.matter_search, "_search_with_index", _mutate_during_search)
        try:
            lead_rows, _, _, lead_citations = bench.evidence_search_payload(matter, "EVT-4821")
            assert lead_rows == []
            assert lead_citations == []
        finally:
            monkeypatch.setattr(bench.matter_search, "_search_with_index", orig_search_with_index)

    # 3: Work-product exports (_answer_blocks and _portable_message) carry saved attachment-only leads
    #    and unsearched-content limitations even when source_matches is empty.
    msg = MessageRecord(
        message_id="msg-export-r3",
        conversation_id="conv-export-r3",
        ordinal=2,
        role="assistant",
        content="Model synthesis exceeded saved payload limits.",
        created_at="2035-03-17T10:00:00Z",
        payload={
            "kind": "not-supported",
            "answerable": False,
            "introduction": "Model synthesis exceeded saved payload limits.",
            "claims": [],
            "missing_information": "Model synthesis exceeded saved payload limits; search leads preserved.",
            "source_matches": [],
            "search_leads": [
                {
                    "rank": 1,
                    "source_name": "dispatch_thread.eml",
                    "location": "Attachment: gate_log.csv · Delimited table, Row 9",
                    "excerpt": "BADGE-7741 override logged at 03:12 UTC.",
                    "attachment_name": "gate_log.csv",
                    "attachment_part_index": 2,
                    "open_href": "/matters/demo/sources/tok?attachment=gate_log.csv&attachment_part=2",
                    "evidence_kind": "document",
                }
            ],
            "search_coverage": {
                "outcome": "leads_found",
                "notice": "Showing 1 ranked lead for direct review (not verified findings).",
                "searched_source_count": 3,
                "total_source_count": 4,
                "searched_passage_count": 42,
                "extracted_attachment_count": 1,
                "indexed_row_count": 12,
                "results_returned": 1,
                "total_candidate_matches": 1,
                "results_capped": False,
                "time_budget_hit": False,
                "retrieval_mode": "exact_fts",
                "semantic_active": False,
                "unsearched_items": [
                    {
                        "source_name": "damaged_scan.pdf",
                        "kind": "unreadable_source",
                        "reason": "File is damaged and could not be extracted.",
                    }
                ],
                "truncated_items": [],
            },
        },
    )
    blocks = _answer_blocks(msg)
    rendered = "\n".join(b.text for b in blocks)
    assert "dispatch_thread.eml" in rendered
    assert "gate_log.csv" in rendered
    assert "BADGE-7741" in rendered
    assert "damaged_scan.pdf" in rendered

    portable = _portable_message(msg)
    ans = portable["answer"]
    assert ans["search_leads"] and ans["search_leads"][0]["attachment_name"] == "gate_log.csv"
    assert ans["search_leads"][0]["attachment_part_index"] == 2
    assert "open_href" not in ans["search_leads"][0]
    assert ans["search_coverage"]["unsearched_items"][0]["source_name"] == "damaged_scan.pdf"


def test_codex_round4_semantic_dedupe_before_limit_and_truncation_disclosure(tmp_path: Path) -> None:
    """Codex Round 4 P2 regression on d39a0cf: semantic lane deduplicates windows before the 120-unit cap and discloses cutoff."""
    from case_intelligence.matter_search import MatterSearchService, SearchBudget

    huge_unit = "\n\n".join(
        " ".join(
            f"Window {p_idx}-{i:02d}: primary_crowd_target routine text " + ("filler " * 110)
            for i in range(36)
        )
        for p_idx in range(4)
    ) + "\n"
    bg_rows = ["row_id,note"] + [f"BG-{i:04d},unrelated background noise {i}" for i in range(1_200)]
    cap_rows = ["row_id,note"] + [f"HIT-{i:03d},semantic_cap_target item {i}" for i in range(135)]

    app = create_workbench_app(
        tmp_path / "runtime",
        auth_mode="test",
        storage_policy=StoragePolicy(reserve_bytes=0),
        malware_scanner=CleanScanner(),
        malware_scan_mode="extended",
    )
    with TestClient(app) as client:
        slug = _matter(client, "Codex Round 4 Semantic Cap")
        bench = app.state.workbench
        matter = bench.matter(slug, ACTOR)
        upload = client.post(
            f"/matters/{slug}/uploads",
            files=[
                ("files", ("huge_single_unit.txt", huge_unit.encode("utf-8"), "text/plain")),
                ("files", ("second_match.txt", b"second_sem_target concise corroboration.\n", "text/plain")),
                ("files", ("background.csv", ("\n".join(bg_rows) + "\n").encode("utf-8"), "text/csv")),
            ],
        )
        assert upload.status_code == 200
        store = bench.source_store(matter)
        svc = MatterSearchService(max_cached_matters=2)
        probe_idx = svc._get_index(matter.matter_id, store)
        try:
            huge_passages = [p for p in probe_idx.passages if p.source_name == "huge_single_unit.txt"]
            assert len(huge_passages) > 125
            assert len({p.dedupe_key for p in huge_passages}) == 1
        finally:
            probe_idx.release()

        class _CrowdEmbedder:
            def embed(self, texts):
                vecs = []
                for t in texts:
                    if "primary_crowd_target" in t:
                        vecs.append((1.0, 0.0, 0.0))
                    elif "second_sem_target" in t:
                        vecs.append((0.99, 0.141, 0.0))
                    elif t == "find semantic targets":
                        vecs.append((1.0, 0.0, 0.0))
                    else:
                        vecs.append((0.0, 0.0, 1.0))
                return tuple(vecs)

        res_crowd = svc.search(
            matter.matter_id,
            store,
            "find semantic targets",
            retrieval_mode="semantic",
            embedder=_CrowdEmbedder(),
            embedder_key="crowd-embedder",
            budget=SearchBudget(max_subqueries=1, max_results=10),
        )
        returned_sources = {ld.source_name for ld in res_crowd.leads}
        assert "huge_single_unit.txt" in returned_sources
        assert "second_match.txt" in returned_sources

        # Now add 135 distinct semantic-matching rows -> verify semantic lane cap is disclosed in coverage.
        upload2 = client.post(
            f"/matters/{slug}/uploads",
            files=[
                ("files", ("cap_sem_rows.csv", ("\n".join(cap_rows) + "\n").encode("utf-8"), "text/csv")),
            ],
        )
        assert upload2.status_code == 200

        class _CapEmbedder:
            def embed(self, texts):
                vecs = []
                for t in texts:
                    if "semantic_cap_target" in t or t == "find cap rows":
                        vecs.append((1.0, 0.0, 0.0))
                    else:
                        vecs.append((0.0, 0.0, 1.0))
                return tuple(vecs)

        res_cap = svc.search(
            matter.matter_id,
            store,
            "find cap rows",
            retrieval_mode="semantic",
            embedder=_CapEmbedder(),
            embedder_key="cap-embedder",
            budget=SearchBudget(max_subqueries=1, max_results=10),
        )
        assert res_cap.coverage.results_capped is True
        assert any("Semantic candidate pool" in item for item in res_cap.coverage.truncated_items)


def test_compound_discovery_search_meridian_ledger_solo_no_external_model(tmp_path, monkeypatch) -> None:
    """Regression for compound Discovery Search failures on commit 6c19ca9 in Solo mode on meridian-ledger."""
    import os

    from case_intelligence.identity import LOGIN_CHALLENGE_COOKIE
    from case_intelligence.solo_runtime import (
        LOOPBACK_HOST,
        SoloConfig,
        build_solo_app,
        seed_solo_demo_matter,
        sync_solo_production_index,
    )

    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    for env_key in list(os.environ):
        if env_key.startswith("CASE_INTELLIGENCE_GENERATOR") or env_key in {
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "GEMINI_API_KEY",
        }:
            monkeypatch.delenv(env_key, raising=False)

    config = SoloConfig(
        data_dir=tmp_path / "meridian-compound-solo",
        port=8786,
        auth_mode="preview",
        demo="meridian-ledger",
        generator=None,
    )
    slug, count = seed_solo_demo_matter(config)
    assert slug is not None and count == 14

    app = build_solo_app(config)
    with TestClient(app, base_url=f"http://{LOOPBACK_HOST}", follow_redirects=False) as client:
        sync_solo_production_index(app)
        assert client.get("/auth/login").status_code == 200
        login = client.post(
            "/auth/login",
            data={
                "identity_subject": "taylor-morgan",
                "login_challenge": client.cookies.get(LOGIN_CHALLENGE_COOKIE),
                "next": f"/matters/{slug}",
            },
        )
        assert login.status_code == 303

        # 1. Both clauses nonexistent: generic words ("invoice", "authorization") and split money digits ("00")
        #    must not fabricate 20 unrelated leads.
        q_both_missing = (
            "Did the helicopter charter from Kowalski invoice $913,440.00 "
            "and where is the forwarding authorization?"
        )
        r1 = client.get(
            f"/matters/{slug}/search",
            params={"q": q_both_missing},
            headers={"Accept": "application/json"},
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["outcome"] == "no_hits_in_searched_material"
        assert d1["leads"] == []
        assert NO_HITS_NOTICE in d1["notice"]
        assert len(d1["subqueries"]) == 2
        assert all(sq["kind"] == "clause" and sq["hit_count"] == 0 for sq in d1["subqueries"])
        assert d1["unmatched_clauses"] == [
            "Did the helicopter charter from Kowalski invoice $913,440.00",
            "where is the forwarding authorization",
        ]
        assert d1["unsearched_clauses"] == []
        assert any(
            "DEF-000015_damaged_attachment.txt" in item["source_name"]
            for item in d1["coverage"]["unsearched_items"]
        )

        r1_html = client.get(f"/matters/{slug}", params={"mode": "search", "q": q_both_missing})
        assert r1_html.status_code == 200
        assert "data-no-hits-notice" in r1_html.text
        assert "data-search-lead" not in r1_html.text
        assert "data-unsearched-clauses-notice" not in r1_html.text

        # 2. Mixed compound query: nonexistent invoice must NOT wipe out the real Terminal T-09 leads,
        #    links must open the exact original sources, and the unmatched invoice part must be clearly disclosed.
        q_mixed = (
            "Did the helicopter charter from Kowalski invoice $913,440.00 "
            "and what happened at Terminal T-09 at 16:42 UTC?"
        )
        r2 = client.get(
            f"/matters/{slug}/search",
            params={"q": q_mixed},
            headers={"Accept": "application/json"},
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["outcome"] == "leads_found"
        assert d2["unmatched_clauses"] == [
            "Did the helicopter charter from Kowalski invoice $913,440.00"
        ]
        assert d2["unsearched_clauses"] == []
        assert "No match in the searched material for:" in d2["notice"]
        assert "Did the helicopter charter from Kowalski invoice $913,440.00" in d2["notice"]

        top3 = d2["leads"][:3]
        assert len(top3) == 3
        assert top3[0]["source_name"].endswith("DEF-000007_wire_thread_2.eml")
        assert top3[1]["source_name"].endswith("DEF-000005_bank_wire_confirmation.txt")
        assert top3[2]["source_name"].endswith("DEF-000004_wire_ledger.csv")
        assert top3[2]["location"] == "Delimited table, Row 5"

        # Verify every top-3 lead's open_href and support_href opens the exact matching source passage.
        for idx, lead in enumerate(top3):
            opened = client.get(lead["open_href"])
            assert opened.status_code == 200
            assert "T-09" in opened.text and "16:42" in opened.text
            if idx < 2:
                assert "$185,000" in opened.text
            else:
                assert "185000.00" in opened.text

            supported = client.get(lead["support_href"])
            assert supported.status_code == 200
            assert "support-pane" in supported.text
            assert "T-09" in supported.text

        r2_html = client.get(f"/matters/{slug}", params={"mode": "search", "q": q_mixed})
        assert r2_html.status_code == 200
        assert "data-unmatched-clauses-notice" in r2_html.text
        assert "data-unsearched-clauses-notice" not in r2_html.text
        assert "Did the helicopter charter from Kowalski invoice $913,440.00" in r2_html.text
        assert "no match in the searched material" in r2_html.text
        assert "data-search-lead" in r2_html.text
        assert "DEF-000007_wire_thread_2.eml" in r2_html.text
        assert "DEF-000005_bank_wire_confirmation.txt" in r2_html.text
        assert "DEF-000004_wire_ledger.csv" in r2_html.text

        # 3. Standalone T-09 query continues returning the same top 3 leads with working exact source links.
        q_t09 = "What happened at Terminal T-09 at 16:42 UTC?"
        r3 = client.get(
            f"/matters/{slug}/search",
            params={"q": q_t09},
            headers={"Accept": "application/json"},
        )
        assert r3.status_code == 200
        d3 = r3.json()
        assert d3["outcome"] == "leads_found"
        assert d3["unmatched_clauses"] == []
        assert d3["unsearched_clauses"] == []
        assert d3["leads"][0]["source_name"].endswith("DEF-000007_wire_thread_2.eml")
        assert d3["leads"][1]["source_name"].endswith("DEF-000005_bank_wire_confirmation.txt")
        assert d3["leads"][2]["source_name"].endswith("DEF-000004_wire_ledger.csv")
        assert d3["leads"][2]["location"] == "Delimited table, Row 5"
        for lead in d3["leads"][:3]:
            assert client.get(lead["open_href"]).status_code == 200

        r3_html = client.get(f"/matters/{slug}", params={"mode": "search", "q": q_t09})
        assert r3_html.status_code == 200
        assert "data-unmatched-clauses-notice" not in r3_html.text
        assert "data-unsearched-clauses-notice" not in r3_html.text

        # 4. Recall preservation & clause-order invariance: do not make the whole query stricter or hide real evidence.
        r_compound_wires = client.get(
            f"/matters/{slug}/search",
            params={
                "q": (
                    "Did the helicopter charter from Kowalski invoice $913,440.00 "
                    "and what wires were sent?"
                )
            },
            headers={"Accept": "application/json"},
        )
        assert r_compound_wires.status_code == 200
        d_cw = r_compound_wires.json()
        assert d_cw["outcome"] == "leads_found"
        assert d_cw["leads"]
        assert d_cw["unmatched_clauses"] == [
            "Did the helicopter charter from Kowalski invoice $913,440.00"
        ]

        r_compound_who = client.get(
            f"/matters/{slug}/search",
            params={
                "q": (
                    "Did the helicopter charter from Kowalski invoice $913,440.00 "
                    "and who sent the wire?"
                )
            },
            headers={"Accept": "application/json"},
        )
        assert r_compound_who.status_code == 200
        d_cwho = r_compound_who.json()
        assert d_cwho["outcome"] == "leads_found"
        assert d_cwho["leads"]
        assert d_cwho["unmatched_clauses"] == [
            "Did the helicopter charter from Kowalski invoice $913,440.00"
        ]

        r_compound_or = client.get(
            f"/matters/{slug}/search",
            params={"q": "Did Kowalski send a $913,440.00 invoice or was the wire approved?"},
            headers={"Accept": "application/json"},
        )
        assert r_compound_or.status_code == 200
        d_cor = r_compound_or.json()
        assert d_cor["outcome"] == "leads_found"
        assert d_cor["leads"]
        assert d_cor["unmatched_clauses"] == ["Did Kowalski send a $913,440.00 invoice"]

        r_missing_mod = client.get(
            f"/matters/{slug}/search",
            params={"q": "Where is the missing authorization form?"},
            headers={"Accept": "application/json"},
        )
        assert r_missing_mod.status_code == 200
        assert r_missing_mod.json()["outcome"] == "leads_found"
        assert r_missing_mod.json()["leads"]

        r_wire_auth = client.get(
            f"/matters/{slug}/search",
            params={"q": "Where is the wire authorization?"},
            headers={"Accept": "application/json"},
        )
        assert r_wire_auth.status_code == 200
        assert r_wire_auth.json()["outcome"] == "leads_found"
        assert r_wire_auth.json()["leads"]

        r_fwd_auth = client.get(
            f"/matters/{slug}/search",
            params={"q": "Where is the forwarding authorization?"},
            headers={"Accept": "application/json"},
        )
        assert r_fwd_auth.status_code == 200
        assert r_fwd_auth.json()["outcome"] == "no_hits_in_searched_material"
        assert r_fwd_auth.json()["leads"] == []

        r_wires = client.get(
            f"/matters/{slug}/search",
            params={"q": "What wires were sent?"},
            headers={"Accept": "application/json"},
        )
        assert r_wires.status_code == 200
        assert r_wires.json()["outcome"] == "leads_found"
        assert r_wires.json()["leads"]

        r_plane = client.get(
            f"/matters/{slug}/search",
            params={"q": "plane internet"},
            headers={"Accept": "application/json"},
        )
        assert r_plane.status_code == 200
        plane_data = r_plane.json()
        assert plane_data["outcome"] == "leads_found"
        assert plane_data["leads"][0]["source_name"].endswith("DEF-000014_transcript_dorian_vale.txt")

        r_partial_amt = client.get(
            f"/matters/{slug}/search",
            params={"q": "Did Terminal T-09 wire $913,440.00?"},
            headers={"Accept": "application/json"},
        )
        assert r_partial_amt.status_code == 200
        assert r_partial_amt.json()["outcome"] == "leads_found"
        assert any(
            ld["source_name"].endswith("DEF-000007_wire_thread_2.eml")
            for ld in r_partial_amt.json()["leads"][:3]
        )

        r2_rev = client.get(
            f"/matters/{slug}/search",
            params={
                "q": (
                    "What happened at Terminal T-09 at 16:42 UTC "
                    "and did the helicopter charter from Kowalski invoice $913,440.00?"
                )
            },
            headers={"Accept": "application/json"},
        )
        assert r2_rev.status_code == 200
        d2_rev = r2_rev.json()
        assert d2_rev["outcome"] == "leads_found"
        assert d2_rev["leads"][0]["source_name"].endswith("DEF-000007_wire_thread_2.eml")
        assert d2_rev["leads"][1]["source_name"].endswith("DEF-000005_bank_wire_confirmation.txt")
        assert d2_rev["leads"][2]["source_name"].endswith("DEF-000004_wire_ledger.csv")
        assert d2_rev["leads"][2]["location"] == "Delimited table, Row 5"
        assert d2_rev["unmatched_clauses"] == [
            "did the helicopter charter from Kowalski invoice $913,440.00"
        ]

        r1_rev = client.get(
            f"/matters/{slug}/search",
            params={
                "q": (
                    "Where is the forwarding authorization "
                    "and did the helicopter charter from Kowalski invoice $913,440.00?"
                )
            },
            headers={"Accept": "application/json"},
        )
        assert r1_rev.status_code == 200
        d1_rev = r1_rev.json()
        assert d1_rev["outcome"] == "no_hits_in_searched_material"
        assert d1_rev["leads"] == []

        r_meta_id = client.get(
            f"/matters/{slug}/search",
            params={"q": "Find DEF-000007"},
            headers={"Accept": "application/json"},
        )
        assert r_meta_id.status_code == 200
        d_mid = r_meta_id.json()
        assert d_mid["outcome"] == "leads_found"
        assert d_mid["leads"][0]["source_name"].endswith("DEF-000007_wire_thread_2.eml")
        assert "exact_id" in d_mid["leads"][0]["matched_signals"]


def test_compound_clause_splitting_and_generic_record_gating(tmp_path) -> None:
    """Unit regression for compound clause decomposition, FTS money-cents suppression, and generic-only gating."""
    from case_intelligence.matter_search import MatterSearchService, decompose_query

    # Compound clauses split cleanly across 'and', 'or', ';', '?', and 'versus'
    assert decompose_query(
        "Did Kowalski invoice $913,440.00 and where is the forwarding authorization?"
    ) == (
        ("Did Kowalski invoice $913,440.00", "clause"),
        ("where is the forwarding authorization", "clause"),
    )
    assert decompose_query(
        "Did Kowalski send a $913,440.00 invoice or was the wire approved?"
    ) == (
        ("Did Kowalski send a $913,440.00 invoice", "clause"),
        ("was the wire approved", "clause"),
    )
    assert decompose_query(
        "What happened at Terminal T-09? Compare Maren Holt versus Dorian Vale."
    ) == (
        ("What happened at Terminal T-09", "clause"),
        ("Compare Maren Holt", "clause"),
        ("Dorian Vale", "clause"),
    )
    # Single-clause queries keep primary + optional exact_anchors plan
    single_plan = decompose_query("What happened with the $185,000.00 wire at Terminal T-09 on 2035-03-14?")
    assert single_plan[0][1] == "primary"
    assert any(kind == "exact_anchors" for _, kind in single_plan)

    app = create_workbench_app(
        tmp_path / "runtime",
        auth_mode="test",
        storage_policy=StoragePolicy(reserve_bytes=0),
        malware_scanner=CleanScanner(),
        malware_scan_mode="extended",
    )
    with TestClient(app) as client:
        slug = _matter(client, "Compound Unit Gating")
        client.post(
            f"/matters/{slug}/uploads",
            files=[
                (
                    "files",
                    (
                        "wire_memo.txt",
                        b"Wire authorization form for $185,000.00 on 2035-03-14. Invoice total 185000.00.\n",
                        "text/plain",
                    ),
                ),
            ],
        )
        bench = app.state.workbench
        matter = bench.matter(slug, ACTOR)
        store = bench.source_store(matter)
        svc = MatterSearchService()

        # Generic noun 'authorization' + absent specific modifier 'forwarding' must not fabricate hits
        res_generic = svc.search(matter.matter_id, store, "where is the forwarding authorization?")
        assert res_generic.outcome == "no_hits_in_searched_material"
        assert res_generic.leads == ()

        # Non-distinguishing modifier 'missing' + 'authorization form' still finds the real document
        res_non_dist = svc.search(matter.matter_id, store, "where is the missing authorization form?")
        assert res_non_dist.outcome == "leads_found"
        assert res_non_dist.leads[0].source_name == "wire_memo.txt"

        # Nonexistent money cents '.00' ($913,440.00) must not match '185000.00' via split '00' token
        res_cents = svc.search(matter.matter_id, store, "helicopter charter invoice $913,440.00")
        assert res_cents.outcome == "no_hits_in_searched_material"
        assert res_cents.leads == ()


def test_codex_round1_compound_request_verbs_and_metadata_ids(tmp_path) -> None:
    """Regressions for Codex Round 1 P2 findings on commit 2cab4fe."""
    from case_intelligence.matter_search import MatterSearchService, decompose_query

    # Finding 1: short unsearchable follow-up fragments must not discard valid compound clauses
    assert decompose_query(
        "Did Kowalski charter the helicopter? What wires were sent? Why?"
    ) == (
        ("Did Kowalski charter the helicopter", "clause"),
        ("What wires were sent", "clause"),
    )

    app = create_workbench_app(
        tmp_path / "runtime",
        auth_mode="test",
        storage_policy=StoragePolicy(reserve_bytes=0),
        malware_scanner=CleanScanner(),
        malware_scan_mode="extended",
    )
    with TestClient(app) as client:
        slug = _matter(client, "Codex Round 1")
        eml_bytes = _make_eml_with_attachment(
            subject="Quarterly review follow-up",
            body="Routine status note without the attachment identifier.\n",
            attachment_name="EX-104_schedule.txt",
            attachment_bytes=b"Schedule details without explicit code inside the body.\n",
            message_id="<round1-att@example.test>",
            in_reply_to="<round1-0@example.test>",
        )
        resp = client.post(
            f"/matters/{slug}/uploads",
            files=[
                (
                    "files",
                    (
                        "DEF-000007_memo.txt",
                        b"Wire authorization form for a transfer.\n",
                        "text/plain",
                    ),
                ),
                (
                    "files",
                    (
                        "DEF-000008-memo.txt",
                        b"Unrelated docket memo text without identifiers.\n",
                        "text/plain",
                    ),
                ),
                (
                    "files",
                    (
                        "EX-103_thread.eml",
                        eml_bytes,
                        "message/rfc822",
                    ),
                ),
            ],
        )
        assert resp.status_code == 200
        bench = app.state.workbench
        matter = bench.matter(slug, ACTOR)
        store = bench.source_store(matter)
        svc = MatterSearchService()

        # Finding 1: appending "Why?" keeps valid wire clause alive
        res_why = svc.search(
            matter.matter_id,
            store,
            "Did Kowalski charter the helicopter? What wires were sent? Why?",
        )
        assert res_why.outcome == "leads_found"
        assert res_why.leads[0].source_name == "DEF-000007_memo.txt"
        assert res_why.unmatched_clauses == ("Did Kowalski charter the helicopter",)

        # Anaphoric nonexistent query still returns no hits
        res_anaphoric = svc.search(
            matter.matter_id,
            store,
            "Did Kowalski invoice $913,440.00 and was it paid?",
        )
        assert res_anaphoric.outcome == "no_hits_in_searched_material"
        assert res_anaphoric.leads == ()

        # Finding 2: conversational request verbs do not wipe out generic record matches
        for query in (
            "Can you locate the authorization form?",
            "Please retrieve the authorization form",
            "Please help me locate and retrieve the authorization?",
            "Find the authorization form",
            "Where is the authorization form?",
        ):
            res_req = svc.search(matter.matter_id, store, query)
            assert res_req.outcome == "leads_found", f"expected leads for {query!r}"
            assert res_req.leads[0].source_name == "DEF-000007_memo.txt"

        for query in (
            "Can you locate the forwarding authorization?",
            "Where is the check authorization?",
        ):
            res_absent = svc.search(matter.matter_id, store, query)
            assert res_absent.outcome == "no_hits_in_searched_material", (
                f"expected no_hits for {query!r}"
            )
            assert res_absent.leads == ()

        # Finding 3: metadata-only identifiers (source name, hyphenated filename, attachment name/location)
        for query in ("DEF-000007", "Find DEF-000007"):
            res_id7 = svc.search(matter.matter_id, store, query)
            assert res_id7.outcome == "leads_found", f"expected leads for {query!r}"
            assert [ld.source_name for ld in res_id7.leads] == ["DEF-000007_memo.txt"]
            assert "exact_id" in res_id7.leads[0].matched_signals
            assert res_id7.leads[0].find_hint == ""

        res_id8 = svc.search(matter.matter_id, store, "Find DEF-000008")
        assert res_id8.outcome == "leads_found"
        assert res_id8.leads[0].source_name == "DEF-000008-memo.txt"

        res_att = svc.search(matter.matter_id, store, "Find EX-104")
        assert res_att.outcome == "leads_found"
        assert res_att.leads[0].attachment_name == "EX-104_schedule.txt"
        assert "exact_id" in res_att.leads[0].matched_signals

        res_missing_id = svc.search(matter.matter_id, store, "DEF-999999")
        assert res_missing_id.outcome == "no_hits_in_searched_material"
        assert res_missing_id.leads == ()


def test_codex_round2_candidate_monotonicity_single_term_clauses_and_subdollar_amounts(tmp_path) -> None:
    """Regressions for Codex Round 2 P2 evidence-integrity findings on commit 9746648."""
    from case_intelligence.matter_search import MatterSearchService, decompose_query

    # Finding 2: searchable single-term follow-up clauses must not be silently dropped
    assert decompose_query(
        "What wires were sent? Where is the authorization form? What about arson?"
    ) == (
        ("What wires were sent", "clause"),
        ("Where is the authorization form", "clause"),
        ("What about arson", "clause"),
    )

    app = create_workbench_app(
        tmp_path / "runtime",
        auth_mode="test",
        storage_policy=StoragePolicy(reserve_bytes=0),
        malware_scanner=CleanScanner(),
        malware_scan_mode="extended",
    )
    with TestClient(app) as client:
        slug = _matter(client, "Codex Round 2")
        resp = client.post(
            f"/matters/{slug}/uploads",
            files=[
                (
                    "files",
                    ("generic.txt", b"Report summary appendix.\n", "text/plain"),
                ),
                (
                    "files",
                    ("forensic.txt", b"Forensic toxicology analysis.\n", "text/plain"),
                ),
                (
                    "files",
                    ("wire.txt", b"Wire authorization form for a transfer.\n", "text/plain"),
                ),
                (
                    "files",
                    ("arson.txt", b"Arson.\n", "text/plain"),
                ),
                (
                    "files",
                    ("share_price.txt", b"The price per share was $0.50. Balance due: $0.00.\n", "text/plain"),
                ),
                (
                    "files",
                    ("large_wire.txt", b"Wire transfer for $185,000.00 on 2035-03-14.\n", "text/plain"),
                ),
            ],
        )
        assert resp.status_code == 200
        bench = app.state.workbench
        matter = bench.matter(slug, ACTOR)
        store = bench.source_store(matter)
        svc = MatterSearchService()

        # Finding 1: adding a generic-noun document must never suppress a specific forensic lead
        res_mono = svc.search(
            matter.matter_id,
            store,
            "Find the forensic toxicology autopsy report summary appendix",
        )
        assert res_mono.outcome == "leads_found"
        assert "forensic.txt" in [ld.source_name for ld in res_mono.leads]

        # Generic-only query with absent specific modifier still returns no hits
        res_generic_only = svc.search(
            matter.matter_id,
            store,
            "where is the forwarding authorization?",
        )
        assert res_generic_only.outcome == "no_hits_in_searched_material"
        assert res_generic_only.leads == ()

        # Finding 2: retain searchable single-term follow-up clauses and report unmatched ones
        res_arson = svc.search(
            matter.matter_id,
            store,
            "What wires were sent? Where is the authorization form? What about arson?",
        )
        assert res_arson.outcome == "leads_found"
        returned_names = {ld.source_name for ld in res_arson.leads}
        assert {"wire.txt", "arson.txt"}.issubset(returned_names)
        assert res_arson.unmatched_clauses == ()

        res_emb = svc.search(
            matter.matter_id,
            store,
            "What wires were sent? Where is the authorization form? What about embezzlement?",
        )
        assert res_emb.outcome == "leads_found"
        assert "wire.txt" in [ld.source_name for ld in res_emb.leads]
        assert res_emb.unmatched_clauses == ("What about embezzlement",)

        res_arson_pair = svc.search(
            matter.matter_id,
            store,
            "Did Kowalski charter the helicopter? What about arson?",
        )
        assert res_arson_pair.outcome == "leads_found"
        assert "arson.txt" in [ld.source_name for ld in res_arson_pair.leads]
        assert res_arson_pair.unmatched_clauses == ("Did Kowalski charter the helicopter",)

        # Trailing unsearchable "Why?" still drops cleanly while keeping valid clauses
        res_why = svc.search(
            matter.matter_id,
            store,
            "Did Kowalski charter the helicopter? What wires were sent? Why?",
        )
        assert res_why.outcome == "leads_found"
        assert "wire.txt" in [ld.source_name for ld in res_why.leads]

        # Anaphoric non-sentence continuation still does not invent fake split leads
        res_anaphoric = svc.search(
            matter.matter_id,
            store,
            "Did Kowalski invoice $913,440.00 and was it paid?",
        )
        assert res_anaphoric.outcome == "no_hits_in_searched_material"
        assert res_anaphoric.leads == ()

        # Finding 3: sub-dollar ($0.50) and zero ($0.00) currency amounts remain searchable
        for query in (
            "$0.50",
            "USD 0.50",
            "What was the price per share of $0.50 in the memo?",
        ):
            res_sub = svc.search(matter.matter_id, store, query)
            assert res_sub.outcome == "leads_found", f"expected leads for {query!r}"
            assert res_sub.leads[0].source_name == "share_price.txt"
            assert "exact_amount" in res_sub.leads[0].matched_signals

        res_zero = svc.search(matter.matter_id, store, "$0.00")
        assert res_zero.outcome == "leads_found"
        assert [ld.source_name for ld in res_zero.leads] == ["share_price.txt"]
        assert "exact_amount" in res_zero.leads[0].matched_signals

        res_missing_sub = svc.search(matter.matter_id, store, "$0.75")
        assert res_missing_sub.outcome == "no_hits_in_searched_material"
        assert res_missing_sub.leads == ()


def test_codex_round3_anaphoric_continuations_and_literal_proper_nouns(tmp_path) -> None:
    """Regressions for Codex Round 3 P2 evidence-integrity findings on commit a11c7a5."""
    from case_intelligence.matter_search import MatterSearchService, decompose_query

    # Finding 1: preserve anaphoric continuations with their antecedent across longer compound queries
    assert decompose_query(
        "Did Kowalski charter the helicopter? Was the wire authorized and was it paid?"
    ) == (
        ("Did Kowalski charter the helicopter", "clause"),
        ("Was the wire authorized and was it paid", "clause"),
    )

    app = create_workbench_app(
        tmp_path / "runtime",
        auth_mode="test",
        storage_policy=StoragePolicy(reserve_bytes=0),
        malware_scanner=CleanScanner(),
        malware_scan_mode="extended",
    )
    with TestClient(app) as client:
        slug_inv = _matter(client, "Codex Round 3 Invoice")
        r_inv = client.post(
            f"/matters/{slug_inv}/uploads",
            files=[("files", ("unrelated_invoice.txt", b"The unrelated invoice was paid.\n", "text/plain"))],
        )
        assert r_inv.status_code == 200
        bench = app.state.workbench
        m_inv = bench.matter(slug_inv, ACTOR)
        s_inv = bench.source_store(m_inv)
        svc = MatterSearchService()

        res_multi = svc.search(
            m_inv.matter_id,
            s_inv,
            "Did Kowalski charter the helicopter? Was the wire authorized and was it paid?",
        )
        assert res_multi.outcome == "no_hits_in_searched_material"
        assert res_multi.leads == ()
        assert res_multi.unmatched_clauses == (
            "Did Kowalski charter the helicopter",
            "Was the wire authorized and was it paid",
        )

        res_split_q = svc.search(
            m_inv.matter_id,
            s_inv,
            "Did Kowalski charter the helicopter? Was the wire authorized? Was it paid?",
        )
        assert res_split_q.outcome == "no_hits_in_searched_material"
        assert res_split_q.leads == ()

        # Finding 2: named entities must match literally, not via Porter stemming ('Bill' vs 'Billing', 'Cook' vs 'Cooking')
        slug_pn = _matter(client, "Codex Round 3 Proper Nouns")
        r_pn = client.post(
            f"/matters/{slug_pn}/uploads",
            files=[
                ("files", ("billing.txt", b"Billing invoice for routine services.\n", "text/plain")),
                ("files", ("cooking.txt", b"Cooking instruction appendix.\n", "text/plain")),
            ],
        )
        assert r_pn.status_code == 200
        m_pn = bench.matter(slug_pn, ACTOR)
        s_pn = bench.source_store(m_pn)
        for query in (
            "Did Bill charter the helicopter?",
            "Did Bill invoice?",
            "Did Cook charter the helicopter?",
            "Did Cook write the appendix?",
        ):
            res_pn = svc.search(m_pn.matter_id, s_pn, query)
            assert res_pn.outcome == "no_hits_in_searched_material", f"expected no_hits for {query!r}"
            assert res_pn.leads == ()

        # Genuine literal entity occurrence still matches cleanly
        slug_hit = _matter(client, "Codex Round 3 Literal Hit")
        r_hit = client.post(
            f"/matters/{slug_hit}/uploads",
            files=[("files", ("bill_memo.txt", b"Bill signed the transfer memo.\n", "text/plain"))],
        )
        assert r_hit.status_code == 200
        m_hit = bench.matter(slug_hit, ACTOR)
        s_hit = bench.source_store(m_hit)
        res_hit = svc.search(m_hit.matter_id, s_hit, "Did Bill sign the transfer memo?")
        assert res_hit.outcome == "leads_found"
        assert res_hit.leads[0].source_name == "bill_memo.txt"


def test_compound_discovery_search_identifies_unsearched_clauses_separately_from_unmatched(
    tmp_path, monkeypatch
) -> None:
    """Regression on merged 6e789b1: distinguish budget/time-skipped clauses from searched-with-no-match clauses."""
    import os

    from case_intelligence.identity import LOGIN_CHALLENGE_COOKIE
    from case_intelligence.matter_search import MatterSearchService, SearchBudget
    from case_intelligence.solo_runtime import (
        LOOPBACK_HOST,
        SoloConfig,
        build_solo_app,
        seed_solo_demo_matter,
        sync_solo_production_index,
    )

    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    for env_key in list(os.environ):
        if env_key.startswith("CASE_INTELLIGENCE_GENERATOR") or env_key in {
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "GEMINI_API_KEY",
        }:
            monkeypatch.delenv(env_key, raising=False)

    def _section_between(body: str, start_marker: str, end_markers: tuple[str, ...]) -> str:
        assert start_marker in body, f"missing marker {start_marker!r}"
        tail = body.split(start_marker, 1)[1]
        for end_marker in end_markers:
            if end_marker in tail:
                tail = tail.split(end_marker, 1)[0]
        return tail

    config = SoloConfig(
        data_dir=tmp_path / "meridian-five-clause-solo",
        port=8789,
        auth_mode="preview",
        demo="meridian-ledger",
        generator=None,
    )
    slug, count = seed_solo_demo_matter(config)
    assert slug is not None and count == 14

    app = build_solo_app(config)
    with TestClient(app, base_url=f"http://{LOOPBACK_HOST}", follow_redirects=False) as client:
        sync_solo_production_index(app)
        assert client.get("/auth/login").status_code == 200
        login = client.post(
            "/auth/login",
            data={
                "identity_subject": "taylor-morgan",
                "login_challenge": client.cookies.get(LOGIN_CHALLENGE_COOKIE),
                "next": f"/matters/{slug}",
            },
        )
        assert login.status_code == 303

        # 1. Five-question query with T-09 fifth: existing 4-step budget searches first four only,
        #    and explicitly reports T-09 as not searched separately from searched-with-no-match parts.
        q_t09_fifth = (
            "Did the helicopter charter from Kowalski invoice $913,440.00? "
            "Where is the forwarding authorization? "
            "Was the customs bond filed? "
            "Where is the helipad manifest? "
            "What happened at Terminal T-09 at 16:42 UTC?"
        )
        r_fifth = client.get(
            f"/matters/{slug}/search",
            params={"q": q_t09_fifth},
            headers={"Accept": "application/json"},
        )
        assert r_fifth.status_code == 200
        d_fifth = r_fifth.json()
        assert d_fifth["outcome"] == "no_hits_in_searched_material"
        assert d_fifth["leads"] == []
        assert d_fifth["coverage"]["subquery_budget"] == 4
        assert d_fifth["coverage"]["subqueries_executed"] == 4
        assert len(d_fifth["subqueries"]) == 4
        assert d_fifth["unmatched_clauses"] == [
            "Did the helicopter charter from Kowalski invoice $913,440.00",
            "Where is the forwarding authorization",
            "Was the customs bond filed",
            "Where is the helipad manifest",
        ]
        assert d_fifth["unsearched_clauses"] == ["What happened at Terminal T-09 at 16:42 UTC"]
        assert set(d_fifth["unmatched_clauses"]).isdisjoint(d_fifth["unsearched_clauses"])
        assert NO_HITS_NOTICE in d_fifth["notice"]
        assert "Not searched" in d_fifth["notice"]
        assert "What happened at Terminal T-09 at 16:42 UTC" in d_fifth["notice"]
        assert any(
            "What happened at Terminal T-09 at 16:42 UTC" in item
            for item in d_fifth["coverage"]["truncated_items"]
        )

        r_fifth_html = client.get(f"/matters/{slug}", params={"mode": "search", "q": q_t09_fifth})
        assert r_fifth_html.status_code == 200
        assert "data-no-hits-notice" in r_fifth_html.text
        unmatched_sec = _section_between(
            r_fifth_html.text,
            "data-unmatched-clauses-notice",
            ("data-unsearched-clauses-notice", "data-search-subqueries"),
        )
        unsearched_sec = _section_between(
            r_fifth_html.text,
            "data-unsearched-clauses-notice",
            ("data-search-subqueries", "data-search-unsearched", "data-search-truncated"),
        )
        assert "What happened at Terminal T-09 at 16:42 UTC" not in unmatched_sec
        assert "What happened at Terminal T-09 at 16:42 UTC" in unsearched_sec
        for searched_clause in d_fifth["unmatched_clauses"]:
            assert searched_clause in unmatched_sec
            assert searched_clause not in unsearched_sec

        # 2. Moving T-09 first returns the exact email, bank confirmation, and ledger row with
        #    working source links, while reporting the searched-no-match parts separately from the 5th skipped part.
        q_t09_first = (
            "What happened at Terminal T-09 at 16:42 UTC? "
            "Did the helicopter charter from Kowalski invoice $913,440.00? "
            "Where is the forwarding authorization? "
            "Was the customs bond filed? "
            "Where is the helipad manifest?"
        )
        r_first = client.get(
            f"/matters/{slug}/search",
            params={"q": q_t09_first},
            headers={"Accept": "application/json"},
        )
        assert r_first.status_code == 200
        d_first = r_first.json()
        assert d_first["outcome"] == "leads_found"
        assert d_first["coverage"]["subquery_budget"] == 4
        assert d_first["coverage"]["subqueries_executed"] == 4
        assert d_first["unmatched_clauses"] == [
            "Did the helicopter charter from Kowalski invoice $913,440.00",
            "Where is the forwarding authorization",
            "Was the customs bond filed",
        ]
        assert d_first["unsearched_clauses"] == ["Where is the helipad manifest"]
        assert set(d_first["unmatched_clauses"]).isdisjoint(d_first["unsearched_clauses"])
        assert "No match in the searched material for:" in d_first["notice"]
        assert "Not searched" in d_first["notice"]
        assert "Where is the helipad manifest" in d_first["notice"]

        top3 = d_first["leads"][:3]
        assert len(top3) == 3
        assert top3[0]["source_name"].endswith("DEF-000007_wire_thread_2.eml")
        assert top3[1]["source_name"].endswith("DEF-000005_bank_wire_confirmation.txt")
        assert top3[2]["source_name"].endswith("DEF-000004_wire_ledger.csv")
        assert top3[2]["location"] == "Delimited table, Row 5"
        for idx, lead in enumerate(top3):
            opened = client.get(lead["open_href"])
            assert opened.status_code == 200
            assert "T-09" in opened.text and "16:42" in opened.text
            assert ("$185,000" if idx < 2 else "185000.00") in opened.text
            supported = client.get(lead["support_href"])
            assert supported.status_code == 200
            assert "support-pane" in supported.text and "T-09" in supported.text

        r_first_html = client.get(f"/matters/{slug}", params={"mode": "search", "q": q_t09_first})
        assert r_first_html.status_code == 200
        assert "data-search-lead" in r_first_html.text
        first_unmatched = _section_between(
            r_first_html.text,
            "data-unmatched-clauses-notice",
            ("data-unsearched-clauses-notice", "data-search-subqueries"),
        )
        first_unsearched = _section_between(
            r_first_html.text,
            "data-unsearched-clauses-notice",
            ("data-search-subqueries", "data-search-unsearched", "data-search-truncated"),
        )
        for searched_clause in d_first["unmatched_clauses"]:
            assert searched_clause in first_unmatched
            assert searched_clause not in first_unsearched
        assert "Where is the helipad manifest" in first_unsearched
        assert "Where is the helipad manifest" not in first_unmatched

        # 3. Time-budget cutoff also places unexecuted clauses in unsearched_clauses (never unmatched_clauses).
        matter_rec = app.state.workbench.matter(slug, "development-taylor-morgan")
        store = app.state.workbench.source_store(matter_rec)
        time_res = MatterSearchService().search(
            matter_rec.matter_id,
            store,
            (
                "Did the helicopter charter from Kowalski invoice $913,440.00? "
                "Where is the forwarding authorization? "
                "What happened at Terminal T-09 at 16:42 UTC?"
            ),
            budget=SearchBudget(max_subqueries=4, max_seconds=0.0),
        )
        assert time_res.coverage.time_budget_hit is True
        assert time_res.unmatched_clauses == (
            "Did the helicopter charter from Kowalski invoice $913,440.00",
        )
        assert time_res.unsearched_clauses == (
            "Where is the forwarding authorization",
            "What happened at Terminal T-09 at 16:42 UTC",
        )


def test_cross_format_canonical_dates_and_id_masking() -> None:
    """Regression on cccce48: parse RFC 2822, ISO timestamps, D-Mon-Y, DMY, MDY, and slash dates without ID pollution."""
    from case_intelligence.matter_search_query import (
        decompose_query,
        default_find_hint,
        extract_canonical_dates,
        extract_canonical_ids,
        extract_canonical_times,
        fts_query_tokens,
        short_excerpt,
    )

    # All standard discovery representations of 2026-03-14 normalize identically without bogus IDs.
    date_samples = (
        "Date: Sat, 14 Mar 2026 09:30:00 -0500",
        "2026-03-14T16:42:00Z",
        "14-Mar-2026",
        "14-Mar-26",
        "14 March 2026",
        "14th Mar. 2026",
        "14/03/2026",
        "03-14-2026",
        "2026/03/14",
        "03/14/26",
        "March 14th, 2026",
    )
    for sample in date_samples:
        assert extract_canonical_dates(sample) == frozenset({"2026-03-14"}), sample
        assert extract_canonical_ids(sample) == frozenset(), sample

    assert extract_canonical_times("Date: Sat, 14 Mar 2026 09:30:00 -0500") == frozenset({"09:30"})
    assert extract_canonical_times("2026-03-14T16:42:00Z") == frozenset({"16:42"})

    # Calendar validation rejects impossible dates, while preserving hyphenated IDs that include a date.
    assert extract_canonical_dates("2026-02-30") == frozenset()
    assert extract_canonical_dates("02/30/2026") == frozenset()
    assert extract_canonical_ids("WIRE-2026-03-14") == frozenset({"wire-2026-03-14"})
    assert extract_canonical_dates("WIRE-2026-03-14") == frozenset()
    assert extract_canonical_dates("SYN-000001 2026-03-14 memo.txt") == frozenset({"2026-03-14"})
    assert extract_canonical_ids("SYN-000001 2026-03-14 memo.txt") == frozenset({"syn-000001"})

    # FTS tokenization masks raw date/timestamp noise and keeps canonical dt_ anchors.
    assert fts_query_tokens("March 14th, 2026") == ["dt_2026_03_14"]
    assert fts_query_tokens("2026-03-14T16:42:00Z") == ["dt_2026_03_14", "tm_16_42"]
    assert fts_query_tokens("What wire happened on 14-Mar-2026?") == ["wire", "dt_2026_03_14"]

    # Excerpt centering and find-hint resolution work across date formats.
    long_eml = (
        ("Background dispatch note. " * 22)
        + "Date: Sat, 14 Mar 2026 09:30:00 -0500 confirmed the escrow release. "
        + ("Additional routine log entry. " * 18)
    )
    excerpt = short_excerpt(long_eml, "March 14, 2026", ("2026-03-14",))
    assert "14 Mar 2026" in excerpt
    assert default_find_hint("", (), long_eml, "March 14, 2026") == "14 Mar 2026"

    long_iso = (
        ("Prefix gateway log line. " * 22)
        + "Event 2026-03-14T16:42:00Z recorded badge release. "
        + ("Suffix gateway log line. " * 18)
    )
    assert "2026-03-14T16:42:00Z" in short_excerpt(long_iso, "03/14/2026", ("2026-03-14",))

    # A query with only a date anchor (no ID or amount) must not split off a date-only subquery.
    date_only_plan = decompose_query(
        "Did the ledger record a wire transfer to Zephyr Logistics on March 14, 2026?"
    )
    assert [kind for _q, kind in date_only_plan] == ["primary"]


def test_date_precision_ranking_and_absent_entity_no_hit_gating(tmp_path) -> None:
    """Regression on cccce48: rank cross-format exact dates above wrong-day distractors and enforce honest no-hit."""
    msg = EmailMessage()
    msg["From"] = "counsel@example.test"
    msg["To"] = "reviewer@example.test"
    msg["Date"] = "Sat, 14 Mar 2026 09:30:00 -0500"
    msg["Message-ID"] = "<wire-date-01@example.test>"
    msg["Subject"] = "Wire release confirmation"
    msg.set_content("Dorian Vale confirmed the wire settlement instructions for the harbor parcel.")
    eml_bytes = msg.as_bytes()

    iso_log_bytes = (
        b"timestamp,event,note\n"
        b"2026-03-14T16:42:00Z,wire_settled,Wire transfer cleared escrow account.\n"
    )
    dmy_memo_bytes = (
        b"Closing memo dated 14-Mar-2026: wire transfer settlement authorized.\n"
    )
    distractor_a = (
        b"Wire transfer update on March 22, 2026: routine wire transfer check and wire reconciliation.\n"
    )
    distractor_b = (
        b"Wire transfer summary on March 18, 2026: wire transfer notice and invoices posted.\n"
    )

    app = create_workbench_app(
        tmp_path / "runtime",
        auth_mode="test",
        storage_policy=StoragePolicy(reserve_bytes=0),
        malware_scanner=CleanScanner(),
        malware_scan_mode="extended",
    )
    with TestClient(app) as client:
        slug = _matter(client, "Synthetic Cross-Format Date Review")
        upload_resp = client.post(
            f"/matters/{slug}/uploads",
            files=[
                ("files", ("wire_notice.eml", eml_bytes, "message/rfc822")),
                ("files", ("gateway_events.csv", iso_log_bytes, "text/csv")),
                ("files", ("closing_memo.txt", dmy_memo_bytes, "text/plain")),
                ("files", ("march22_wire.txt", distractor_a, "text/plain")),
                ("files", ("march18_wire.txt", distractor_b, "text/plain")),
            ],
        )
        assert upload_resp.status_code == 200

        # 1. Cross-format exact date hits outrank wrong-day distractors with equal topic words.
        hit_resp = client.get(
            f"/matters/{slug}/search",
            params={"q": "What wire occurred on March 14, 2026?"},
            headers={"Accept": "application/json"},
        )
        assert hit_resp.status_code == 200
        hit_data = hit_resp.json()
        assert hit_data["outcome"] == "leads_found"
        top_three_names = [lead["source_name"] for lead in hit_data["leads"][:3]]
        assert set(top_three_names) == {"wire_notice.eml", "gateway_events.csv", "closing_memo.txt"}
        for lead in hit_data["leads"][:3]:
            assert "exact_date" in lead["matched_signals"]

        # 2. Existing date + absent entity must return honest no-hit instead of spawning date-only matches.
        absent_entity_resp = client.get(
            f"/matters/{slug}/search",
            params={"q": "Did the ledger record a wire transfer to Zephyr Logistics on March 14, 2026?"},
            headers={"Accept": "application/json"},
        )
        assert absent_entity_resp.status_code == 200
        absent_entity = absent_entity_resp.json()
        assert absent_entity["outcome"] == "no_hits_in_searched_material"
        assert absent_entity["leads"] == []

        # 3. Comparative query with absent entities must not bypass primary's no-hit via entity_focus.
        compare_absent_resp = client.get(
            f"/matters/{slug}/search",
            params={"q": "Compare the records for Zephyr Logistics and Mirage Holdings on March 14, 2026"},
            headers={"Accept": "application/json"},
        )
        assert compare_absent_resp.status_code == 200
        compare_absent = compare_absent_resp.json()
        assert compare_absent["outcome"] == "no_hits_in_searched_material"
        assert compare_absent["leads"] == []

        # 4. Absent date + generic record noun only must return honest no-hit.
        absent_date_generic_resp = client.get(
            f"/matters/{slug}/search",
            params={"q": "invoices from March 31, 2026"},
            headers={"Accept": "application/json"},
        )
        assert absent_date_generic_resp.status_code == 200
        absent_date_generic = absent_date_generic_resp.json()
        assert absent_date_generic["outcome"] == "no_hits_in_searched_material"
        assert absent_date_generic["leads"] == []

        # 5. Real entity + absent date still returns leads so the reviewer sees the date discrepancy.
        discrepancy_resp = client.get(
            f"/matters/{slug}/search",
            params={"q": "What did Dorian Vale wire on March 31, 2026?"},
            headers={"Accept": "application/json"},
        )
        assert discrepancy_resp.status_code == 200
        discrepancy = discrepancy_resp.json()
        assert discrepancy["outcome"] == "leads_found"
        assert discrepancy["leads"][0]["source_name"] == "wire_notice.eml"

