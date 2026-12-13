"""Frozen answer context, worker fences and immutable dispatch attempts."""
from __future__ import annotations

import json
from .matter_context_repository import serialized
from .store_records import WorkspaceProblem


MAX_ATTEMPTS = 16


class AnswerContextRepository:
    def __init__(self, workspace):
        self.workspace = workspace
        self.connection = workspace.connection

    def snapshot(self, matter_id, job_id):
        row = self.connection.execute('SELECT snapshot_json FROM workbench_answer_context WHERE matter_id=? AND job_id=?',
                                      (matter_id, job_id)).fetchone()
        return json.loads(row[0]) if row else None

    def receipt(self, matter_id, job_id):
        snapshot = self.snapshot(matter_id, job_id)
        if snapshot is None:
            return None
        attempts = [dict(row) for row in self.connection.execute(
            'SELECT ordinal,worker_attempt,state,manifest_json,response_json,prepared_at,attempted_at,completed_at '
            'FROM workbench_answer_context_attempt WHERE job_id=? ORDER BY ordinal', (job_id,))]
        for attempt in attempts:
            attempt['manifest'] = json.loads(attempt.pop('manifest_json'))
            attempt['response_metadata'] = json.loads(attempt.pop('response_json') or 'null')
        return dict(snapshot=snapshot, attempts=attempts,
                    notice='Context supplied records application dispatch, not proof of model attention or immutable per-response model attestation.')

    def fence(self, job):
        row = self.connection.execute('SELECT * FROM workbench_answer_job WHERE job_id=? AND matter_id=?',
                                      (job.job_id, job.matter_id)).fetchone()
        if (row is None or row['state'] != 'running' or row['cancellation_requested'] or
            row['attempts'] != job.attempts or row['worker_id'] != job.worker_id):
            raise WorkspaceProblem('Answer cancelled or worker superseded. No further dispatch or save is allowed.')
        self.workspace.membership(job.matter_id, job.actor_id)
        active = self.connection.execute('SELECT 1 FROM workbench_conversation c JOIN workbench_conversation_organization o '
            "ON o.conversation_id=c.conversation_id WHERE c.matter_id=? AND c.conversation_id=? AND o.state='active'",
            (job.matter_id, job.conversation_id)).fetchone()
        if active is None:
            raise WorkspaceProblem('The answer conversation is no longer active.')

    def prepare(self, job, manifest):
        encoded = serialized(manifest)
        if len(encoded.encode()) > 128 * 1024:
            raise WorkspaceProblem('The complete dispatch record exceeds its bound. Reduce the question context.')
        with self.workspace._lock, self.connection:
            self.connection.execute('BEGIN IMMEDIATE')
            self.fence(job)
            ordinal = self.connection.execute('SELECT count(*)+1 FROM workbench_answer_context_attempt WHERE job_id=?',
                                              (job.job_id,)).fetchone()[0]
            if ordinal > MAX_ATTEMPTS:
                raise WorkspaceProblem('This request reached its recorded attempt limit. Submit a new reviewed request.')
            self.connection.execute('INSERT INTO workbench_answer_context_attempt '
                '(job_id,ordinal,worker_attempt,state,manifest_json,prepared_at) VALUES (?,?,?,\'prepared\',?,?)',
                (job.job_id, ordinal, job.attempts, encoded, self.workspace._now()))
        return ordinal

    def transition(self, job, ordinal, state, response=None):
        previous = 'prepared' if state == 'dispatch_attempted' else 'dispatch_attempted'
        with self.workspace._lock, self.connection:
            self.connection.execute('BEGIN IMMEDIATE')
            self.fence(job)
            column = 'attempted_at' if state == 'dispatch_attempted' else 'completed_at'
            if state not in ('dispatch_attempted', 'completed', 'transport_failed'):
                raise ValueError('Invalid dispatch state')
            changed = self.connection.execute(f'UPDATE workbench_answer_context_attempt SET state=?,{column}=?,response_json=? '
                'WHERE job_id=? AND ordinal=? AND worker_attempt=? AND state=?',
                (state, self.workspace._now(), serialized(response) if response is not None else None, job.job_id, ordinal, job.attempts, previous)).rowcount
            if changed != 1:
                raise WorkspaceProblem('The dispatch attempt changed. No additional request was sent.')
