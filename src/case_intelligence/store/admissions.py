"""Freeze the authoritative upload and answer inputs at admission."""
from __future__ import annotations

import json
import re
import uuid
from typing import Mapping, Sequence
from ..store import _NOTEBOOK_ITEM
from ..store.constraints import _SOURCE_COLLECTION, _SOURCE_SET
from ..store_records import (
    AnswerJobRecord, MessageRecord, UploadItemRecord, UploadSessionRecord, WorkspaceProblem,
)


_ANSWER_REQUEST = re.compile(r"^answer-request-[0-9a-f]{32}$")


class AdmissionStoreMixin:
    def messages(self, matter_id: str, conversation_id: str) -> tuple[MessageRecord, ...]:
        self.get_conversation_any(matter_id, conversation_id)
        with self._lock:
            context_bytes = self.connection.execute(
                'SELECT coalesce(sum(length(CAST(c.snapshot_json AS BLOB)) + '
                '(SELECT coalesce(sum(length(CAST(a.manifest_json AS BLOB))),0) FROM workbench_answer_context_attempt a WHERE a.job_id=c.job_id)),0) '
                'FROM workbench_answer_context c JOIN workbench_answer_job j ON j.job_id=c.job_id '
                'WHERE j.matter_id=? AND j.conversation_id=?', (matter_id, conversation_id)).fetchone()[0]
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
                from ..answer_context_repository import AnswerContextRepository
                with self._lock:
                    payload['context_supplied'] = AnswerContextRepository(self).receipt(matter_id, payload['recorded_context_job'])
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

    def create_upload_session(
        self,
        matter_id: str,
        actor_id: str,
        collection_name: str,
        files: Sequence[Mapping[str, object]],
        *,
        collection_id: str = "",
        intake_receipt_id: str = "",
        intake_ordinals: Sequence[int] = (),
    ) -> tuple[UploadSessionRecord, tuple[UploadItemRecord, ...]]:
        if not files:
            raise WorkspaceProblem("Choose at least one supported file.")
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        prepared: list[tuple[str, str, str, int]] = []
        seen: set[str] = set()
        total_bytes = 0
        for item in files:
            display_name = self._safe_text(
                str(item.get("display_name", "")), label="Source name", maximum=240
            )
            relative_path = self._safe_text(
                str(item.get("relative_path", "")),
                label="Source relative path",
                maximum=2_048,
            )
            media_type = self._safe_text(
                str(item.get("media_type", "")), label="Source type", maximum=120
            )
            size_value = item.get("expected_size")
            if isinstance(size_value, bool) or not isinstance(size_value, int) or size_value <= 0:
                raise WorkspaceProblem("Every selected source must have a valid size.")
            key = relative_path.casefold()
            if key in seen:
                raise WorkspaceProblem("The selected files contain the same relative path twice.")
            seen.add(key)
            total_bytes += size_value
            prepared.append((display_name, relative_path, media_type, size_value))
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.membership(matter_id, actor)
            if intake_receipt_id:
                from ..intake_receipts import IntakeReceipts

                receipts = IntakeReceipts(self)
                existing_session = receipts.validate_upload_locked(
                    matter_id, actor, intake_receipt_id, intake_ordinals, files
                )
                if existing_session:
                    return self.upload_session(matter_id, actor, existing_session)
            elif intake_ordinals:
                raise WorkspaceProblem("The upload receipt is missing. Review the selection again.")
            if collection_id:
                if not _SOURCE_COLLECTION.fullmatch(collection_id):
                    raise WorkspaceProblem("The upload collection is invalid.")
                collection_row = self.connection.execute(
                    "SELECT collection_id,kind,created_by FROM workbench_source_collection "
                    "WHERE matter_id=? AND collection_id=?",
                    (matter_id, collection_id),
                ).fetchone()
                if (
                    collection_row is None
                    or collection_row["kind"] != "upload"
                    or collection_row["created_by"] != actor
                ):
                    raise WorkspaceProblem(
                        "This upload collection cannot accept another batch."
                    )
                existing_paths = {
                    row[0].casefold()
                    for row in self._rows(
                        "SELECT i.relative_path FROM workbench_upload_item i "
                        "JOIN workbench_upload_session s "
                        "ON s.upload_session_id=i.upload_session_id "
                        "WHERE s.matter_id=? AND s.collection_id=? "
                        "AND i.state<>'cancelled'",
                        (matter_id, collection_id),
                    )
                }
                if existing_paths & seen:
                    raise WorkspaceProblem(
                        "The selected files repeat a relative path already in this upload collection."
                    )
                self.connection.execute(
                    "UPDATE workbench_source_collection SET updated_at=? "
                    "WHERE matter_id=? AND collection_id=?",
                    (now, matter_id, collection_id),
                )
                selected_collection_id = collection_id
            else:
                collection = self._create_source_collection_locked(
                    matter_id, collection_name, "upload", actor, now
                )
                selected_collection_id = collection.collection_id
            session_id = f"upload-session-{uuid.uuid4().hex}"
            self.connection.execute(
                "INSERT INTO workbench_upload_session("
                "upload_session_id,matter_id,collection_id,actor_id,state,item_count,"
                "total_bytes,created_at,updated_at) VALUES (?,?,?,?,'open',?,?,?,?)",
                (
                    session_id,
                    matter_id,
                    selected_collection_id,
                    actor,
                    len(prepared),
                    total_bytes,
                    now,
                    now,
                ),
            )
            item_ids: list[str] = []
            for ordinal, (display_name, relative_path, media_type, expected_size) in enumerate(
                prepared, 1
            ):
                item_id = f"upload-item-{uuid.uuid4().hex}"
                item_ids.append(item_id)
                self.connection.execute(
                    "INSERT INTO workbench_upload_item("
                    "upload_item_id,upload_session_id,matter_id,ordinal,display_name,"
                    "relative_path,media_type,expected_size,received_size,state,document_id,"
                    "message,updated_at) VALUES (?,?,?,?,?,?,?,?,0,'pending',NULL,'',?)",
                    (
                        item_id,
                        session_id,
                        matter_id,
                        ordinal,
                        display_name,
                        relative_path,
                        media_type,
                        expected_size,
                        now,
                    ),
                )
            session_row = self.connection.execute(
                "SELECT upload_session_id,matter_id,collection_id,actor_id,state,item_count,"
                "total_bytes,created_at,updated_at FROM workbench_upload_session "
                "WHERE upload_session_id=?",
                (session_id,),
            ).fetchone()
            if intake_receipt_id:
                receipts.bind_upload_locked(matter_id, intake_receipt_id, intake_ordinals, item_ids)
            item_rows = self._rows(
                "SELECT upload_item_id,upload_session_id,matter_id,ordinal,display_name,"
                "relative_path,media_type,expected_size,received_size,state,document_id,"
                "message,updated_at FROM workbench_upload_item "
                "WHERE upload_session_id=? ORDER BY ordinal",
                (session_id,),
            )
        return self._upload_session(session_row), tuple(
            self._upload_item(row) for row in item_rows
        )

    def queue_answer_job(
        self,
        matter_id: str,
        conversation_id: str | None,
        actor_id: str,
        question: str,
        idempotency_key: str,
        source_set_id: str | None = None,
        notebook_mode: str | None = None,
        notebook_item_ids: Sequence[str] = (),
        *, use_saved_context: bool = False, snapshot_builder=None,
        check_authority=lambda: None,
    ) -> tuple[AnswerJobRecord, bool]:
        """Persist one question and its answer job in the same transaction.

        A missing conversation identifies an unsaved browser draft. In that
        case conversation creation, automatic titling, the first user message,
        and durable answer admission share this transaction. A repeated
        actor/matter request key resolves the first transaction after a lost
        HTTP response instead of creating an empty or duplicate conversation.
        """

        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        value = " ".join(
            self._safe_text(
                question,
                label="Question",
                maximum=2_000,
                multiline=True,
            ).split()
        )
        if not _ANSWER_REQUEST.fullmatch(idempotency_key):
            raise WorkspaceProblem("The answer request identifier is invalid.")
        scope_id = (source_set_id or "").strip() or None
        if scope_id is not None and not _SOURCE_SET.fullmatch(scope_id):
            raise WorkspaceProblem("The selected source set is invalid.")
        context_mode = (notebook_mode or "").strip().casefold() or None
        if context_mode not in {None, "confirmed", "selected"}:
            raise WorkspaceProblem("The selected notebook context is invalid.")
        context_item_ids = tuple(dict.fromkeys(
            str(item_id).strip() for item_id in notebook_item_ids if str(item_id).strip()
        ))
        if len(context_item_ids) > 50 or any(
            not _NOTEBOOK_ITEM.fullmatch(item_id) for item_id in context_item_ids
        ):
            raise WorkspaceProblem("Choose at most 50 valid notebook items.")
        if context_mode == "selected" and not context_item_ids:
            raise WorkspaceProblem("Choose at least one notebook item for answer context.")
        if context_mode != "selected" and context_item_ids:
            raise WorkspaceProblem("Selected notebook items require selected context mode.")
        if use_saved_context and (context_mode or context_item_ids):
            raise WorkspaceProblem("Choose saved matter context OR legacy notebook context, not simultaneous modes.")
        if use_saved_context and snapshot_builder is None:
            raise WorkspaceProblem("Saved context requires authorized snapshot admission.")
        now = self._now()
        job_id = f"answer-job-{uuid.uuid4().hex}"
        question_message_id = f"message-{uuid.uuid4().hex}"
        selected_conversation_id = (conversation_id or "").strip() or None
        with self._lock, self.connection:
            # Serialize the idempotency lookup before creating a draft. Python's
            # sqlite context manager otherwise waits until the first INSERT to
            # begin its IMMEDIATE transaction, allowing two process-local
            # stores to observe the same missing key.
            self.connection.execute("BEGIN IMMEDIATE")
            check_authority()
            self.membership(matter_id, actor)
            if selected_conversation_id is None:
                prior_draft = self.connection.execute(
                    "SELECT * FROM workbench_answer_job WHERE actor_id=? AND matter_id=? "
                    "AND idempotency_key=? ORDER BY created_at,job_id LIMIT 1",
                    (actor, matter_id, idempotency_key),
                ).fetchone()
                if prior_draft is not None:
                    selected_conversation_id = str(prior_draft["conversation_id"])
                else:
                    conversation = self._create_conversation_locked(
                        matter_id,
                        "New conversation",
                        now=now,
                        actor_id=actor,
                    )
                    selected_conversation_id = conversation.conversation_id
            existing = self.connection.execute(
                "SELECT * FROM workbench_answer_job WHERE actor_id=? AND matter_id=? "
                "AND conversation_id=? AND idempotency_key=?",
                (actor, matter_id, selected_conversation_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                active = self.connection.execute(
                    "SELECT 1 FROM workbench_conversation c JOIN workbench_conversation_organization o ON o.conversation_id=c.conversation_id "
                    "WHERE c.matter_id=? AND c.conversation_id=? AND o.state='active'", (matter_id, selected_conversation_id)).fetchone()
                if active is None:
                    raise KeyError(selected_conversation_id)
                has_context = self.connection.execute('SELECT 1 FROM workbench_answer_context WHERE job_id=?', (existing['job_id'],)).fetchone() is not None
                if has_context != use_saved_context:
                    raise WorkspaceProblem('That request already belongs to a different context mode.')
                existing_scope = self.connection.execute(
                    "SELECT source_set_id FROM workbench_answer_source_scope WHERE job_id=?",
                    (existing["job_id"],),
                ).fetchone()
                if existing["question"] != value or (
                    existing_scope["source_set_id"] if existing_scope is not None else None
                ) != scope_id:
                    raise WorkspaceProblem(
                        "That answer request already belongs to a different question or source scope."
                    )
                existing_notebook = self.connection.execute(
                    "SELECT mode FROM workbench_answer_notebook_scope WHERE job_id=?",
                    (existing["job_id"],),
                ).fetchone()
                existing_mode = (
                    existing_notebook["mode"] if existing_notebook is not None else None
                )
                if existing_mode != context_mode:
                    raise WorkspaceProblem(
                        "That answer request already belongs to different notebook context."
                    )
                if context_mode == "selected":
                    existing_ids = tuple(
                        row["notebook_item_id"]
                        for row in self._rows(
                            "SELECT notebook_item_id FROM workbench_answer_notebook_scope_item "
                            "WHERE job_id=? ORDER BY ordinal",
                            (existing["job_id"],),
                        )
                    )
                    if existing_ids != context_item_ids:
                        raise WorkspaceProblem(
                            "That answer request already belongs to different notebook context."
                        )
                return self._answer_job(existing), False
            bound = self.connection.execute(
                "SELECT c.title,c.updated_at,(SELECT COUNT(*) FROM workbench_message existing "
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
                (selected_conversation_id, matter_id, actor),
            ).fetchone()
            if bound is None:
                raise KeyError(selected_conversation_id)
            active_answer = self.connection.execute(
                "SELECT 1 FROM workbench_answer_job WHERE conversation_id=? "
                "AND matter_id=? AND state IN ('queued','running') LIMIT 1",
                (selected_conversation_id, matter_id),
            ).fetchone()
            if active_answer is not None:
                raise WorkspaceProblem(
                    "This conversation already has an answer in progress."
                )
            active_research = self.connection.execute(
                "SELECT 1 FROM workbench_research_job WHERE conversation_id=? "
                "AND matter_id=? AND state IN ('queued','running') LIMIT 1",
                (selected_conversation_id, matter_id),
            ).fetchone()
            if active_research is not None:
                raise WorkspaceProblem(
                    "A broader investigation is still working in this conversation. "
                    "Wait for it to return before asking a follow-up."
                )
            if scope_id is not None:
                scope = self.connection.execute(
                    "SELECT 1 FROM workbench_source_set s "
                    "JOIN workbench_source_set_item i ON i.source_set_id=s.source_set_id "
                    "WHERE s.source_set_id=? AND s.matter_id=? LIMIT 1",
                    (scope_id, matter_id),
                ).fetchone()
                if scope is None:
                    raise WorkspaceProblem(
                        "That source set is empty or no longer available."
                    )
            if int(bound["message_count"]) == 0 and bound["title"] in {
                "Case review",
                "New conversation",
            }:
                self.connection.execute(
                    "UPDATE workbench_conversation SET title=?,updated_at=? "
                    "WHERE conversation_id=? AND matter_id=?",
                    (
                        self._automatic_conversation_title(value), self._next_edit_time(bound["updated_at"]),
                        selected_conversation_id,
                        matter_id,
                    ),
                )
            ordinal = int(
                self.connection.execute(
                    "SELECT COALESCE(MAX(ordinal),0)+1 FROM workbench_message "
                    "WHERE conversation_id=?",
                    (selected_conversation_id,),
                ).fetchone()[0]
            )
            self.connection.execute(
                "INSERT INTO workbench_message(message_id,conversation_id,ordinal,role,content,payload_json,created_at) "
                "VALUES (?,?,?,'user',?,'{}',?)",
                (question_message_id, selected_conversation_id, ordinal, value, now),
            )
            self.connection.execute(
                "INSERT INTO workbench_answer_job("
                "job_id,matter_id,conversation_id,actor_id,idempotency_key,question,"
                "question_message_id,state,stage,message,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,'queued','queued',?,?,?)",
                (
                    job_id,
                    matter_id,
                    selected_conversation_id,
                    actor,
                    idempotency_key,
                    value,
                    question_message_id,
                    "Waiting for earlier saved work to finish.",
                    now,
                    now,
                ),
            )
            if scope_id is not None:
                self.connection.execute(
                    "INSERT INTO workbench_answer_source_scope(job_id,matter_id,source_set_id) "
                    "VALUES (?,?,?)",
                    (job_id, matter_id, scope_id),
                )
            if context_mode is not None:
                self._snapshot_notebook_scope_locked(
                    matter_id,
                    job_id,
                    context_mode,
                    context_item_ids,
                    now,
                )
            if use_saved_context:
                from ..matter_context_repository import serialized
                snapshot = snapshot_builder()
                snapshot.update(job_id=job_id, conversation_id=selected_conversation_id, request_key=idempotency_key)
                encoded_snapshot = serialized(snapshot)
                if len(encoded_snapshot.encode('utf-8')) > 512 * 1024:
                    raise WorkspaceProblem('The complete submitted context exceeds its storage bound. Reduce the selection.')
                self.connection.execute('INSERT INTO workbench_answer_context VALUES (?,?,?)',
                                        (job_id, matter_id, encoded_snapshot))
            check_authority()
            self._append_answer_event_locked(
                job_id,
                state="queued",
                stage="queued",
                message="Request saved and queued.",
                created_at=now,
            )
            self._touch_conversation_locked(matter_id, selected_conversation_id)
            self.connection.execute(
                "UPDATE workbench_matter SET updated_at=? WHERE matter_id=?",
                (now, matter_id),
            )
            row = self.connection.execute(
                "SELECT * FROM workbench_answer_job WHERE job_id=?", (job_id,)
            ).fetchone()
        return self._answer_job(row), True
