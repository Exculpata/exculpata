"""Synthetic mixed work queues, scope boundaries and long saved histories."""

from case_intelligence.intake_receipts import IntakeReceipts
from case_intelligence.pilot_uploads import TEXT_LINES_PER_CHUNK
import io

ACTOR = "development-taylor-morgan"

SOURCES = (
    (
        "North/first.txt",
        "Alex Example met Jordan Sample on 2024-05-06. Amber Cooperative opened.\nAlex Example returned on 2024-05-06.",
    ),
    ("North/nested/second.txt", "Alex Example met Riley Placeholder on 2024-05-07."),
    ("Root record.txt", "Jordan Sample returned on 2024-05-06."),
)


def seed_waiting(bench, release, entered):
    matter = bench.create_matter("Synthetic discovery briefing", "Invented source-linked summary", ACTOR)
    original_index = bench.ingestion.index_document

    def controlled_index(current_matter, document):
        entered.set()
        if not release.wait(60):
            raise RuntimeError("Synthetic processing hold timed out")
        return original_index(current_matter, document)

    bench.ingestion.index_document = controlled_index
    store = bench.source_store(matter)
    for path, text in SOURCES:
        document, _ = store.store_stream(
            path.rsplit("/", 1)[-1],
            "text/plain",
            io.BytesIO(text.encode()),
            relative_path=path,
            defer_processing=True,
        )
        bench._sync_source_catalog(matter, [document])
        bench.workspace.queue_upload(matter.matter_id, document.document_id)
    receipts = IntakeReceipts(bench.workspace)
    receipt = receipts.create(
        matter.matter_id,
        ACTOR,
        selection_key="a" * 32,
        selection_fingerprint="b" * 64,
        selected_count=1,
        eligible_indexes=[],
        collection_name="Synthetic unsupported selection",
    )
    receipts.append(
        matter.matter_id,
        ACTOR,
        receipt["receipt_id"],
        start=0,
        files=[
            dict(
                name="opaque.bin",
                relative_path="Unsupported/opaque.bin",
                size=25,
                media_type="application/octet-stream",
            )
        ],
        reviewed_states=["unsupported"],
        document_limit=1024,
        media_limit=2048,
        malware_scan_mode="off",
        scanner_ready=True,
    )
    receipts.seal(matter.matter_id, ACTOR, receipt["receipt_id"])
    bench.ingestion.notify()
    return matter


def work_counts(bench, matter):
    with bench.workspace._lock:
        connection = bench.workspace.connection
        return (
            connection.execute(
                "SELECT COUNT(*) FROM workbench_message m JOIN workbench_conversation c "
                "ON c.conversation_id=m.conversation_id WHERE c.matter_id=? AND m.role='user'",
                (matter.matter_id,),
            ).fetchone()[0],
            connection.execute(
                "SELECT COUNT(*) FROM workbench_answer_job WHERE matter_id=?", (matter.matter_id,)
            ).fetchone()[0],
            connection.execute(
                "SELECT COUNT(*) FROM workbench_research_job WHERE matter_id=?", (matter.matter_id,)
            ).fetchone()[0],
        )


def mixed_jobs(bench):
    # Keep queued synthetic jobs stable; no model or external service runs.
    assert bench.research is not None
    bench.research.close()
    assert bench.answers is not None
    bench.answers.close()
    for number in range(6):
        matter = bench.create_matter(f"Synthetic activity matter {number}", "Generated modal checks", ACTOR)
        for job in range(3):
            bench.workspace.queue_research_job(
                matter.matter_id,
                ACTOR,
                "Synthetic review question",
                f"Generated review {number}-{job}",
                f"research-request-{number * 3 + job:032x}",
            )
    conversation = bench.workspace.get_conversation(matter.matter_id)
    for number in range(3):
        job, _ = bench.workspace.queue_answer_job(
            matter.matter_id,
            conversation.conversation_id,
            ACTOR,
            "Generated duplicate-destination question",
            f"answer-request-{number:032x}",
        )
        claimed = bench.workspace.claim_answer_job("synthetic-activity-worker")
        assert claimed.job_id == job.job_id
        bench.workspace.fail_answer_job(job.job_id, f"Generated failure {number}")
    return matter


SOURCE_NAME = (
    "Synthetic source — North Annex receiving notes with a deliberately long recognizable filename.txt"
)
SOURCE_TEXT = "The blue crate arrived at the North Annex at 09:15."


def long_history(bench):
    for index in range(36):
        bench.create_matter(f"Synthetic workspace {index:02}", "Invented layout acceptance", ACTOR)
    matter = bench.create_matter("Synthetic long review", "Invented records for layout acceptance", ACTOR)
    document, _ = bench.source_store(matter).store_stream(
        SOURCE_NAME,
        "text/plain",
        io.BytesIO(
            (SOURCE_TEXT + "\n" * TEXT_LINES_PER_CHUNK + "A second entry was signed at 11:20.").encode()
        ),
    )
    bench.source_store(matter).store_stream(
        "Synthetic gate log.txt", "text/plain", io.BytesIO(SOURCE_TEXT.replace("09:15", "10:15").encode())
    )
    for index in range(32):
        bench.workspace.create_notebook_item(
            matter.matter_id,
            ACTOR,
            item_type="note",
            status="needs_review",
            title=f"Synthetic observation {index:02}",
            body="The invented reviewer is checking the blue crate against the source record. " * 18,
        )
    for index in range(28):
        conversation = bench.workspace.create_conversation(
            matter.matter_id, f"Synthetic conversation {index:02}", actor_id=ACTOR
        )
    for index in range(16):
        bench.workspace.append_message(
            matter.matter_id,
            conversation.conversation_id,
            "user",
            f"What does synthetic passage {index + 1} say?",
        )
        bench.workspace.append_message(
            matter.matter_id,
            conversation.conversation_id,
            "assistant",
            "This invented response exercises a long review page. " * 6,
        )
    candidate = bench._candidate(matter, document, document.parsed_units()[0], 1)
    return f"/matters/{matter.slug}", conversation.conversation_id, bench._support_token(candidate)


ZOOM_NAME = "Synthetic source — North Annex receiving notes with a long recognizable filename.txt"


def long_notes(bench):
    matter = bench.create_matter(
        "Synthetic scaled workspace with a long case title", "Generated zoom acceptance", ACTOR
    )
    bench.source_store(matter).store_stream(ZOOM_NAME, "text/plain", io.BytesIO(SOURCE_TEXT.encode()))
    for number in range(20):
        bench.workspace.create_notebook_item(
            matter.matter_id,
            ACTOR,
            item_type="note",
            status="needs_review",
            title=f"Synthetic observation {number:02}",
            body="The invented reviewer is checking the blue crate against its original source. " * 12,
        )
    return matter


def selected_collection(bench):
    matter = bench.create_matter("Synthetic nearby details", "Invented browser acceptance records", ACTOR)
    store = bench.source_store(matter)
    for index in range(31):
        text = (
            "The depot recorded the red bicycle."
            if index == 1
            else "A red bicycle " + "neutral " * 120 + "depot."
            if index == 2
            else "A red bicycle returned to the depot."
        )
        store.store_stream(f"Synthetic record {index:02}.txt", "text/plain", io.BytesIO(text.encode()))
    collection = bench.workspace.create_source_collection(
        matter.matter_id, "Synthetic selected collection", "upload", ACTOR
    )
    bench._sync_source_catalog(matter, list(store.documents.values()))
    bench.workspace.reconcile_source_organizations(
        matter.matter_id,
        tuple((item.document_id, "upload", item.display_name) for item in store.documents.values()),
    )
    bench.workspace.move_sources_to_collection(
        matter.matter_id, list(store.documents), collection.collection_id, ACTOR
    )
    return matter, store, collection


def paged_library(bench):
    matter = bench.create_matter('Synthetic theme acceptance', 'Generated readability fixtures', ACTOR)
    store, documents = bench.source_store(matter), []
    for index in range(26):
        document, _ = store.store_stream(f'synthetic-ledger-{index:02}.txt', 'text/plain',
            io.BytesIO(f'Synthetic amber bicycle ledger {index}.'.encode()))
        documents.append(document)
    bench._sync_source_catalog(matter, documents)
    collection = bench.workspace.create_source_collection(matter.matter_id, 'Synthetic collection',
        'upload', ACTOR)
    bench.workspace.register_source_organizations(matter.matter_id, collection.collection_id,
        tuple((d.document_id, d.display_name) for d in documents), ACTOR)
    return matter, collection
