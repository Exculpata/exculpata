"""Terminal-ledger exercises for the controller, worker, export and recovery contracts."""

from dataclasses import asdict
import hashlib
from case_intelligence.generation import GenerationRejected, VerifiedReviewDecision
from case_intelligence.pilot_uploads import PilotUnit
import io

ACTOR = "development-taylor-morgan"
SUPPORT = "Synthetic dispatch record 1 states the amber crate was delivered."
COMPETING = "Synthetic dispatch record 24 states the amber crate was not delivered."
LATE = "LateMarginCanary states the amber crate was returned undelivered."
UNSUPPORTED = "A submarine transported 9999 satellites to Jupiter."
MANUAL_NOTE = "Compare both dispatch accounts with the original gate record."


def dispatch_review(bench):
    matter = bench.create_matter("Synthetic dispatch synthesis", "Browser acceptance", ACTOR)
    store = bench.source_store(matter)
    documents = []

    def source(name, texts):
        document, _ = store.store_stream(
            name, "text/plain", io.BytesIO(("Synthetic original: " + name).encode())
        )
        document.units = [
            asdict(PilotUnit(number, value, excerpt_digest=hashlib.sha256(value.encode()).hexdigest()))
            for number, value in enumerate(texts, 1)
        ]
        document.page_count = len(texts)
        document.completed_units = document.total_units = len(texts)
        store._save([document.document_id])
        documents.append(document)
        return document

    dispatch = source(
        "synthetic-dispatch.txt",
        [
            f"Synthetic dispatch record {number} states the amber crate was delivered."
            if number < 24
            else COMPETING
            for number in range(1, 25)
        ],
    )
    source("synthetic-no-finding.txt", ["Routine entry about a blue parcel."])
    source("synthetic-failed.txt", ["ClassificationFailureCanary needs direct review."])
    source("synthetic-empty.txt", [""])
    source("synthetic-unsupported.txt", ["UnsupportedFindingCanary records a routine parcel."])
    long_text = "Routine margin. " * 500 + LATE
    assert long_text.index(LATE) > 6000
    source("synthetic-late-margin.txt", [long_text])
    bench._sync_source_catalog(matter, documents)
    criterion, _ = bench.workspace.create_review_criterion(
        matter.matter_id,
        ACTOR,
        title="Amber crate dispatch",
        instructions="Find statements about delivery of the amber crate.",
    )

    def classify(**kwargs):
        text = kwargs["evidence"][0].excerpt
        if "ClassificationFailureCanary" in text:
            raise GenerationRejected("Synthetic classification failure")
        if "UnsupportedFindingCanary" in text:
            return VerifiedReviewDecision("include", UNSUPPORTED, ("S1",), True, 1)
        included = "amber crate" in text
        rationale = LATE if LATE in text else text if included else "No amber crate finding."
        return VerifiedReviewDecision(
            "include" if included else "not_identified", rationale, ("S1",) if included else (), True, 1
        )

    bench.generator.classify_source = classify
    return matter, dispatch, criterion


class SyntheticGenerator:
    available = True

    def generate(self, **kwargs):
        raise AssertionError("Synthetic browser review uses the explicit deterministic classifier.")


def bicycle_review(bench):
    matter = bench.create_matter("Synthetic all-text review", "Browser acceptance", ACTOR)
    store = bench.source_store(matter)
    document, _ = store.store_stream(
        "synthetic-ledger.txt", "text/plain", io.BytesIO(b"Synthetic source for browser acceptance.")
    )
    document.units = []
    for number in range(1, 16):
        text = (
            "The amber bicycle arrived at noon."
            if number == 15
            else "Unreadable classification example."
            if number == 4
            else f"Synthetic routine entry {number}."
        )
        document.units.append(
            asdict(PilotUnit(number, text, excerpt_digest=hashlib.sha256(text.encode()).hexdigest()))
        )
    store._write_units(document)
    bench._sync_source_catalog(matter, [document])
    criterion, _ = bench.workspace.create_review_criterion(
        matter.matter_id,
        ACTOR,
        title="Find the bicycle",
        instructions="Include references to the amber bicycle.",
    )

    def classify(**kwargs):
        text = kwargs["evidence"][0].excerpt
        if text.startswith("Unreadable"):
            raise GenerationRejected("Synthetic failed classification")
        included = "amber bicycle" in text
        return VerifiedReviewDecision(
            "include" if included else "not_identified",
            text if included else "No bicycle mentioned.",
            ("S1",) if included else (),
            True,
            1,
        )

    bench.generator.classify_source = classify
    return matter, document, criterion
