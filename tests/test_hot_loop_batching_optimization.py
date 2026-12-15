"""Synthetic regressions for Slice 3 SQL batching and ASCII hot-loop optimizations."""
from __future__ import annotations

from contextlib import closing
import hashlib

import pytest

from case_intelligence.entity_repository import EntityRepository
from case_intelligence.exact_search import tokenize_text
from case_intelligence.intake_receipts import IntakeReceipts
from case_intelligence.store_records import WorkspaceProblem
from case_intelligence.workspace_store import WorkspaceStore


def test_tokenize_text_large_ascii_matches_expected_tokens_and_invokes_budget():
    chunk = "Harborline-Advisory don't transfer 185000 USD on dock-5. "
    large_ascii = chunk * 400  # > 20 KB ASCII
    checks = 0

    def budget():
        nonlocal checks
        checks += 1

    tokens_with_budget = tokenize_text(large_ascii, budget_check=budget)
    tokens_no_budget = tokenize_text(large_ascii)
    assert tokens_with_budget == tokens_no_budget
    assert len(tokens_with_budget) == 7 * 400
    assert tokens_with_budget[:7] == ("harborline-advisory", "don't", "transfer", "185000", "usd", "on", "dock-5")
    assert checks >= 3


def test_entity_repository_snippet_ascii_and_unicode_parity():
    excerpt = "On Tuesday Harborline Advisory LLC transferred $185,000 to Northwind Logistics."
    before, match, after = EntityRepository.snippet(excerpt, "harborline advisory", radius=20)
    assert match == "Harborline Advisory"
    assert before.endswith("Tuesday ")
    assert after.startswith(" LLC transferred")

    # Non-ASCII expanding casefold (ß -> ss) still maps back accurately.
    u_excerpt = "Witness noted Straße 14 near the harbor dock."
    u_before, u_match, u_after = EntityRepository.snippet(u_excerpt, "STRASSE", radius=12)
    assert u_match == "Straße"
    assert "noted " in u_before
    assert " 14" in u_after


def test_intake_receipts_batched_append_handles_replay_and_conflict(tmp_path):
    with closing(WorkspaceStore(tmp_path / "workbench.sqlite")) as store:
        actor = store.upsert_principal("preview", "synthetic-reviewer", "Reviewer", "reviewer")
        matter = store.create_matter("Synthetic Receipt Batch", "", actor.principal_id)
        receipts = IntakeReceipts(store)
        files = [
            {"name": f"doc_{i:03d}.txt", "relative_path": f"batch/doc_{i:03d}.txt", "size": 128 + i, "media_type": "text/plain"}
            for i in range(40)
        ]
        reviewed_states = ["valid"] * len(files)
        selection_key = "a" * 32
        fingerprint = hashlib.sha256(b"synthetic-selection-40").hexdigest()
        created = receipts.create(
            matter.matter_id,
            actor.principal_id,
            selection_key=selection_key,
            selection_fingerprint=fingerprint,
            selected_count=len(files),
            eligible_indexes=list(range(len(files))),
            collection_name="Synthetic Batch",
        )
        receipt_id = created["receipt_id"]

        # First append inserts all 40 items.
        receipts.append(
            matter.matter_id,
            actor.principal_id,
            receipt_id,
            start=0,
            files=files,
            reviewed_states=reviewed_states,
            document_limit=10_000_000,
            media_limit=10_000_000,
            malware_scan_mode="disabled",
            scanner_ready=True,
        )
        # Identical replay succeeds idempotently using the batched range lookup.
        receipts.append(
            matter.matter_id,
            actor.principal_id,
            receipt_id,
            start=0,
            files=files,
            reviewed_states=reviewed_states,
            document_limit=10_000_000,
            media_limit=10_000_000,
            malware_scan_mode="disabled",
            scanner_ready=True,
        )
        # Mutating an already recorded entry in the batch must fail closed.
        mutated = list(files)
        mutated[17] = {**files[17], "size": 999_999}
        with pytest.raises(WorkspaceProblem, match="saved selection entry changed"):
            receipts.append(
                matter.matter_id,
                actor.principal_id,
                receipt_id,
                start=0,
                files=mutated,
                reviewed_states=reviewed_states,
                document_limit=10_000_000,
                media_limit=10_000_000,
                malware_scan_mode="disabled",
                scanner_ready=True,
            )


def test_production_repository_batched_append_replay_conflict_and_sparse_budget(tmp_path):
    from case_intelligence.modules import ModuleDatabase
    from case_intelligence.modules.discovery_review.production.repository import (
        ProductionConflict,
        ProductionRepository,
        SourceIdentity,
    )
    from case_intelligence.modules.discovery_review.stored_index.models import Budget
    from case_intelligence.source_load_files import RecordEvent

    with closing(WorkspaceStore(tmp_path / "workbench.sqlite")) as store:
        actor = store.upsert_principal("preview", "synthetic-reviewer", "Reviewer", "reviewer")
        matter = store.create_matter("Synthetic Production Batch", "", actor.principal_id)
        repo = ProductionRepository(ModuleDatabase(store.connection, store._lock))
        source = SourceIdentity(
            document_id="doc-prod-001",
            version_id="ver-001",
            digest="a" * 64,
            name="prod.dat",
            relative_path="prod/prod.dat",
            source_format="dat",
            root_key="root-001",
        )
        attempt_id = repo.begin_attempt(
            matter.matter_id,
            source,
            parser_revision="rev-1",
            definition_digest="b" * 64,
            target=f"generated-target:{matter.matter_id}",
        )
        headers = ("BATES", "TEXT")

        def make_event(ordinal: int, text: str | None = None) -> RecordEvent:
            return RecordEvent(
                "accepted",
                "document",
                "dat",
                ordinal,
                ordinal + 1,
                headers,
                (f"HARB-{ordinal:06d}", text or f"Synthetic payload {ordinal}"),
            )

        # Seed 300 rows in two valid batches (<= 256 per batch).
        assert repo.append_events(matter.matter_id, attempt_id, [make_event(i) for i in range(1, 201)]) == 200
        assert repo.append_events(matter.matter_id, attempt_id, [make_event(i) for i in range(201, 301)]) == 100

        # Intra-batch duplicate replay inserts once; intra-batch conflicting duplicate rolls back atomically.
        assert repo.append_events(matter.matter_id, attempt_id, [make_event(301), make_event(301)]) == 1
        with pytest.raises(ProductionConflict):
            repo.append_events(
                matter.matter_id,
                attempt_id,
                [make_event(302), make_event(302, "Conflicting synthetic payload")],
            )
        assert repo.attempt(matter.matter_id, attempt_id)["counts"]["accepted"] == 301

        # Cross-batch sparse replay [ordinal=1, ordinal=300] must stay strictly within Budget(256, 240).
        budget = Budget(256, 240)
        with repo.counted(budget):
            assert repo.append_events(matter.matter_id, attempt_id, [make_event(1), make_event(300)]) == 0
        assert budget.work < 20

        # Mutating an existing ordinal on replay must fail closed.
        with pytest.raises(ProductionConflict):
            repo.append_events(matter.matter_id, attempt_id, [make_event(300, "Tampered replay")])

