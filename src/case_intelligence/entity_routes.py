"""HTTP adapters for the manual entity service; no persistence SQL."""
import json
from urllib.parse import urlencode

from fastapi import Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .entity_repository import EntityEditConflict
from .entity_service import ENTITY_STATUSES, ENTITY_TYPES
from .store_records import WorkspaceProblem
from .review_navigation import matter_return_path


INBOX_FILTERS = ('', 'people', 'organizations', 'places', 'things', 'dates')


def install_entity_routes(app, *, service_for, discovery_for, assertions_for, authorized_matter, auth_context,
                          require_csrf, templates, base_context, audit,
                          require_response_lease, transfer_response_lease,
                          automatic_progress=None, wake_automatic=None):
    def return_path(slug, value):
        return matter_return_path(slug, value, fallback=f'/matters/{slug}')

    def inbox_place(kind, inbox_page):
        """The reviewer's place in the suggestions inbox, kept by every link and form."""
        if kind not in INBOX_FILTERS:
            kind = ''
        return dict(kind=kind, inbox_page=inbox_page) if kind or inbox_page > 1 else {}

    def render(request, slug, *, entity_id='', q='', page=1, review_page=1, candidate_page=1, support='', return_to='',
               error='', draft=None, status_code=200, kind='', inbox_page=1):
        matter = authorized_matter(request, slug)
        actor = auth_context(request).principal_id
        service = service_for(matter)
        entity = None
        mentions, history, note = [], [], None
        candidates, reconciliations = [], []
        has_more_candidates = False
        assertions, assertion_total = [], 0
        discovery = discovery_for(matter)
        runs = discovery.runs(matter.matter_id, actor, page=review_page) if not entity_id else []
        has_more_reviews = len(runs) > 20
        coverage = [discovery.coverage(matter.matter_id, actor, row['run_id'], limit=0) for row in runs[:20]]
        inbox, inbox_total, inbox_kinds = [], 0, {}
        if kind not in INBOX_FILTERS:
            kind = ''
        try:
            if not entity_id:
                # While searching, only the counts are needed (to keep guided discovery collapsed).
                inbox, inbox_total, inbox_kinds = service.inbox(matter.matter_id, actor, kind=kind, page=inbox_page,
                                                                rows=not q)
            entities, total = service.list(matter.matter_id, actor, query=q, page=page)
            if entity_id:
                entity, mentions, history, note = service.detail(matter.matter_id, actor, entity_id)
                candidates, reconciliations, has_more_candidates = service.reconciliation_detail(matter.matter_id, actor, entity_id, page=candidate_page)
                assertions, assertion_total = assertions_for(matter).list(matter.matter_id, actor, entity_id=entity_id)
        except KeyError as exc:
            raise HTTPException(404, 'Entity or matter is no longer available') from exc
        passage = None
        if support:
            try:
                with service.source_guard(), service.repository.transaction(matter.matter_id, actor):
                    passage = service.resolve_support(support)
            except (KeyError, WorkspaceProblem):
                error = error or 'This passage changed or is unavailable. Return to source review and select a current passage.'
        automatic = automatic_progress(matter) if automatic_progress is not None and not entity_id else None
        return_to = return_path(slug, return_to)
        place = inbox_place(kind, inbox_page)
        def entity_url(identifier='', target_page=1):
            path = f'/matters/{slug}/entities' + ('/' + identifier if identifier else '')
            return path + '?' + urlencode(dict(q=q, page=target_page, support=support, return_to=return_to, **place))
        def connections_return():
            # Compact return from the connections graph: no nested return_to, so it stays
            # within that route's bound while keeping the search and inbox position.
            if not entity_id:
                return ''
            carried = {key: value for key, value in dict(q=q, support=support, **place).items() if value}
            return f'/matters/{slug}/entities/{entity_id}' + ('?' + urlencode(carried) if carried else '')
        response = templates.TemplateResponse(request=request, name='workbench_entities.html', context={
            **base_context(request, matter), 'matter': matter, 'entity': entity,
            'entities': entities, 'total': total, 'page': page, 'q': q,
            'mentions': mentions, 'history': [dict(entry, snapshot=json.loads(entry['snapshot_json'])) for entry in history], 'linked_note': note,
            'assertions': assertions, 'assertion_total': assertion_total,
            'passage': passage, 'support': support, 'return_to': return_to,
            'entity_url': entity_url, 'connections_return': connections_return(),
            'entity_types': ENTITY_TYPES, 'entity_statuses': ENTITY_STATUSES,
            'coverage': coverage, 'review_page': review_page, 'has_more_reviews': has_more_reviews,
            'review_page_url': lambda value: f'/matters/{slug}/entities?' + urlencode(dict(q=q, support=support, return_to=return_to, review_page=value, **place)),
            'coverage_url': lambda value: f'/matters/{slug}/entity-discovery/{value}?' + urlencode(dict(q=q, return_to=return_to, **place)),
            'candidate_page': candidate_page, 'has_more_candidates': has_more_candidates,
            'candidate_page_url': lambda value: f'/matters/{slug}/entities/{entity_id}?' + urlencode(dict(q=q, support=support, return_to=return_to, candidate_page=value, **place)),
            'candidates': candidates, 'reconciliations': [dict(row, before=json.loads(row['before_json'])) for row in reconciliations],
            'error': error, 'draft': draft, 'show_assistant_dock': False,
            'automatic_attention': (automatic or {}).get('sources_attention', 0),
            'automatic_paused': bool((automatic or {}).get('budget_reached')),
            'inbox': inbox, 'inbox_total': inbox_total, 'inbox_kinds': inbox_kinds, 'inbox_kind': kind,
            'inbox_page': inbox_page,
            'inbox_url': lambda target_kind=kind, target_page=1: f'/matters/{slug}/entities?' + urlencode(dict(
                kind=target_kind, inbox_page=target_page, support=support, return_to=return_to)) + '#suggestions',
        }, status_code=status_code, headers={'Cache-Control': 'no-store'})
        try:
            with service.repository.transaction(matter.matter_id, actor):
                pass
        except KeyError as exc:
            raise HTTPException(404, 'Entity or matter is no longer available') from exc
        return response

    @app.get('/matters/{slug}/entities', response_class=HTMLResponse)
    @app.get('/matters/{slug}/entities/{entity_id}', response_class=HTMLResponse)
    def entities(request: Request, slug: str, entity_id: str = '',
                 q: str = Query('', max_length=200), page: int = Query(1, ge=1, le=100_000),
                 review_page: int = Query(1, ge=1, le=100_000),
                 candidate_page: int = Query(1, ge=1, le=100_000),
                 support: str = Query('', max_length=40), return_to: str = Query('', max_length=4000),
                 kind: str = Query('', max_length=24), inbox_page: int = Query(1, ge=1, le=100_000)):
        return render(request, slug, entity_id=entity_id, q=q, page=page, review_page=review_page, candidate_page=candidate_page, support=support, return_to=return_to,
                      kind=kind, inbox_page=inbox_page)

    def render_discovery(request, slug, run_id, *, page=1, source_page=1, q='', return_to='', error='',
                         kind='', inbox_page=1):
        matter = authorized_matter(request, slug)
        actor = auth_context(request).principal_id
        try:
            coverage = discovery_for(matter).coverage(matter.matter_id, actor, run_id, page=page, source_page=source_page)
        except KeyError as exc:
            raise HTTPException(404, 'Review run is no longer available') from exc
        return_to = return_path(slug, return_to)
        place = inbox_place(kind, inbox_page)
        def coverage_url(target_page=page, target_source_page=source_page):
            return f'/matters/{slug}/entity-discovery/{run_id}?' + urlencode(dict(
                page=target_page, source_page=target_source_page, q=q, return_to=return_to, **place))
        return templates.TemplateResponse(request=request, name='workbench_entity_discovery.html', context={
            **base_context(request, matter), 'matter': matter, 'coverage': coverage,
            'q': q, 'return_to': return_to, 'coverage_url': coverage_url, 'error': error,
            'inbox_kind': place.get('kind', ''), 'inbox_page': place.get('inbox_page', 1),
            'entities_url': f'/matters/{slug}/entities?' + urlencode(dict(q=q, return_to=return_to, **place)),
            'show_assistant_dock': False,
        }, status_code=400 if error else 200, headers={'Cache-Control': 'no-store'})

    @app.get('/matters/{slug}/entity-discovery/{run_id}', response_class=HTMLResponse)
    def discovery_coverage(request: Request, slug: str, run_id: str,
                           page: int = Query(1, ge=1, le=100_000),
                           source_page: int = Query(1, ge=1, le=100_000),
                           q: str = Query('', max_length=200), return_to: str = Query('', max_length=4000),
                           kind: str = Query('', max_length=24), inbox_page: int = Query(1, ge=1, le=100_000)):
        return render_discovery(request, slug, run_id, page=page, source_page=source_page, q=q, return_to=return_to,
                                kind=kind, inbox_page=inbox_page)

    @app.post('/matters/{slug}/entities/actions', dependencies=[Depends(require_csrf)])
    def entity_action(request: Request, slug: str, action: str = Form(..., max_length=24),
                      entity_id: str = Form('', max_length=80), expected_revision: int = Form(0, ge=0),
                      display_name: str = Form('', max_length=160), entity_type: str = Form('person', max_length=24),
                      status: str = Form('needs_review', max_length=24), aliases: str = Form('', max_length=5000),
                      support: str = Form('', max_length=40), item_id: str = Form('', max_length=80),
                      target_id: str = Form('', max_length=80), target_revision: int = Form(0, ge=0),
                      operation_id: str = Form('', max_length=80), run_id: str = Form('', max_length=80),
                      mention_id: str = Form('', max_length=80), q: str = Form('', max_length=200),
                      return_to: str = Form('', max_length=4000), kind: str = Form('', max_length=24),
                      targets: str = Form('', max_length=20_000),
                      inbox_page: int = Form(1, ge=1, le=100_000)):
        matter = authorized_matter(request, slug)
        actor = auth_context(request).principal_id
        service = service_for(matter)
        fields = dict(display_name=display_name, entity_type=entity_type, status=status, aliases=aliases)
        deleted_entity_id = ''
        try:
            if action in ('discover', 'retry_discovery'):
                discovery_for(matter).step(matter.matter_id, actor, run_id, retry=action == 'retry_discovery',
                    on_committed=lambda event: audit(request, 'entity.discovery_unit', 'success' if event['state'] == 'processed' else 'failure',
                        context=auth_context(request), matter=matter, object_type='review_run', object_id=run_id,
                        details={'count': event['count'], 'unit_count': 1,
                                 'state': {'processed': 'completed', 'failed': 'failed', 'invalidated': 'attention'}[event['state']]}))
            elif action == 'retry_automatic':
                # Failed automatic units are queued again; nothing already saved changes.
                discovery_for(matter).retry_automatic(matter.matter_id, actor)
                if wake_automatic is not None:
                    wake_automatic(matter)
            elif action in ('merge', 'split', 'alias', 'reject'):
                service.reconcile(matter.matter_id, actor, entity_id, expected_revision=expected_revision,
                    target_id=target_id, target_revision=target_revision, action=action,
                    mention_ids=[mention_id] if mention_id else [])
            elif action == 'undo':
                service.undo(matter.matter_id, actor, operation_id)
            elif action == 'create':
                entity = service.create(matter.matter_id, actor, support=support, **fields)
                entity_id = entity['entity_id']
            elif action == 'decide':
                pairs = []
                for part in (targets.split(',') if targets else [f'{entity_id}:{expected_revision}']):
                    identifier, _, revision = part.partition(':')
                    # ASCII digits only, bounded, so int() cannot fail (e.g. '²' or a huge value).
                    if not identifier or not (revision.isascii() and revision.isdigit() and len(revision) <= 18):
                        raise WorkspaceProblem('Choose between 1 and 200 distinct suggestions.')
                    pairs.append((identifier, int(revision)))
                service.decide(matter.matter_id, actor, pairs, status=status)
            elif action == 'update':
                service.update(matter.matter_id, actor, entity_id, expected_revision=expected_revision, **fields)
            elif action == 'attach':
                service.attach(matter.matter_id, actor, entity_id, expected_revision=expected_revision, support=support)
            elif action == 'review_mention':
                service.review_mention(matter.matter_id, actor, entity_id, expected_revision=expected_revision,
                    mention_id=mention_id, status=status)
            elif action == 'remove_mention':
                service.remove_mention(matter.matter_id, actor, entity_id, expected_revision=expected_revision, mention_id=mention_id)
            elif action == 'delete':
                service.delete(matter.matter_id, actor, entity_id, expected_revision=expected_revision)
                deleted_entity_id = entity_id
                entity_id = ''
            elif action == 'import':
                entity_id = service.import_note(matter.matter_id, actor, item_id)['entity_id']
            else:
                raise WorkspaceProblem('Choose an available entity action.')
        except (WorkspaceProblem, KeyError) as exc:
            # Never echo a submitted draft after membership is lost.
            try:
                with service.repository.transaction(matter.matter_id, actor):
                    pass
            except KeyError as denied:
                raise HTTPException(404, 'Entity or matter is no longer available') from denied
            if action in ('discover', 'retry_discovery'):
                return render_discovery(request, slug, run_id, q=q, return_to=return_to, kind=kind, inbox_page=inbox_page,
                    error=str(exc) if isinstance(exc, WorkspaceProblem) else 'The frozen review is unavailable. Open full-text coverage to choose a current run.')
            error = str(exc) if isinstance(exc, WorkspaceProblem) else 'The entity, note, or original passage changed or is unavailable. Your submitted text is preserved below.'
            if action == 'decide':
                # A stale or removed suggestion: show the refreshed inbox, not an edit draft.
                return render(request, slug, return_to=return_to, kind=kind, inbox_page=inbox_page, support=support,
                              error='That suggestion changed since this page loaded. The list below is current.',
                              status_code=409)
            try:
                return render(request, slug, entity_id=entity_id, q=q, support=support, return_to=return_to,
                              kind=kind, inbox_page=inbox_page, error=error, draft=dict(fields, action=action, entity_id=entity_id, expected_revision=expected_revision, target_id=target_id, target_revision=target_revision, mention_id=mention_id),
                              status_code=409 if isinstance(exc, (EntityEditConflict, KeyError)) else 400)
            except HTTPException as gone:
                if gone.status_code != 404:
                    raise
                return render(request, slug, q=q, support=support, return_to=return_to,
                              kind=kind, inbox_page=inbox_page, error=error, draft=dict(fields, action=action if action in ('merge','split','alias','reject') else 'create', entity_id=entity_id, expected_revision=expected_revision, target_id=target_id, target_revision=target_revision, mention_id=mention_id), status_code=409)
        if action == 'decide':
            # One correctly identified event per decided identity, like its history entry.
            for identifier, _revision in pairs:
                audit(request, 'entity.decide', 'success', context=auth_context(request), matter=matter,
                      object_type='entity', object_id=identifier)
        else:
            audit(request, 'entity.' + action, 'success', context=auth_context(request), matter=matter,
                  object_type='entity', object_id=entity_id or deleted_entity_id or matter.matter_id)
        if action == 'decide':
            return RedirectResponse(f'/matters/{slug}/entities?' + urlencode(dict(
                kind=kind, inbox_page=inbox_page, support=support,
                return_to=return_path(slug, return_to))) + '#suggestions', status_code=303)
        path = (f'/matters/{slug}/entity-discovery/{run_id}' if action in ('discover', 'retry_discovery')
                else f'/matters/{slug}/entities' + ('/' + entity_id if entity_id else ''))
        place = inbox_place(kind, inbox_page)
        return RedirectResponse(path + '?' + urlencode(dict(q=q, return_to=return_path(slug, return_to), **place)),
                                status_code=303)

    @app.get('/matters/{slug}/entities/{entity_id}/export', dependencies=[Depends(require_response_lease)])
    def entity_export(request: Request, slug: str, entity_id: str):
        matter = authorized_matter(request, slug)
        try:
            payload = service_for(matter).export(matter.matter_id, auth_context(request).principal_id, entity_id)
        except KeyError as exc:
            raise HTTPException(404, 'Entity not found') from exc
        audit(request, 'entity.export', 'success', context=auth_context(request), matter=matter,
              object_type='entity', object_id=entity_id)
        return transfer_response_lease(request, Response(json.dumps(payload, indent=2), media_type='application/json', headers={
            'Content-Disposition': 'attachment; filename="entity.json"', 'Cache-Control': 'no-store'}))
