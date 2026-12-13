"""Conversation history, activity and job admission on the shared workspace lock."""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from typing import Mapping

from . import _IDENTIFIER
from ..store_records import (
    ConversationDeletionRecord,
    ConversationOrganizationRecord,
    ConversationRecord,
    ConversationSummaryRecord,
    MatterActivityRecord,
    MessageRecord,
    WorkspaceProblem,
)

MATTER_ACTIVITY_KINDS = ("source", "conversation", "notebook", "analysis", "report")


class ConversationsStoreMixin:
    @staticmethod
    def _matter_activity(row: sqlite3.Row) -> MatterActivityRecord:
        values = dict(row)
        values["locator"] = int(values["locator"])
        return MatterActivityRecord(**values)

    def record_matter_activity(
        self,
        matter_id: str,
        principal_id: str,
        activity_kind: str,
        object_id: str,
        *,
        locator: int = 0,
    ) -> MatterActivityRecord:
        """Remember a safe per-user resume target without retaining case content."""

        actor = self.membership(matter_id, principal_id).principal_id
        kind = (activity_kind or "").strip().casefold()
        if kind not in MATTER_ACTIVITY_KINDS:
            raise WorkspaceProblem("That review activity type is unavailable.")
        object_value = self._safe_text(
            object_id,
            label="Review activity object",
            maximum=100,
        )
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,99}", object_value):
            raise WorkspaceProblem("That review activity target is unavailable.")
        if isinstance(locator, bool) or not isinstance(locator, int) or not 0 <= locator <= 43_200_000:
            raise WorkspaceProblem("That review position is unavailable.")
        now = self._now()
        activity_id = f"matter-activity-{uuid.uuid4().hex}"
        with self._lock, self.connection:
            self.connection.execute(
                "INSERT INTO workbench_matter_activity("
                "activity_id,matter_id,principal_id,activity_kind,object_id,locator,"
                "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(matter_id,principal_id,activity_kind,object_id) DO UPDATE SET "
                "locator=excluded.locator,updated_at=excluded.updated_at",
                (activity_id, matter_id, actor, kind, object_value, locator, now, now),
            )
            row = self._one(
                "SELECT * FROM workbench_matter_activity WHERE matter_id=? "
                "AND principal_id=? AND activity_kind=? AND object_id=?",
                (matter_id, actor, kind, object_value),
            )
        if row is None:
            raise RuntimeError("review activity did not persist")
        return self._matter_activity(row)

    def recent_matter_activities(
        self, matter_id: str, principal_id: str, *, limit: int = 12
    ) -> tuple[MatterActivityRecord, ...]:
        actor = self.membership(matter_id, principal_id).principal_id
        bounded = min(max(int(limit), 1), 40)
        rows = self._rows(
            "SELECT * FROM workbench_matter_activity WHERE matter_id=? "
            "AND principal_id=? ORDER BY updated_at DESC,activity_id DESC LIMIT ?",
            (matter_id, actor, bounded),
        )
        return tuple(self._matter_activity(row) for row in rows)

    def remove_matter_activity_object(
        self, matter_id: str, activity_kind: str, object_id: str
    ) -> None:
        kind = (activity_kind or "").strip().casefold()
        if kind not in MATTER_ACTIVITY_KINDS:
            raise ValueError("invalid review activity type")
        with self._lock, self.connection:
            self.connection.execute(
                "DELETE FROM workbench_matter_activity WHERE matter_id=? "
                "AND activity_kind=? AND object_id=?",
                (matter_id, kind, object_id),
            )

    def conversations(
        self, matter_id: str, *, include_archived: bool = True
    ) -> tuple[ConversationRecord, ...]:
        return self._threads(matter_id, include_archived=include_archived)

    def _recent_answer_threads(self, matter_id: str, limit: int) -> tuple[ConversationRecord, ...]:
        """Filter the same bounded, active window offered by the report picker."""
        return self._threads(matter_id, include_archived=False, answer_window=limit)

    def _threads(
        self, matter_id: str, *, include_archived: bool, answer_window: int | None = None,
    ) -> tuple[ConversationRecord, ...]:
        if not _IDENTIFIER.fullmatch(matter_id):
            raise KeyError(matter_id)
        columns = "conversation_id,matter_id,title,created_at,updated_at"
        active = "" if include_archived else " AND o.state='active'"
        ordering = "ORDER BY (state='active') DESC,is_pinned DESC,updated_at DESC,conversation_id DESC"
        thread_query = (
            "SELECT c.conversation_id AS conversation_id,c.matter_id,c.title,c.created_at,"
            "c.updated_at AS updated_at,o.state,o.is_pinned "
            "FROM workbench_conversation c JOIN workbench_conversation_organization o "
            "ON o.conversation_id=c.conversation_id WHERE c.matter_id=?" + active
        )
        parameters = (matter_id,)
        condition = ""
        if answer_window is not None:
            thread_query += f" {ordering} LIMIT ?"
            parameters += (answer_window,)
            condition = (
                "WHERE EXISTS(SELECT 1 FROM workbench_message m "
                "WHERE m.conversation_id=t.conversation_id AND m.role='assistant')"
            )
        rows = self._rows(f"SELECT {columns} FROM ({thread_query}) t {condition} {ordering}", parameters)
        return tuple(ConversationRecord(**row) for row in rows)

    def conversation_summaries(
        self, matter_id: str
    ) -> tuple[ConversationSummaryRecord, ...]:
        if not _IDENTIFIER.fullmatch(matter_id):
            raise KeyError(matter_id)
        rows = self._rows(
            "SELECT c.conversation_id,c.matter_id,c.title,c.created_at,c.updated_at,"
            "COUNT(m.message_id) AS message_count,o.state,o.is_pinned,o.archived_at "
            "FROM workbench_conversation c "
            "JOIN workbench_conversation_organization o "
            "ON o.conversation_id=c.conversation_id "
            "LEFT JOIN workbench_message m ON m.conversation_id=c.conversation_id "
            "WHERE c.matter_id=? GROUP BY c.conversation_id,c.matter_id,c.title,"
            "c.created_at,c.updated_at,o.state,o.is_pinned,o.archived_at "
            "ORDER BY CASE o.state WHEN 'active' THEN 0 ELSE 1 END,"
            "o.is_pinned DESC,CASE WHEN o.state='archived' THEN o.archived_at "
            "ELSE c.updated_at END DESC,c.conversation_id DESC",
            (matter_id,),
        )
        return tuple(ConversationSummaryRecord(**row) for row in rows)

    def conversation_summary(
        self, matter_id: str, conversation_id: str
    ) -> ConversationSummaryRecord:
        matched = next(
            (
                item
                for item in self.conversation_summaries(matter_id)
                if item.conversation_id == conversation_id
            ),
            None,
        )
        if matched is None:
            raise KeyError(conversation_id)
        return matched

    def conversation_content_counts(
        self, matter_id: str, conversation_id: str
    ) -> dict[str, int]:
        if not _IDENTIFIER.fullmatch(matter_id):
            raise KeyError(matter_id)
        counts = dict(self._conversation_counts(matter_id, conversation_id))
        del counts["title"]
        return counts

    def _conversation_counts(self, matter_id: str, conversation_id: str) -> sqlite3.Row:
        # The confirmation page and deletion use the same snapshot query.
        # Count each history independently to avoid multiplying their lengths.
        row = self._one(
            """WITH answers AS (
                   SELECT COUNT(job_id) AS answer_jobs,
                          COUNT(job_id) FILTER (WHERE state IN ('queued','running')) AS active_answers
                   FROM workbench_answer_job WHERE conversation_id=:conversation
               ), research AS (
                   SELECT COUNT(job_id) AS research_jobs,
                          COUNT(job_id) FILTER (WHERE state='succeeded') AS succeeded_research,
                          COUNT(job_id) FILTER (WHERE state IN ('queued','running')) AS active_research
                   FROM workbench_research_job WHERE conversation_id=:conversation AND matter_id=:matter
               )
               SELECT c.title, answers.*, research.*,
                      (SELECT COUNT(message_id) FROM workbench_message WHERE conversation_id=c.conversation_id) AS messages
               FROM workbench_conversation c
               JOIN workbench_conversation_organization o ON o.conversation_id=c.conversation_id
               CROSS JOIN answers CROSS JOIN research
               WHERE c.matter_id=:matter AND c.conversation_id=:conversation""",
            {"conversation": conversation_id, "matter": matter_id},
        )
        if row is None:
            raise KeyError(conversation_id)
        return row

    def conversation_organization(
        self, conversation_id: str
    ) -> ConversationOrganizationRecord:
        if not _IDENTIFIER.fullmatch(conversation_id):
            raise KeyError(conversation_id)
        row = self._one(
            "SELECT conversation_id,matter_id,state,is_pinned,archived_at,archived_by,"
            "updated_by,updated_at FROM workbench_conversation_organization "
            "WHERE conversation_id=?",
            (conversation_id,),
        )
        if row is None:
            raise KeyError(conversation_id)
        return ConversationOrganizationRecord(**row)

    def _create_conversation_locked(
        self,
        matter_id: str,
        title: str,
        *,
        now: str,
        actor_id: str | None,
    ) -> ConversationRecord:
        conversation_id = f"conversation-{uuid.uuid4().hex}"
        self.connection.execute(
            "INSERT INTO workbench_conversation("
            "conversation_id,matter_id,title,created_at,updated_at) VALUES (?,?,?,?,?)",
            (conversation_id, matter_id, title, now, now),
        )
        self.connection.execute(
            "INSERT INTO workbench_conversation_organization("
            "conversation_id,matter_id,state,is_pinned,archived_at,archived_by,"
            "updated_by,updated_at) VALUES (?,?,'active',0,NULL,NULL,?,?)",
            (conversation_id, matter_id, actor_id, now),
        )
        return ConversationRecord(conversation_id, matter_id, title, now, now)

    def create_conversation(
        self,
        matter_id: str,
        title: str = "New conversation",
        *,
        actor_id: str | None = None,
    ) -> ConversationRecord:
        value = self._safe_text(title, label="Conversation title", maximum=120)
        actor = None
        if actor_id is not None:
            actor = self.membership(matter_id, actor_id).principal_id
        now = self._now()
        with self._lock, self.connection:
            exists = self._one(
                "SELECT 1 FROM workbench_matter m JOIN workbench_matter_lifecycle ml "
                "ON ml.matter_id=m.matter_id WHERE m.matter_id=? AND ml.state='active'",
                (matter_id,),
            )
            if exists is None:
                raise KeyError(matter_id)
            conversation = self._create_conversation_locked(
                matter_id,
                value,
                now=now,
                actor_id=actor,
            )
            self._touch_matter_locked(matter_id, now)
        return conversation

    def rename_conversation(
        self, matter_id: str, conversation_id: str, title: str
    ) -> ConversationRecord:
        value = self._safe_text(title, label="Conversation title", maximum=120)
        now = self._now()
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE workbench_conversation SET title=?,updated_at=? "
                "WHERE conversation_id=? AND matter_id=? AND EXISTS ("
                "SELECT 1 FROM workbench_conversation_organization o "
                "WHERE o.conversation_id=workbench_conversation.conversation_id "
                "AND o.state='active')",
                (value, now, conversation_id, matter_id),
            ).rowcount
            if changed != 1:
                raise KeyError(conversation_id)
            self._touch_matter_locked(matter_id, now)
            row = self._one(
                "SELECT conversation_id,matter_id,title,created_at,updated_at "
                "FROM workbench_conversation WHERE conversation_id=? AND matter_id=?",
                (conversation_id, matter_id),
            )
        if row is None:
            raise RuntimeError("conversation rename did not persist")
        return ConversationRecord(**row)

    @staticmethod
    def _automatic_conversation_title(question: str, maximum: int = 72) -> str:
        value = " ".join(question.split())
        if len(value) <= maximum:
            return value
        shortened = value[: maximum - 1].rstrip()
        if " " in shortened:
            candidate = shortened.rsplit(" ", 1)[0].rstrip(".,;:!?-")
            if len(candidate) >= maximum // 2:
                shortened = candidate
        return shortened + "…"

    def get_conversation(self, matter_id: str, conversation_id: str | None = None) -> ConversationRecord:
        conversations = self.conversations(matter_id, include_archived=False)
        if not conversations:
            return self.create_conversation(matter_id)
        if conversation_id is None:
            return conversations[0]
        matched = next(
            (item for item in conversations if item.conversation_id == conversation_id), None
        )
        if matched is None:
            raise KeyError(conversation_id)
        return matched

    def get_conversation_any(
        self, matter_id: str, conversation_id: str
    ) -> ConversationRecord:
        matched = next(
            (
                item
                for item in self.conversations(matter_id)
                if item.conversation_id == conversation_id
            ),
            None,
        )
        if matched is None:
            raise KeyError(conversation_id)
        return matched

    def set_conversation_pinned(
        self,
        matter_id: str,
        conversation_id: str,
        actor_id: str,
        pinned: bool,
    ) -> ConversationSummaryRecord:
        actor = self.membership(matter_id, actor_id).principal_id
        now = self._now()
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE workbench_conversation_organization SET is_pinned=?,"
                "updated_by=?,updated_at=? WHERE conversation_id=? AND matter_id=? "
                "AND state='active'",
                (1 if pinned else 0, actor, now, conversation_id, matter_id),
            ).rowcount
            if changed != 1:
                raise KeyError(conversation_id)
            self._touch_matter_locked(matter_id, now)
        return self.conversation_summary(matter_id, conversation_id)

    def _conversation_has_active_answer_locked(self, conversation_id: str) -> bool:
        return self._one(
            "SELECT 1 FROM workbench_answer_job WHERE conversation_id=? "
            "AND state IN ('queued','running') LIMIT 1",
            (conversation_id,),
        ) is not None

    def _check_conversation_work_locked(self, conversation_id: str, action: str) -> None:
        if self._conversation_has_active_answer_locked(conversation_id):
            task = "answer"
        elif self._one(
            "SELECT 1 FROM workbench_research_job WHERE conversation_id=? "
            "AND state IN ('queued','running') LIMIT 1",
            (conversation_id,),
        ) is not None:
            task = "investigation"
        else:
            return
        raise WorkspaceProblem(
            f"Wait for the {task} in progress to finish or cancel it before {action} this conversation."
        )

    def _ensure_active_conversation_locked(
        self, matter_id: str, *, actor_id: str, now: str
    ) -> tuple[ConversationRecord, bool]:
        row = self._one(
            "SELECT c.conversation_id,c.matter_id,c.title,c.created_at,c.updated_at "
            "FROM workbench_conversation c "
            "JOIN workbench_conversation_organization o "
            "ON o.conversation_id=c.conversation_id "
            "WHERE c.matter_id=? AND o.state='active' "
            "ORDER BY o.is_pinned DESC,c.updated_at DESC,c.conversation_id DESC LIMIT 1",
            (matter_id,),
        )
        if row is not None:
            return ConversationRecord(**row), False
        return (
            self._create_conversation_locked(
                matter_id,
                "New conversation",
                now=now,
                actor_id=actor_id,
            ),
            True,
        )

    def archive_conversation(
        self, matter_id: str, conversation_id: str, actor_id: str
    ) -> ConversationRecord:
        actor = self.membership(matter_id, actor_id).principal_id
        now = self._now()
        # Serialize the final active-work checks with admissions made by
        # other workspace connections before changing organization state.
        with self._immediate():
            row = self._one(
                "SELECT state FROM workbench_conversation_organization "
                "WHERE conversation_id=? AND matter_id=?",
                (conversation_id, matter_id),
            )
            if row is None:
                raise KeyError(conversation_id)
            self._check_conversation_work_locked(conversation_id, "archiving")
            if row["state"] == "active":
                self.connection.execute(
                    "UPDATE workbench_conversation_organization SET state='archived',"
                    "is_pinned=0,archived_at=?,archived_by=?,updated_by=?,updated_at=? "
                    "WHERE conversation_id=? AND matter_id=? AND state='active'",
                    (now, actor, actor, now, conversation_id, matter_id),
                )
            next_conversation, _ = self._ensure_active_conversation_locked(
                matter_id, actor_id=actor, now=now
            )
            self._touch_matter_locked(matter_id, now)
        return next_conversation

    def restore_conversation(
        self, matter_id: str, conversation_id: str, actor_id: str
    ) -> ConversationRecord:
        actor = self.membership(matter_id, actor_id).principal_id
        now = self._now()
        with self._lock, self.connection:
            row = self._one(
                "SELECT state FROM workbench_conversation_organization "
                "WHERE conversation_id=? AND matter_id=?",
                (conversation_id, matter_id),
            )
            if row is None:
                raise KeyError(conversation_id)
            if row["state"] == "archived":
                self.connection.execute(
                    "UPDATE workbench_conversation_organization SET state='active',"
                    "is_pinned=0,archived_at=NULL,archived_by=NULL,updated_by=?,updated_at=? "
                    "WHERE conversation_id=? AND matter_id=? AND state='archived'",
                    (actor, now, conversation_id, matter_id),
                )
                self._touch_matter_locked(matter_id, now)
            conversation = self._one(
                "SELECT conversation_id,matter_id,title,created_at,updated_at "
                "FROM workbench_conversation WHERE conversation_id=? AND matter_id=?",
                (conversation_id, matter_id),
            )
        if conversation is None:
            raise RuntimeError("conversation restore did not persist")
        return ConversationRecord(**conversation)

    def delete_conversation(
        self,
        matter_id: str,
        conversation_id: str,
        actor_id: str,
        *,
        confirmed_title: str,
        acknowledged: bool,
    ) -> ConversationDeletionRecord:
        membership = self.membership(matter_id, actor_id)
        if membership.role != "owner":
            raise WorkspaceProblem("Only a matter owner can permanently delete conversations.")
        if not acknowledged:
            raise WorkspaceProblem(
                "Confirm that you understand this deletion cannot be undone."
            )
        confirmation = self._safe_text(
            confirmed_title,
            label="Conversation title confirmation",
            maximum=120,
        )
        now = self._now()
        # Keep the final active-work check and deletion in the same write
        # transaction across process-local workspace connections.
        with self._immediate():
            row = self._conversation_counts(matter_id, conversation_id)
            if confirmation != row["title"]:
                raise WorkspaceProblem("Type the conversation title exactly to confirm deletion.")
            self._check_conversation_work_locked(conversation_id, "deleting")
            # Research jobs are bound to a conversation by the compatibility
            # migration rather than a database foreign key, so remove their
            # durable events and result payloads explicitly with the confirmed
            # conversation deletion.
            self.connection.execute(
                "DELETE FROM workbench_research_job WHERE matter_id=? AND conversation_id=?",
                (matter_id, conversation_id),
            )
            changed = self.connection.execute(
                "DELETE FROM workbench_conversation WHERE conversation_id=? AND matter_id=?",
                (conversation_id, matter_id),
            ).rowcount
            if changed != 1:
                raise KeyError(conversation_id)
            self.connection.execute(
                "DELETE FROM workbench_matter_activity WHERE matter_id=? "
                "AND activity_kind='conversation' AND object_id=?",
                (matter_id, conversation_id),
            )
            next_conversation, created = self._ensure_active_conversation_locked(
                matter_id,
                actor_id=membership.principal_id,
                now=now,
            )
            self._touch_matter_locked(matter_id, now)
        return ConversationDeletionRecord(
            conversation_id,
            row["messages"],
            row["answer_jobs"],
            row["research_jobs"],
            next_conversation.conversation_id,
            created,
        )

    def _question_conversation_locked(self, matter_id, conversation_id, actor, *, research=False):
        bound = self._one(
            "SELECT c.title,(SELECT COUNT(*) FROM workbench_message existing "
            "WHERE existing.conversation_id=c.conversation_id) AS message_count "
            "FROM workbench_conversation c "
            "JOIN workbench_conversation_organization organization "
            "ON organization.conversation_id=c.conversation_id "
            "JOIN workbench_effective_membership mm ON mm.matter_id=c.matter_id "
            "JOIN workbench_principal p ON p.principal_id=mm.principal_id "
            "JOIN workbench_matter_lifecycle ml ON ml.matter_id=c.matter_id "
            "WHERE c.conversation_id=? AND c.matter_id=? AND mm.principal_id=? "
            "AND mm.state='active' AND p.active=1 AND ml.state='active' "
            "AND organization.state='active'",
            (conversation_id, matter_id, actor),
        )
        if bound is None:
            if research:
                raise WorkspaceProblem("That conversation is not available in this matter.")
            raise KeyError(conversation_id)
        self._require_idle_locked(matter_id, conversation_id, research=research)
        return bound

    def _require_idle_locked(
        self, matter_id, conversation_id, *, research=False, retry_answer=None, retry_research=None,
    ):
        active = self._one(
            "SELECT EXISTS(SELECT 1 FROM workbench_answer_job WHERE conversation_id=:conversation "
            "AND matter_id=:matter AND state IN ('queued','running') AND (:answer IS NULL OR job_id<>:answer)) AS answer,"
            "EXISTS(SELECT 1 FROM workbench_research_job WHERE conversation_id=:conversation "
            "AND matter_id=:matter AND state IN ('queued','running') AND (:research IS NULL OR job_id<>:research)) AS research",
            {"conversation": conversation_id, "matter": matter_id, "answer": retry_answer, "research": retry_research},
        )
        if research and (active["answer"] or active["research"]):
            raise WorkspaceProblem("This conversation already has review work in progress.")
        if active["answer"]:
            raise WorkspaceProblem("This conversation already has an answer in progress.")
        if active["research"]:
            raise WorkspaceProblem(
                "A broader investigation is still working in this conversation. "
                "Wait for it to return before asking a follow-up."
            )

    def _save_question_locked(self, matter_id, conversation_id, bound, message_id, question, payload, now):
        if not bound["message_count"] and bound["title"] in {"Case review", "New conversation"}:
            self.connection.execute(
                "UPDATE workbench_conversation SET title=? WHERE conversation_id=? AND matter_id=?",
                (self._automatic_conversation_title(question), conversation_id, matter_id),
            )
        self._insert_message_locked(message_id, conversation_id, "user", question, payload, now)

    def _insert_message_locked(self, message_id, conversation_id, role, content, payload_json, now) -> int:
        ordinal = self._one(
            "SELECT COALESCE(MAX(ordinal),0)+1 FROM workbench_message WHERE conversation_id=?",
            (conversation_id,),
        )[0]
        self.connection.execute(
            "INSERT INTO workbench_message(message_id,conversation_id,ordinal,role,content,payload_json,created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (message_id, conversation_id, ordinal, role, content, payload_json, now),
        )
        return ordinal

    def append_message(
        self,
        matter_id: str,
        conversation_id: str,
        role: str,
        content: str,
        payload: Mapping[str, object] | None = None,
    ) -> MessageRecord:
        if role not in {"user", "assistant"}:
            raise ValueError("invalid message role")
        validator = self._derived_text if role == "assistant" else self._safe_text
        value = validator(
            content, label="Message", maximum=20_000, multiline=True
        )
        encoded = json.dumps(dict(payload or {}), ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > 100_000:
            raise WorkspaceProblem(
                "The message and its source details exceed the save limit. "
                "Ask a narrower question or select fewer sources; existing work is retained."
            )
        now = self._now()
        message_id = f"message-{uuid.uuid4().hex}"
        with self._lock, self.connection:
            bound = self._one(
                "SELECT 1 FROM workbench_conversation c "
                "JOIN workbench_conversation_organization o "
                "ON o.conversation_id=c.conversation_id "
                "WHERE c.conversation_id=? AND c.matter_id=? AND o.state='active'",
                (conversation_id, matter_id),
            )
            if bound is None:
                raise KeyError(conversation_id)
            ordinal = self._insert_message_locked(message_id, conversation_id, role, value, encoded, now)
            self.connection.execute(
                "UPDATE workbench_conversation SET updated_at=? WHERE conversation_id=? AND matter_id=?",
                (now, conversation_id, matter_id),
            )
            self._touch_matter_locked(matter_id, now)
        return MessageRecord(message_id, conversation_id, ordinal, role, value, dict(payload or {}), now)

    def messages(self, matter_id: str, conversation_id: str) -> tuple[MessageRecord, ...]:
        self.get_conversation_any(matter_id, conversation_id)
        with self._lock:
            context_bytes = self._one(
                'SELECT coalesce(sum(length(CAST(c.snapshot_json AS BLOB)) + '
                '(SELECT coalesce(sum(length(CAST(a.manifest_json AS BLOB))),0) FROM workbench_answer_context_attempt a WHERE a.job_id=c.job_id)),0) '
                'FROM workbench_answer_context c JOIN workbench_answer_job j ON j.job_id=c.job_id '
                'WHERE j.matter_id=? AND j.conversation_id=?', (matter_id, conversation_id))[0]
            if context_bytes > 8 * 1024 * 1024:
                raise WorkspaceProblem('Conversation context exceeds the complete read/export bound. Inspect individual answer receipts.')
            rows = self._rows(
                "SELECT message_id,conversation_id,ordinal,role,content,payload_json,created_at "
                "FROM workbench_message WHERE conversation_id=? ORDER BY ordinal",
                (conversation_id,),
            )
        result: list[MessageRecord] = []
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except json.JSONDecodeError as exc:
                raise RuntimeError("stored conversation payload is invalid") from exc
            if not isinstance(payload, dict):
                raise RuntimeError("stored conversation payload is invalid")
            if payload.get('recorded_context_job'):
                payload['context_supplied'] = self._context_receipt(matter_id, payload['recorded_context_job'])
                if payload['context_supplied'] is None:
                    raise WorkspaceProblem('The saved answer context record is unavailable.')
            result.append(
                MessageRecord(
                    row["message_id"],
                    row["conversation_id"],
                    int(row["ordinal"]),
                    row["role"],
                    row["content"],
                    payload,
                    row["created_at"],
                )
            )
        return tuple(result)
