"""Reviewer orientation on the caller's existing authorized connection."""


from .store_records import WorkspaceProblem
from .matter_purpose import (
    BACKGROUND_BYTES, BACKGROUND_CHARS, OBJECTIVE_BYTES, OBJECTIVE_CHARS, MatterPurposeConflict, validate_text,
)


class MatterPurposeRepository:
    def __init__(self, unit_of_work, audit):
        self.unit = unit_of_work
        self.connection = unit_of_work.connection
        self.audit = audit

    def require_active(self, matter_id):
        row = self.connection.execute(
            "SELECT 1 FROM workbench_matter_lifecycle WHERE matter_id=? AND state='active'",
            (matter_id,),
        ).fetchone()
        if row is None:
            raise KeyError(matter_id)

    def get(self, matter_id):
        row = self.connection.execute(
            'SELECT objective,background,revision,updated_by,updated_at '
            'FROM workbench_matter_purpose WHERE matter_id=?', (matter_id,),
        ).fetchone()
        return dict(row) if row else dict(objective='', background='', revision=0,
                                         updated_by=None, updated_at=None)

    def save(self, matter_id, actor_id, objective, background, revision, request_id, session_id):
        # The existing audit writer shares this transaction; it receives no text,
        # hashes, lengths or prior values from either reviewer-authored field.
        event = self.audit(actor_principal_id=actor_id, session_id=session_id,
            matter_id=matter_id, request_id=request_id, action='matter.purpose_update',
            outcome='success', object_type='matter', object_id=matter_id)
        self.connection.execute(
            'INSERT INTO workbench_matter_purpose VALUES (?,?,?,?,?,?) '
            'ON CONFLICT(matter_id) DO UPDATE SET objective=excluded.objective,'
            'background=excluded.background,revision=excluded.revision,'
            'updated_by=excluded.updated_by,updated_at=excluded.updated_at',
            (matter_id, objective, background, revision, actor_id, event.occurred_at),
        )
        return self.get(matter_id)

    def read(self, matter_id, actor_id, *, check_authority=lambda: None):
        with self.unit.reading(matter_id, actor_id):
            check_authority()
            self.require_active(matter_id)
            result = self.get(matter_id)
            self.unit.read_authorize(matter_id, actor_id)
            check_authority()
            return result

    def update(self, matter_id, actor_id, *, expected_revision, objective, background,
               request_id, session_id=None, check_authority=lambda: None):
        with self.unit.transaction(matter_id, actor_id):
            check_authority()
            self.require_active(matter_id)
            if type(expected_revision) is not int or expected_revision < 0:
                raise WorkspaceProblem('A displayed revision is required.')
            current = self.get(matter_id)
            if current['revision'] != expected_revision:
                raise MatterPurposeConflict('The objective or background changed in another tab. '
                    'Your draft was not saved. Compare it with the current saved version before trying again.')
            objective = validate_text(objective, 'Objective', OBJECTIVE_CHARS, OBJECTIVE_BYTES)
            background = validate_text(background, 'Background', BACKGROUND_CHARS, BACKGROUND_BYTES)
            if (objective, background) != (current['objective'], current['background']):
                current = self.save(matter_id, actor_id, objective, background,
                                    expected_revision + 1, request_id, session_id)
            # Late failures roll back both the content and its audit event.
            self.unit.authorize(matter_id, actor_id)
            check_authority()
            return current
