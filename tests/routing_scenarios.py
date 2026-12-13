"""Controlled routing, grounded answers and proposed questions with a conflicting account."""

import io

ACTOR = "development-taylor-morgan"

SOURCE_NAME = "Synthetic dock journey — North Annex receiving notes with a long recognizable filename.txt"
SOURCE_TEXT = "The blue crate arrived at the North Annex on 2026-03-05 at 09:15, signed for by Alex Example."


def blue_crate(bench):
    matter = bench.create_matter("Synthetic dock review", "Invented records for dock acceptance", ACTOR)
    store = bench.source_store(matter)
    document, _ = store.store_stream(SOURCE_NAME, "text/plain", io.BytesIO(SOURCE_TEXT.encode()))
    return f"/matters/{matter.slug}", f"/matters/{matter.slug}/sources/{store.action_token(document)}"


def seed_answer(bench, prefix, document=None):
    """Add a synthetic verified answer whose one claim cites the journey source (or the one given)."""
    matter = bench.workspace.get_matter(prefix.rsplit("/", 1)[1], ACTOR)
    document = document or next(iter(bench.source_store(matter).documents.values()))
    bench._sync_source_catalog(matter, (document,))
    citation = bench._citation(matter, bench._candidate(matter, document, document.parsed_units()[0], 1))
    conversation = bench.workspace.get_conversation(matter.matter_id)
    bench.workspace.append_message(
        matter.matter_id,
        conversation.conversation_id,
        "assistant",
        "Synthetic answer",
        {
            "kind": "generated",
            "claims": [
                {
                    "text": "Alex Example signed for the blue crate.",
                    "citations": [bench._saved_answer_citation_payload(citation)],
                }
            ],
        },
    )


class SyntheticDrafts:
    """A deterministic drafting client for the journey; it drafts fixed questions from the passage it is given."""

    available = True

    def draft_questions(self, *, purpose, topic, evidence):
        first = evidence[0].evidence_id
        return {
            "questions": [
                {
                    "text": "Who else was at the North Annex when the blue crate arrived on 2026-03-05?",
                    "evidence_ids": [first],
                },
                {
                    "text": "How did Alex Example confirm what was in the blue crate before signing?",
                    "evidence_ids": [first],
                },
                {"text": 'Why does the record say "it was already open"?', "evidence_ids": [first]},
                # Grounded only in the second answer's passage; the check drops it for the first.
                {
                    "text": "Who saw Morgan Example sign the second log on 2026-04-01?",
                    "evidence_ids": [first],
                },
            ]
        }


LEDGER_NAME = "Synthetic arrival ledger.txt"
LEDGER_TEXT = "The amber bicycle arrived at noon."
EXACT = '"amber bicycle"'
QUESTION = "When did the amber bicycle arrive?"
UNSUPPORTED_QUESTION = "Why did the amber bicycle arrive at noon?"
EVERY_SOURCE = "Find every record about the amber bicycle."


class SyntheticAnswerGenerator:
    available = True

    def __init__(self):
        self.calls = 0

    def generate(self, *, question, evidence, **kwargs):
        self.calls += 1
        if question == UNSUPPORTED_QUESTION:
            return {
                "answerable": False,
                "claims": [],
                "limitation": None,
                "missing_information": "The synthetic arrival record gives no reason.",
            }
        return {
            "answerable": bool(evidence),
            "claims": [{"text": item.excerpt, "evidence_ids": [item.evidence_id]} for item in evidence[:1]],
            "limitation": None,
            "missing_information": "",
        }


def arrival(bench):
    matter = bench.create_matter("Synthetic shared entry", "Invented browser acceptance records", ACTOR)
    empty = bench.create_matter("Synthetic empty shared entry", "Invented empty matter", ACTOR)
    document, _ = bench.source_store(matter).store_stream(
        LEDGER_NAME, "text/plain", io.BytesIO(LEDGER_TEXT.encode())
    )
    bench._sync_source_catalog(matter, [document])
    return matter, empty, document
