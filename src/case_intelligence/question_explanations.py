"""Inspect synthetic candidate decisions without giving recorded output model authority."""

from __future__ import annotations

from case_intelligence.legacy_names import (
    LEGACY_STEM,
)

import hashlib
import json
from collections import deque
from pathlib import Path

from .question_grounding import QuestionDraftReceipt
from .question_draft_evaluation import explain_candidates as explain_candidates, evaluate, execution_metadata, load_cases


def replay_receipt(path, cases_path, *, explain=False):
    """Replay raw synthetic batches only; never inherit historic scores or model identity.

    This narrow input format deliberately excludes receipt outcomes, judge results,
    calls, model/runtime metadata and model-declared acceptance decisions.
    """
    from .generation import GroundedGenerationService
    from .question_drafting import MAX_TOPIC_CHARS

    encoded = Path(path).read_bytes()
    if len(encoded) > 1_000_000:
        raise ValueError('Recorded output must be at most 1 MB.')
    recorded = json.loads(encoded)
    if (not isinstance(recorded, dict) or set(recorded) != {'format', 'synthetic_only', 'cases'}
            or recorded['format'] != f"{LEGACY_STEM}-question-replay-v1" or recorded['synthetic_only'] is not True
            or not isinstance(recorded['cases'], list) or not 1 <= len(recorded['cases']) <= 100):
        raise ValueError('Not a synthetic question replay.')
    data, fingerprint = load_cases(cases_path)
    by_id = {case['id']: case for case in data['cases']}
    selected, replies, seen = [], {}, set()
    for row in recorded['cases']:
        if (not isinstance(row, dict) or set(row) != {'id', 'attempts'} or not isinstance(row['id'], str)
                or row['id'] not in by_id or row['id'] in seen or not isinstance(row['attempts'], list)
                or not 1 <= len(row['attempts']) <= 3):
            raise ValueError('Replay needs unique known case IDs and one to three raw attempts.')
        case = by_id[row['id']]
        seen.add(row['id'])
        selected.append(case)
        passages = tuple((p['id'], p['source_name'], p['location'], p['excerpt']) for p in case['passages'])
        topic = ' '.join((case['topic'] or '').split())[:MAX_TOPIC_CHARS]
        key = case['purpose'], topic, passages
        replies.setdefault(key, deque()).append(row['attempts'])

    class RecordedClient:
        available = True

        def draft_questions(self, *, purpose, topic, evidence):
            passages = tuple((p.evidence_id, p.source_name, p.location, p.excerpt) for p in evidence)
            return QuestionDraftReceipt(replies[purpose, topic, passages].popleft(), profile={}, calls=[])

    result = evaluate(GroundedGenerationService(RecordedClient()), {'cases': selected}, explain=explain)
    passed = result.pop('passed')
    return dict(result, format=f"{LEGACY_STEM}-question-replay-result-v1", synthetic_only=True, replay_only=True,
                  model_gate='not_run', model_judge_executed=False, execution=execution_metadata(),
                  source_set_fingerprint=fingerprint, recorded_output_sha256=hashlib.sha256(encoded).hexdigest(),
                  limitation='Offline deterministic replay only. No model inference or model judge ran; '
                             'a fresh real-model evaluation is still required.',
                  deterministic_checks_passed=passed)
