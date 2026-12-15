"""Explicit trial origins are separate from general search and model settings."""
from contextlib import nullcontext
from functools import cache
import json
from importlib import resources

from .case_lifecycle_guards import install_content_guards
from .store_records import WorkspaceProblem


@cache
def _source_role_migrations() -> dict[str, tuple[str, ...]]:
    loaded: dict[str, tuple[str, ...]] = {}
    for name in (
        'migrations/sqlite/0039_source_roles.sql',
        'migrations/sqlite/0054_trial_roles.sql',
        'migrations/sqlite/0055_trial_review.sql',
    ):
        sql = resources.files('case_intelligence').joinpath(name).read_text(encoding='utf-8')
        loaded[name] = tuple(statement for statement in sql.split(';') if statement.strip())
    return loaded


SOURCE_ROLE_LABELS = {
    'unclassified': 'Unclassified',
    'background': 'Background document',
    'charging_document': 'Charging document',
    'defense_background': 'Defense background',
    'discovery_production': 'Discovery production',
    'defense_investigation': 'Defense investigation',
}


class SourceRoleConflict(WorkspaceProblem):
    pass


def migrate_source_roles(connection):
    # Serialize detection and all additive columns across concurrent openers.
    outer_tx = connection.in_transaction
    with nullcontext() if outer_tx else connection:
        if not outer_tx:
            connection.execute('BEGIN IMMEDIATE')
        columns = {row[1] for row in connection.execute('PRAGMA table_info(workbench_source_organization)')}
        migrations = []
        if 'source_role' not in columns:
            migrations.append('migrations/sqlite/0039_source_roles.sql')
        current = connection.execute(
            "SELECT sql FROM sqlite_schema WHERE type='table' AND name='workbench_source_organization'"
        ).fetchone()
        if "'charging_document'" not in current[0]:
            migrations.append('migrations/sqlite/0054_trial_roles.sql')
        if not connection.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='workbench_trial_review'").fetchone():
            migrations.append('migrations/sqlite/0055_trial_review.sql')
        statements_by_path = _source_role_migrations()
        for path in migrations:
            for statement in statements_by_path[path]:
                connection.execute(statement)
        if migrations and connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='workbench_case_policy'"
        ).fetchone():
            install_content_guards(connection)


class SourceRoleService:
    def __init__(self, workspace, *, administrator_override=False):
        self.workspace = workspace
        self.unit = workspace.entity_repository(export_read=administrator_override,
                                                administrator_override=administrator_override)
        self.connection = workspace.connection

    def _active(self, matter_id, actor_id):
        self.workspace._active_matter_locked(matter_id)
        principal = self.workspace.get_principal(actor_id)
        if not principal.active or not self.workspace.principal_enabled(principal.provider, principal.provider_subject):
            raise KeyError(matter_id)

    def _current(self, matter_id, token):
        row = self.connection.execute(
            'SELECT c.document_id,c.version_id,o.source_role,o.role_revision AS revision,'
            'o.role_updated_by AS updated_by,o.role_updated_at AS updated_at '
            'FROM workbench_source_organization o JOIN workbench_source_catalog c '
            'ON c.matter_id=o.matter_id AND c.document_id=o.document_id '
            'WHERE o.matter_id=? AND c.action_token=?', (matter_id, token)).fetchone()
        if row is None:
            raise KeyError(token)
        return dict(row)

    def read(self, matter_id, actor_id, token, *, check_authority=lambda: None):
        with self.unit.reading(matter_id, actor_id):
            check_authority()
            self._active(matter_id, actor_id)
            current = self._current(matter_id, token)
            self.unit.read_authorize(matter_id, actor_id)
            check_authority()
            return current

    def update(self, matter_id, actor_id, token, *, expected_revision, source_role,
               request_id, session_id=None, check_authority=lambda: None):
        with self.unit.transaction(matter_id, actor_id):
            self.workspace.membership(matter_id, actor_id)
            check_authority()
            self._active(matter_id, actor_id)
            if type(expected_revision) is not int or expected_revision < 0:
                raise WorkspaceProblem('A displayed source role revision is required.')
            if not isinstance(source_role, str) or source_role not in SOURCE_ROLE_LABELS:
                raise WorkspaceProblem('Choose an available source role.')
            current = self._current(matter_id, token)
            if current['revision'] != expected_revision:
                raise SourceRoleConflict('The source role changed in another tab. Review the current role before saving again.')
            if current['source_role'] != source_role:
                event = self.workspace._append_audit_event_locked(
                    actor_principal_id=actor_id, session_id=session_id, matter_id=matter_id,
                    request_id=request_id, action='source.role_update', outcome='success',
                    object_type='source', object_id=current['document_id'])
                self.connection.execute(
                    'UPDATE workbench_source_organization SET source_role=?,role_revision=role_revision+1,'
                    'role_updated_by=?,role_updated_at=? WHERE matter_id=? AND document_id=?',
                    (source_role, actor_id, event.occurred_at, matter_id, current['document_id']))
            self.workspace.membership(matter_id, actor_id)
            self.unit.authorize(matter_id, actor_id)
            self._active(matter_id, actor_id)
            check_authority()
            return self._current(matter_id, token)


def _export_sources(connection, matter_id):
    rows = [dict(row) for row in connection.execute(
        'SELECT o.document_id,c.version_id,o.source_role,o.role_revision AS revision,'
        'o.role_updated_by AS updated_by,o.role_updated_at AS updated_at '
        'FROM workbench_source_organization o LEFT JOIN workbench_source_catalog c '
        'ON c.matter_id=o.matter_id AND c.document_id=o.document_id '
        'WHERE o.matter_id=? ORDER BY o.document_id LIMIT 10001', (matter_id,))]
    if len(rows) > 10000:
        raise WorkspaceProblem('Source role metadata exceeds the complete export limit.')
    if any(row['version_id'] is None for row in rows):
        raise WorkspaceProblem('Source role metadata has no current source inventory. Retry after intake completes.')
    return rows


def export_role_snapshot(workspace, matter_id, actor_id):
    """Detect changes during preparation even when a role is changed back."""
    unit = workspace.entity_repository(export_read=True)
    with unit.reading(matter_id, actor_id):
        rows = _export_sources(workspace.connection, matter_id)
        unit.read_authorize(matter_id, actor_id)
        return rows


def add_source_role_export(workspace, matter_id, actor_id, administrator_override, add_work_product):
    from .export_contracts import ExportArtifact
    unit = workspace.entity_repository(export_read=True, administrator_override=administrator_override)
    with unit.reading(matter_id, actor_id):
        rows = _export_sources(workspace.connection, matter_id)
        events = [dict(row) for row in workspace.connection.execute(
            "SELECT * FROM workbench_audit_event WHERE matter_id=? AND action='source.role_update' "
            'ORDER BY occurred_at,event_id LIMIT 10001', (matter_id,))]
        if len(events) > 10000:
            raise WorkspaceProblem('Source role metadata exceeds the complete export limit.')
        body = json.dumps(dict(format='exculpata-source-roles-v1', sources=rows, audit_events=events),
                          ensure_ascii=False, indent=2).encode('utf-8')
        unit.read_authorize(matter_id, actor_id)
        add_work_product(kind='source_roles', path='context/source-roles.json',
            artifact=ExportArtifact(body=body, media_type='application/json', filename='source-roles.json'))


def export_source_inventory(catalog):
    return tuple(dict(name=source.display_name, kind=source.kind, state=source.state_label,
                      count_label=source.count_label) for source in catalog)
