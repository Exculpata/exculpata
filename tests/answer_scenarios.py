"""Durable synthetic mixed-evidence matters for API, report, and browser integration."""
import hashlib
import io
import json
import os
import time
import wave

from fastapi.testclient import TestClient
from case_intelligence.workbench import create_workbench_app
from tests.test_matter_media_workflow import ImmediateMediaProcessor

ACTOR = "development-taylor-morgan"
INSPECTION = (
    "During a training exercise, Pump Cedar showed an 18 psi reading while a "
    "reference gauge showed 12 psi. The operator paused the exercise. "
    "The reason for the difference was not yet established."
)
RECOLLECTION = (
    "I saw the operator stop the exercise after comparing two readings. "
    "I did not watch the sensor replacement or any later measurement."
)
QUESTION = "What can we establish about the discrepancy, what happened afterward, and what remains unverified?"


def synthetic_pcm():
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\x00\x00" * 8000 * 3)
    return output.getvalue()


class CedarProcessor(ImmediateMediaProcessor):
    def __init__(self, recollection=RECOLLECTION):
        super().__init__()
        self.recollection = recollection

    def transcript(self, owner, external_job_id):
        result = super().transcript(owner, external_job_id)
        segment = {**result["segments"][0], "start": 0.5, "end": 2.5,
                   "text": self.recollection, "model_text": self.recollection}
        return {**result, "segments": [segment]}


def await_sources(client, matter, count, *, timeout):
    bench = client.app.state.workbench
    store = bench.source_store(matter)
    deadline = time.monotonic() + timeout
    continued_inspections = set()
    while time.monotonic() < deadline:
        documents = tuple(store.documents.values())
        for document in documents:
            if document.media_type == "audio/wav" and document.state == "needs_review":
                job = bench.workspace.media_job(matter.matter_id, document.document_id, document.version_id)
                inspection_id = job.preflight.get("inspection_id") if job else None
                if (job and job.state == "cancelled" and inspection_id
                        and inspection_id not in continued_inspections):
                    # The silent PCM carrier deliberately needs the supported
                    # human decision once its durable inspection is held.
                    # The source can still say needs_review after requeue.
                    response = client.post(f"/matters/{matter.slug}/sources/{store.action_token(document)}/recording-check",
                        data={"action": "continue", "inspection_id": inspection_id}, follow_redirects=False)
                    assert response.status_code == 303, response.text
                    continued_inspections.add(inspection_id)
        readiness = bench.workspace.matter_readiness(matter.matter_id)
        if (len(documents) == count and all(document.state == "ready" for document in documents)
                and readiness.can_query and readiness.searchable_count == count):
            break
        time.sleep(.01)
    assert (len(documents) == count and all(document.state == "ready" for document in documents)
            and readiness.can_query and readiness.searchable_count == count), (
        [(d.display_name, d.state, d.message) for d in documents], readiness,
    )
    return documents


MARKUP = '<script>window.syntheticInjection=true</script> & <img src=x onerror=alert(1)>'
STATEMENTS = (
    'The synthetic Cedar gauge recorded 18 psi.',
    'The synthetic Birch reference gauge recorded 12 psi.',
    'The synthetic Elm observer paused the exercise.',
    'The synthetic Pine note says the cause remains unresolved.',
)
METADATA_NAME = 'Generated historical\x1a\x1b source.txt'
METADATA_LOCATION = 'Synthetic\x7f historical location'
PRESENTED_METADATA_NAME = 'Generated historical   source.txt'
PRESENTED_METADATA_LOCATION = 'Synthetic  historical location'
NAMES = ('Generated Cedar reading.txt', 'Generated Birch reference.txt',
         'Generated Elm observation.txt', 'Generated Pine limitation.txt')
CONTROL_TEXT = 'Synthetic separators: left\x1amiddle\x1bright\x7f end; café e\u0301 a\u200db.\n'
PRESENTED_CONTROL_TEXT = 'Synthetic separators: left middle right  end; café e\u0301 a\u200db.\n'
PREFIX = STATEMENTS[0] + ' ' + MARKUP + '\n' + CONTROL_TEXT
PADDING = ('Synthetic retained context line. ' * 22 + '\n') * 14
LONG_SOURCE = (PREFIX + PADDING)[:5_999] + '😀' + PADDING
SOURCES = (LONG_SOURCE,
           STATEMENTS[1], STATEMENTS[2], STATEMENTS[3])


class SyntheticAnswerClient:
    available = True

    def generate(self, *, evidence, **kwargs):
        if evidence and all(item.evidence_kind == 'transcript' for item in evidence):
            return dict(answerable=True, claims=[dict(
                text='The machine transcript appears to say that ' + RECOLLECTION.split('. ', 1)[0] + '.',
                evidence_ids=[evidence[0].evidence_id])], limitation=None, missing_information='')
        by_name = {item.source_name: item.evidence_id for item in evidence}
        return dict(answerable=True,
            claims=[dict(text=' '.join(STATEMENTS[:3]), evidence_ids=[by_name[name] for name in NAMES[:3]])],
            limitation=dict(text=STATEMENTS[3], evidence_ids=[by_name[NAMES[3]]]), missing_information='')


def app_at(runtime):
    return create_workbench_app(runtime, generator=SyntheticAnswerClient(), auth_mode='test',
        media_processor=CedarProcessor(), media_poll_seconds=.01)


def seed(runtime):
    with TestClient(app_at(runtime)) as client:
        bench = client.app.state.workbench
        bench.answers.close()
        bench.research.close()
        bench.full_review.close()
        matter = bench.create_matter('Generated cited context comparison', 'Synthetic browser fixture', ACTOR)
        store = bench.source_store(matter)
        documents = tuple(store.store_stream(name, 'text/plain', io.BytesIO(text.encode()))[0]
                          for name, text in zip(NAMES, SOURCES, strict=True))
        bench._sync_source_catalog(matter, documents)
        citations = tuple(bench._citation(matter, bench._candidate(matter, document,
            document.parsed_units()[0], 1)) for document in documents)
        assert len(citations[0].excerpt) > 6_000
        exact_digest = hashlib.sha256(citations[0].excerpt.encode('utf-8')).hexdigest()
        assert citations[0].excerpt_digest == exact_digest
        assert store.source_path(documents[0].document_id).read_bytes() == SOURCES[0].encode('utf-8')
        bench._answer_search = lambda *args, **kwargs: citations
        conversations = []
        messages = []
        for title in ('Generated comparison first', 'Generated comparison second'):
            conversation = bench.workspace.create_conversation(matter.matter_id, title, actor_id=ACTOR)
            message = bench.ask(matter, conversation, 'Compare the Cedar, Birch and Elm exercise observations and the unresolved cause.')
            assert message.payload['kind'] == 'generated'
            assert len(message.payload['claims'][0]['citations']) == 3
            assert len(message.payload['limitation']['citations']) == 1
            assert all('excerpt' not in value for value in message.payload['claims'][0]['citations'])
            conversations.append(conversation.conversation_id)
            messages.append(message.message_id)
        document_payload = message.payload
        # An older saved citation can retain display controls even though its
        # metadata no longer matches the current source. It must stay unavailable
        # and retain its raw snapshot while the fallback displays readable text.
        metadata_payload = json.loads(json.dumps(document_payload))
        metadata_payload['claims'][0]['citations'][0].update(
            source_name=METADATA_NAME, location=METADATA_LOCATION)
        metadata_conversation = bench.workspace.create_conversation(matter.matter_id,
            'Generated historical metadata', actor_id=ACTOR)
        metadata_message = bench.workspace.append_message(matter.matter_id,
            metadata_conversation.conversation_id, 'assistant',
            'Synthetic historical citation metadata.', metadata_payload)
        response = client.post(f'/matters/{matter.slug}/uploads', files=[
            ('files', ('Generated Cedar recording.wav', synthetic_pcm(), 'audio/wav'))], follow_redirects=False)
        assert response.status_code == 303, (
            f'Generated WAV upload returned HTTP {response.status_code}; '
            f'ffprobe_ready={os.access("/usr/bin/ffprobe", os.X_OK)}; '
            f'ffmpeg_ready={os.access("/usr/bin/ffmpeg", os.X_OK)}')
        ready = await_sources(client, matter, len(SOURCES) + 1, timeout=15)
        recording, = (doc for doc in ready if doc.media_type == "audio/wav")
        transcript_citation = bench._citation(matter, bench._candidate(matter, recording,
            recording.parsed_units()[0], 1))
        assert transcript_citation.line_start == 500
        bench._answer_search = lambda *args, **kwargs: (transcript_citation,)
        transcript_conversation = bench.workspace.create_conversation(matter.matter_id,
            'Generated transcript moment comparison', actor_id=ACTOR)
        transcript_message = bench.ask(matter, transcript_conversation, 'What did the synthetic observer report?')
        assert transcript_message.payload['kind'] == 'generated'
        assert transcript_message.payload['claims'][0]['citations'][0]['evidence_kind'] == 'transcript'
        newer_message = bench.ask(matter, transcript_conversation, 'Repeat the synthetic observer account for a newer response.')
        assert newer_message.message_id != transcript_message.message_id
        return dict(slug=matter.slug, conversations=conversations, messages=messages,
                    document_id=documents[0].document_id, payload=document_payload,
                    exact_excerpt=citations[0].excerpt[:6_000], exact_digest=exact_digest,
                    metadata_path=(f'/matters/{matter.slug}/conversations/{metadata_conversation.conversation_id}'
                        f'/messages/{metadata_message.message_id}/cited-context/claim-0/0'),
                    metadata_conversation=metadata_conversation.conversation_id,
                    metadata_message=metadata_message.message_id, metadata_payload=metadata_payload,
                    transcript_conversation=transcript_conversation.conversation_id,
                    transcript_message=transcript_message.message_id, newer_message=newer_message.message_id)
