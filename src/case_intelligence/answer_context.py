"""Frozen optional orientation and exact direct support for focused answers only.

All repository operations use the caller's source guard and control transaction.
No selection is consulted again when executing an accepted job.
"""

from case_intelligence.legacy_names import (
    LEGACY_STEM,
)

from .matter_context_repository import serialized
from .store_records import WorkspaceProblem
from .answer_context_repository import (
    MAX_ATTEMPTS as MAX_ATTEMPTS, AnswerContextRepository as AnswerContextRepository,
)


FORMAT = f"{LEGACY_STEM}-answer-context-v1"
MAX_SNAPSHOT_BYTES = 512 * 1024
def freeze(service, matter_id, actor_id, revision, scope_ids, source_set_id):
    selection = service.repository.selection(matter_id, actor_id)
    if type(revision) is not int or revision != selection['revision']:
        raise WorkspaceProblem('Saved context changed. Review Selected context and submit again.')
    if not selection['entries']:
        raise WorkspaceProblem('Saved context is empty. Select records or turn saved context off.')
    rows = []
    budget = service.budget()
    for entry in selection['entries']:
        row = service._row(matter_id, actor_id, entry, budget)
        if row['state'] != 'Unchanged':
            raise WorkspaceProblem('Saved context changed or is missing. Review, reconcile or remove it in Selected context.')
        current = row['current']
        if any(not ref['available'] for ref in current['references']):
            raise WorkspaceProblem('A selected source is stale or unavailable. Repair or remove the affected context before submitting.')
        if scope_ids is not None and any(ref['document_id'] not in scope_ids for ref in current['references']):
            raise WorkspaceProblem('Selected context has out-of-scope sources. Remove that context or deliberately change the question source scope.')
        rows.append(dict(entry=entry, **current))
    result = dict(format=FORMAT, actor_id=actor_id, matter_id=matter_id,
                  selection_revision=revision, submitted_at=service.repository.now(),
                  source_set_id=source_set_id, source_ids=sorted(scope_ids) if scope_ids is not None else None,
                  records=rows)
    if len(serialized(result).encode()) > MAX_SNAPSHOT_BYTES:
        raise WorkspaceProblem('Complete selected context is too large. Reduce the selection and submit again.')
    # This is an upper bound, independent of the later whole-request token budget.
    orientation(result)
    return result


def orientation(snapshot, evidence=None):
    from .evidence_contracts import MAX_WORKING_CONTEXT_CHARS
    # Reference text appears ONLY in the separately verified evidence packet.
    def account(ref):
        result = {key: ref[key] for key in ('stance', 'attributed_to') if key in ref}
        if evidence is not None:
            matches = [f'S{i}' for i, citation in enumerate(evidence, 1)
                       if all(getattr(citation, key) == ref[key] for key in
                              ('document_id', 'source_version_id', 'chunk_id', 'location',
                               'excerpt_digest', 'support_token'))]
            if len(matches) != 1:
                raise WorkspaceProblem('A selected account has no unique admitted original. Repair the selected context before submitting.')
            result['evidence_id'] = matches[0]
        return result
    records = [dict(kind=row['entry']['kind'], object_id=row['entry']['object_id'],
                    record=row['record'], roles=row['roles'],
                    accounts=[account(ref) for ref in row['references']]) for row in snapshot['records']]
    value = serialized(dict(format=FORMAT, records=records))
    if len(value) > MAX_WORKING_CONTEXT_CHARS:
        raise WorkspaceProblem('Whole selected records exceed the context ceiling. Remove records; no partial record was supplied.')
    return value


def references(snapshot):
    return [ref for row in snapshot['records'] for ref in row['references']]


def admit(snapshot, retrieved, resolve, excluded_kinds):
    """Required originals together, then complete retrieved passages within ceilings."""
    from .evidence_contracts import MAX_EVIDENCE_ITEMS, MAX_EVIDENCE_CHARS, MAX_EVIDENCE_ITEM_CHARS
    def identity(citation):
        return tuple(getattr(citation, key) for key in (
            'matter_id', 'document_id', 'source_version_id', 'chunk_id', 'location',
            'excerpt_digest', 'evidence_kind', 'support_token'))
    # Reject an impossible whole group from frozen metadata before resolving
    # potentially large originals. Duplicate exact references can share a slot.
    unique_refs = {}
    for ref in references(snapshot):
        key = tuple(ref[key] for key in ('document_id', 'source_version_id', 'chunk_id',
                                         'location', 'unit_number', 'excerpt_digest', 'support_token'))
        unique_refs.setdefault(key, ref)
        if len(unique_refs) > MAX_EVIDENCE_ITEMS:
            raise WorkspaceProblem('A complete selected support group exceeds the evidence budget. Reduce selected context; no one-sided group was supplied.')
    required = []
    seen = set()
    for ref in unique_refs.values():
        citation = resolve(ref)
        if citation is None or citation.evidence_kind in excluded_kinds:
            raise WorkspaceProblem('A complete selected support group is unavailable for this question. Repair/remove the affected context or change the question scope.')
        key = identity(citation)
        if key not in seen:
            required.append(citation)
            seen.add(key)
    if (len(required) > MAX_EVIDENCE_ITEMS or
        any(len(c.excerpt) > MAX_EVIDENCE_ITEM_CHARS for c in required) or
        sum(len(c.excerpt) for c in required) > MAX_EVIDENCE_CHARS):
        raise WorkspaceProblem('A complete selected support group exceeds the evidence budget. Reduce selected context; no one-sided group was supplied.')
    admitted = list(required)
    routes = {identity(c): ['selected_support'] for c in required}
    omitted = []
    for citation in retrieved:
        key = identity(citation)
        if key in seen:
            if 'retrieval' not in routes[key]:
                routes[key].append('retrieval')
            continue
        reason = ('evidence_kind' if citation.evidence_kind in excluded_kinds else
                  'whole_passage_character_limit' if len(citation.excerpt) > MAX_EVIDENCE_ITEM_CHARS else
                  'evidence_budget' if len(admitted) >= MAX_EVIDENCE_ITEMS or
                  sum(len(c.excerpt) for c in admitted) + len(citation.excerpt) > MAX_EVIDENCE_CHARS else '')
        if reason:
            omitted.append(dict(document_id=citation.document_id, source_version_id=citation.source_version_id,
                                location=citation.location, reason=reason))
        else:
            admitted.append(citation)
            routes[key] = ['retrieval']
            seen.add(key)
    return admitted, [dict(evidence_id=f'S{i}', routes=routes[identity(c)])
                      for i, c in enumerate(admitted, 1)], omitted
