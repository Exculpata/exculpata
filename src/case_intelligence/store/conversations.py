"""Conversations operations using the caller’s workspace connection and lock."""
from __future__ import annotations

import json
import uuid
from typing import Mapping
from . import _IDENTIFIER
from ..store_records import (
    ConversationDeletionRecord,
    ConversationOrganizationRecord,
    ConversationRecord,
    ConversationSummaryRecord,
    MessageRecord,
    SharedEditConflict,
    WorkspaceProblem,
)


class ConversationsStoreMixin:
    def conversations(
        self, matter_id: str, *, include_archived: bool = True
    ) -> tuple[ConversationRecord, ...]:
        if not _IDENTIFIER.fullmatch(matter_id):
            raise KeyError(matter_id)
        state_clause = "" if include_archived else " AND organization.state='active'"
        with self._lock:
            rows = self._rows(
                "SELECT conversation.conversation_id,conversation.matter_id,"
                "conversation.title,conversation.created_at,conversation.updated_at "
                "FROM workbench_conversation conversation "
                "JOIN workbench_conversation_organization organization "
                "ON organization.conversation_id=conversation.conversation_id "
                "WHERE conversation.matter_id=?" + state_clause + " "
                "ORDER BY CASE organization.state WHEN 'active' THEN 0 ELSE 1 END,"
                "organization.is_pinned DESC,conversation.updated_at DESC,"
                "conversation.conversation_id DESC",
                (matter_id,),
            )
        return tuple(self._conversation(row) for row in rows)

    def conversation_summaries(
        self, matter_id: str
    ) -> tuple[ConversationSummaryRecord, ...]:
        if not _IDENTIFIER.fullmatch(matter_id):
            raise KeyError(matter_id)
        with self._lock:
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
        return tuple(
            ConversationSummaryRecord(
                row["conversation_id"],
                row["matter_id"],
                row["title"],
                row["created_at"],
                row["updated_at"],
                int(row["message_count"]),
                row["state"],
                int(row["is_pinned"]),
                row["archived_at"],
            )
            for row in rows
        )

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
        self.get_conversation_any(matter_id, conversation_id)
        with self._lock:
            row = self.connection.execute(
                "SELECT COUNT(DISTINCT m.message_id) AS messages,"
                "COUNT(DISTINCT j.job_id) AS answer_jobs,"
                "COUNT(DISTINCT CASE WHEN j.state IN ('queued','running') "
                "THEN j.job_id END) AS active_answers,"
                "COUNT(DISTINCT r.job_id) AS research_jobs,"
                "COUNT(DISTINCT CASE WHEN r.state='succeeded' "
                "THEN r.job_id END) AS succeeded_research,"
                "COUNT(DISTINCT CASE WHEN r.state IN ('queued','running') "
                "THEN r.job_id END) AS active_research "
                "FROM workbench_conversation c "
                "LEFT JOIN workbench_message m ON m.conversation_id=c.conversation_id "
                "LEFT JOIN workbench_answer_job j ON j.conversation_id=c.conversation_id "
                "LEFT JOIN workbench_research_job r ON r.conversation_id=c.conversation_id "
                "AND r.matter_id=c.matter_id "
                "WHERE c.conversation_id=? AND c.matter_id=?",
                (conversation_id, matter_id),
            ).fetchone()
        if row is None:
            raise KeyError(conversation_id)
        return {
            "messages": int(row["messages"]),
            "answer_jobs": int(row["answer_jobs"]),
            "active_answers": int(row["active_answers"]),
            "research_jobs": int(row["research_jobs"]),
            "succeeded_research": int(row["succeeded_research"]),
            "active_research": int(row["active_research"]),
        }

    def conversation_organization(
        self, conversation_id: str
    ) -> ConversationOrganizationRecord:
        if not _IDENTIFIER.fullmatch(conversation_id):
            raise KeyError(conversation_id)
        with self._lock:
            row = self.connection.execute(
                "SELECT conversation_id,matter_id,state,is_pinned,archived_at,archived_by,"
                "updated_by,updated_at FROM workbench_conversation_organization "
                "WHERE conversation_id=?",
                (conversation_id,),
            ).fetchone()
        if row is None:
            raise KeyError(conversation_id)
        return self._conversation_organization(row)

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
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            actor = self.membership(matter_id, actor_id).principal_id if actor_id is not None else None
            exists = self.connection.execute(
                "SELECT 1 FROM workbench_matter m JOIN workbench_matter_lifecycle ml "
                "ON ml.matter_id=m.matter_id WHERE m.matter_id=? AND ml.state='active'",
                (matter_id,),
            ).fetchone()
            if exists is None:
                raise KeyError(matter_id)
            conversation = self._create_conversation_locked(
                matter_id,
                value,
                now=now,
                actor_id=actor,
            )
            self.connection.execute(
                "UPDATE workbench_matter SET updated_at=? WHERE matter_id=?", (now, matter_id)
            )
        return conversation

    def _conversation_revision_locked(self, matter_id: str, conversation_id: str) -> str:
        current = self.connection.execute(
            "SELECT updated_at FROM workbench_conversation WHERE conversation_id=? AND matter_id=?",
            (conversation_id, matter_id),
        ).fetchone()
        if current is None:
            raise KeyError(conversation_id)
        return current["updated_at"]

    def _touch_conversation_locked(self, matter_id: str, conversation_id: str) -> None:
        # Message writes share the revision shown on the rename form.
        previous = self._conversation_revision_locked(matter_id, conversation_id)
        self.connection.execute(
            "UPDATE workbench_conversation SET updated_at=? WHERE conversation_id=? AND matter_id=?",
            (self._next_edit_time(previous, advance=False), conversation_id, matter_id),
        )

    def rename_conversation(
        self, matter_id: str, conversation_id: str, title: str, *, actor_id: str, expected_updated_at: str,
    ) -> ConversationRecord:
        value = self._safe_text(title, label="Conversation title", maximum=120)
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.membership(matter_id, actor_id)
            previous = self._conversation_revision_locked(matter_id, conversation_id)
            if not expected_updated_at or previous != expected_updated_at:
                raise SharedEditConflict("This conversation changed. Refresh the page before renaming it.")
            now = self._next_edit_time(previous)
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
            self.connection.execute(
                "UPDATE workbench_matter SET updated_at=? WHERE matter_id=?",
                (now, matter_id),
            )
            row = self.connection.execute(
                "SELECT conversation_id,matter_id,title,created_at,updated_at "
                "FROM workbench_conversation WHERE conversation_id=? AND matter_id=?",
                (conversation_id, matter_id),
            ).fetchone()
        if row is None:
            raise RuntimeError("conversation rename did not persist")
        return self._conversation(row)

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
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            actor = self.membership(matter_id, actor_id).principal_id
            changed = self.connection.execute(
                "UPDATE workbench_conversation_organization SET is_pinned=?,"
                "updated_by=?,updated_at=? WHERE conversation_id=? AND matter_id=? "
                "AND state='active'",
                (1 if pinned else 0, actor, now, conversation_id, matter_id),
            ).rowcount
            if changed != 1:
                raise KeyError(conversation_id)
            self.connection.execute(
                "UPDATE workbench_matter SET updated_at=? WHERE matter_id=?",
                (now, matter_id),
            )
        return self.conversation_summary(matter_id, conversation_id)

    def _conversation_has_active_answer_locked(self, conversation_id: str) -> bool:
        return (
            self.connection.execute(
                "SELECT 1 FROM workbench_answer_job WHERE conversation_id=? "
                "AND state IN ('queued','running') LIMIT 1",
                (conversation_id,),
            ).fetchone()
            is not None
        )

    def _conversation_has_active_research_locked(self, conversation_id: str) -> bool:
        return (
            self.connection.execute(
                "SELECT 1 FROM workbench_research_job WHERE conversation_id=? "
                "AND state IN ('queued','running') LIMIT 1",
                (conversation_id,),
            ).fetchone()
            is not None
        )

    def _ensure_active_conversation_locked(
        self, matter_id: str, *, actor_id: str, now: str
    ) -> tuple[ConversationRecord, bool]:
        row = self.connection.execute(
            "SELECT c.conversation_id,c.matter_id,c.title,c.created_at,c.updated_at "
            "FROM workbench_conversation c "
            "JOIN workbench_conversation_organization o "
            "ON o.conversation_id=c.conversation_id "
            "WHERE c.matter_id=? AND o.state='active' "
            "ORDER BY o.is_pinned DESC,c.updated_at DESC,c.conversation_id DESC LIMIT 1",
            (matter_id,),
        ).fetchone()
        if row is not None:
            return self._conversation(row), False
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
        now = self._now()
        with self._lock, self.connection:
            # Serialize the final active-work checks with admissions made by
            # other workspace connections before changing organization state.
            self.connection.execute("BEGIN IMMEDIATE")
            actor = self.membership(matter_id, actor_id).principal_id
            row = self.connection.execute(
                "SELECT state FROM workbench_conversation_organization "
                "WHERE conversation_id=? AND matter_id=?",
                (conversation_id, matter_id),
            ).fetchone()
            if row is None:
                raise KeyError(conversation_id)
            if self._conversation_has_active_answer_locked(conversation_id):
                raise WorkspaceProblem(
                    "Wait for the answer in progress to finish or cancel it before archiving this conversation."
                )
            if self._conversation_has_active_research_locked(conversation_id):
                raise WorkspaceProblem(
                    "Wait for the investigation in progress to finish or cancel it before archiving this conversation."
                )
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
            self.connection.execute(
                "UPDATE workbench_matter SET updated_at=? WHERE matter_id=?",
                (now, matter_id),
            )
        return next_conversation

    def restore_conversation(
        self, matter_id: str, conversation_id: str, actor_id: str
    ) -> ConversationRecord:
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            actor = self.membership(matter_id, actor_id).principal_id
            row = self.connection.execute(
                "SELECT state FROM workbench_conversation_organization "
                "WHERE conversation_id=? AND matter_id=?",
                (conversation_id, matter_id),
            ).fetchone()
            if row is None:
                raise KeyError(conversation_id)
            if row["state"] == "archived":
                self.connection.execute(
                    "UPDATE workbench_conversation_organization SET state='active',"
                    "is_pinned=0,archived_at=NULL,archived_by=NULL,updated_by=?,updated_at=? "
                    "WHERE conversation_id=? AND matter_id=? AND state='archived'",
                    (actor, now, conversation_id, matter_id),
                )
                self.connection.execute(
                    "UPDATE workbench_matter SET updated_at=? WHERE matter_id=?",
                    (now, matter_id),
                )
            conversation = self.connection.execute(
                "SELECT conversation_id,matter_id,title,created_at,updated_at "
                "FROM workbench_conversation WHERE conversation_id=? AND matter_id=?",
                (conversation_id, matter_id),
            ).fetchone()
        if conversation is None:
            raise RuntimeError("conversation restore did not persist")
        return self._conversation(conversation)

    def delete_conversation(
        self,
        matter_id: str,
        conversation_id: str,
        actor_id: str,
        *,
        confirmed_title: str,
        acknowledged: bool,
    ) -> ConversationDeletionRecord:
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
        with self._lock, self.connection:
            # Keep the final active-work check and deletion in the same write
            # transaction across process-local workspace connections.
            self.connection.execute("BEGIN IMMEDIATE")
            membership = self.membership(matter_id, actor_id)
            if membership.role != "owner":
                raise WorkspaceProblem("Only a matter owner can permanently delete conversations.")
            row = self.connection.execute(
                "SELECT c.title,COUNT(DISTINCT m.message_id) AS message_count,"
                "COUNT(DISTINCT j.job_id) AS answer_job_count,"
                "COUNT(DISTINCT r.job_id) AS research_job_count "
                "FROM workbench_conversation c "
                "JOIN workbench_conversation_organization o "
                "ON o.conversation_id=c.conversation_id "
                "LEFT JOIN workbench_message m ON m.conversation_id=c.conversation_id "
                "LEFT JOIN workbench_answer_job j ON j.conversation_id=c.conversation_id "
                "LEFT JOIN workbench_research_job r ON r.conversation_id=c.conversation_id "
                "AND r.matter_id=c.matter_id "
                "WHERE c.conversation_id=? AND c.matter_id=? GROUP BY c.conversation_id,c.title",
                (conversation_id, matter_id),
            ).fetchone()
            if row is None:
                raise KeyError(conversation_id)
            if confirmation != row["title"]:
                raise WorkspaceProblem("Type the conversation title exactly to confirm deletion.")
            if self._conversation_has_active_answer_locked(conversation_id):
                raise WorkspaceProblem(
                    "Wait for the answer in progress to finish or cancel it before deleting this conversation."
                )
            if self._conversation_has_active_research_locked(conversation_id):
                raise WorkspaceProblem(
                    "Wait for the investigation in progress to finish or cancel it before deleting this conversation."
                )
            message_count = int(row["message_count"])
            answer_job_count = int(row["answer_job_count"])
            research_job_count = int(row["research_job_count"])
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
            self.connection.execute(
                "UPDATE workbench_matter SET updated_at=? WHERE matter_id=?",
                (now, matter_id),
            )
        return ConversationDeletionRecord(
            conversation_id,
            message_count,
            answer_job_count,
            research_job_count,
            next_conversation.conversation_id,
            created,
        )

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
            bound = self.connection.execute(
                "SELECT 1 FROM workbench_conversation c "
                "JOIN workbench_conversation_organization o "
                "ON o.conversation_id=c.conversation_id "
                "WHERE c.conversation_id=? AND c.matter_id=? AND o.state='active'",
                (conversation_id, matter_id),
            ).fetchone()
            if bound is None:
                raise KeyError(conversation_id)
            ordinal = int(
                self.connection.execute(
                    "SELECT COALESCE(MAX(ordinal),0)+1 FROM workbench_message WHERE conversation_id=?",
                    (conversation_id,),
                ).fetchone()[0]
            )
            self.connection.execute(
                "INSERT INTO workbench_message(message_id,conversation_id,ordinal,role,content,payload_json,created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (message_id, conversation_id, ordinal, role, value, encoded, now),
            )
            self._touch_conversation_locked(matter_id, conversation_id)
            self.connection.execute(
                "UPDATE workbench_matter SET updated_at=? WHERE matter_id=?", (now, matter_id)
            )
        return MessageRecord(message_id, conversation_id, ordinal, role, value, dict(payload or {}), now)
