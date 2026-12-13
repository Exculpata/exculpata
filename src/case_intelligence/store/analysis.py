"""Review map runs, findings and their source references."""
from __future__ import annotations

import re
import sqlite3
import uuid
from typing import Mapping, Sequence

from ..store_records import (
    AnalysisRunRecord,
    ReviewFindingRecord,
    ReviewFindingReferenceRecord,
    WorkspaceProblem,
)

_ANALYSIS_RESTART_MESSAGE = (
    "The review map refresh was interrupted by an application restart. "
    "Select Refresh review map to retry. Existing review decisions are unchanged."
)


class AnalysisStoreMixin:
    @staticmethod
    def _analysis_run(row: sqlite3.Row) -> AnalysisRunRecord:
        values = dict(row)
        for name in (
            "source_count",
            "unit_count",
            "entity_count",
            "finding_count",
            "capped",
        ):
            values[name] = int(values[name])
        return AnalysisRunRecord(**values)

    @staticmethod
    def _review_finding(row: sqlite3.Row) -> ReviewFindingRecord:
        values = dict(row)
        values["active"] = int(values["active"])
        return ReviewFindingRecord(**values)

    @staticmethod
    def _review_finding_reference(
        row: sqlite3.Row,
    ) -> ReviewFindingReferenceRecord:
        values = dict(row)
        values["ordinal"] = int(values["ordinal"])
        values["unit_number"] = int(values["unit_number"])
        return ReviewFindingReferenceRecord(**values)

    def recover_running_analysis_runs(self) -> int:
        """Make abandoned synchronous review-map work retryable on startup."""

        now = self._now()
        with self._lock, self.connection:
            return self.connection.execute(
                "UPDATE workbench_analysis_run SET state='failed',message=?,finished_at=? "
                "WHERE state='running' AND matter_id IN (SELECT matter_id FROM workbench_matter_lifecycle WHERE state='active')",
                (_ANALYSIS_RESTART_MESSAGE, now),
            ).rowcount

    def start_analysis_run(self, matter_id: str, actor_id: str) -> AnalysisRunRecord:
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        now = self._now()
        analysis_id = f"analysis-{uuid.uuid4().hex}"
        with self._immediate():
            self.membership(matter_id, actor)
            self.connection.execute(
                "INSERT INTO workbench_analysis_run("
                "analysis_id,matter_id,requested_by,state,created_at) "
                "VALUES (?,?,?,'running',?)",
                (analysis_id, matter_id, actor, now),
            )
            row = self._one("SELECT * FROM workbench_analysis_run WHERE analysis_id=?", (analysis_id,))
        if row is None:
            raise RuntimeError("analysis run creation did not persist")
        return self._analysis_run(row)

    def complete_analysis_run(
        self,
        analysis_id: str,
        matter_id: str,
        actor_id: str,
        *,
        source_count: int,
        unit_count: int,
        entity_count: int,
        capped: bool,
        findings: Sequence[Mapping[str, object]],
    ) -> AnalysisRunRecord:
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        if not re.fullmatch(r"analysis-[0-9a-f]{32}", analysis_id):
            raise KeyError(analysis_id)
        if min(source_count, unit_count, entity_count) < 0:
            raise ValueError("invalid analysis counts")
        prepared: list[
            tuple[str, str, str, str, tuple[tuple[object, ...], ...]]
        ] = []
        for finding in findings:
            kind = str(finding.get("kind", ""))
            if kind not in {"comparison", "contradiction"}:
                raise ValueError("invalid review finding kind")
            signature = str(finding.get("signature", ""))
            if not re.fullmatch(r"[0-9a-f]{64}", signature):
                raise ValueError("invalid review finding signature")
            title = self._derived_text(
                str(finding.get("title", "")), label="Finding title", maximum=200
            )
            summary = self._derived_text(
                str(finding.get("summary", "")),
                label="Finding summary",
                maximum=4_000,
                multiline=True,
            )
            references = finding.get("references")
            if not isinstance(references, Sequence) or isinstance(references, (str, bytes)):
                raise ValueError("review finding references are invalid")
            prepared_references: list[tuple[object, ...]] = []
            for ordinal, reference in enumerate(references, 1):
                if not isinstance(reference, Mapping):
                    raise ValueError("review finding reference is invalid")
                document_id = self._source_document_id(
                    str(reference.get("document_id", ""))
                )
                source_version_id = str(reference.get("source_version_id", ""))
                chunk_id = str(reference.get("chunk_id", ""))
                excerpt_digest = str(reference.get("excerpt_digest", ""))
                support_token = str(reference.get("support_token", ""))
                unit_number = reference.get("unit_number", 0)
                if (
                    not re.fullmatch(r"[0-9a-f]{32}", source_version_id)
                    or not re.fullmatch(r"chunk-[1-9][0-9]{0,8}", chunk_id)
                    or not re.fullmatch(r"[0-9a-f]{64}", excerpt_digest)
                    or not re.fullmatch(r"[0-9a-f]{40}", support_token)
                    or isinstance(unit_number, bool)
                    or not isinstance(unit_number, int)
                    or unit_number <= 0
                ):
                    raise ValueError("review finding reference identity is invalid")
                prepared_references.append(
                    (
                        ordinal,
                        document_id,
                        source_version_id,
                        self._safe_text(
                            str(reference.get("source_name", "")),
                            label="Finding source",
                            maximum=2_048,
                        ),
                        self._safe_text(
                            str(reference.get("location", "")),
                            label="Finding source location",
                            maximum=200,
                        ),
                        unit_number,
                        chunk_id,
                        excerpt_digest,
                        self._source_text(
                            str(reference.get("excerpt", "")),
                            label="Finding excerpt",
                            maximum=6_000,
                            multiline=True,
                        ),
                        support_token,
                    )
                )
            if not 2 <= len(prepared_references) <= 10:
                raise ValueError("review findings require two to ten source references")
            prepared.append(
                (kind, signature, title, summary, tuple(prepared_references))
            )
        now = self._now()
        with self._lock, self.connection:
            self.membership(matter_id, actor)
            run = self._one(
                "SELECT state FROM workbench_analysis_run "
                "WHERE analysis_id=? AND matter_id=?",
                (analysis_id, matter_id),
            )
            if run is None or run["state"] != "running":
                raise KeyError(analysis_id)
            self.connection.execute(
                "UPDATE workbench_review_finding SET active=0,updated_by=?,updated_at=? "
                "WHERE matter_id=?",
                (actor, now, matter_id),
            )
            active_ids: list[str] = []
            for kind, signature, title, summary, references in prepared:
                existing = self._one(
                    "SELECT finding_id FROM workbench_review_finding "
                    "WHERE matter_id=? AND kind=? AND signature=?",
                    (matter_id, kind, signature),
                )
                if existing is None:
                    finding_id = f"review-finding-{uuid.uuid4().hex}"
                    self.connection.execute(
                        "INSERT INTO workbench_review_finding("
                        "finding_id,matter_id,kind,signature,title,summary,status,active,"
                        "created_by,created_at,updated_by,updated_at) "
                        "VALUES (?,?,?,?,?,?,'suggested',1,?,?,?,?)",
                        (finding_id, matter_id, kind, signature, title, summary, actor, now, actor, now),
                    )
                else:
                    finding_id = str(existing["finding_id"])
                    self.connection.execute(
                        "UPDATE workbench_review_finding SET title=?,summary=?,active=1,"
                        "updated_by=?,updated_at=? WHERE matter_id=? AND finding_id=?",
                        (title, summary, actor, now, matter_id, finding_id),
                    )
                    self.connection.execute(
                        "DELETE FROM workbench_review_finding_reference "
                        "WHERE matter_id=? AND finding_id=?",
                        (matter_id, finding_id),
                    )
                active_ids.append(finding_id)
                self.connection.executemany(
                    "INSERT INTO workbench_review_finding_reference("
                    "reference_id,finding_id,matter_id,ordinal,document_id,source_version_id,"
                    "source_name,location,unit_number,chunk_id,excerpt_digest,excerpt,"
                    "support_token,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        (
                            f"review-reference-{uuid.uuid4().hex}",
                            finding_id,
                            matter_id,
                            *reference,
                            now,
                        )
                        for reference in references
                    ],
                )
            self.connection.execute(
                "UPDATE workbench_analysis_run SET state='complete',source_count=?,"
                "unit_count=?,entity_count=?,finding_count=?,capped=?,message=?,finished_at=? "
                "WHERE analysis_id=? AND matter_id=?",
                (
                    source_count,
                    unit_count,
                    entity_count,
                    len(active_ids),
                    int(capped),
                    (
                        "Review map refreshed within bounded scan limits."
                        if capped
                        else "Review map refreshed."
                    ),
                    now,
                    analysis_id,
                    matter_id,
                ),
            )
            row = self._one("SELECT * FROM workbench_analysis_run WHERE analysis_id=?", (analysis_id,))
        if row is None:
            raise RuntimeError("analysis run completion did not persist")
        return self._analysis_run(row)

    def fail_analysis_run(
        self, analysis_id: str, matter_id: str, message: str
    ) -> None:
        value = self._safe_text(
            message,
            label="Analysis failure",
            maximum=500,
            required=False,
        )
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute(
                "UPDATE workbench_analysis_run SET state='failed',message=?,finished_at=? "
                "WHERE analysis_id=? AND matter_id=? AND state='running'",
                (value, now, analysis_id, matter_id),
            )

    def latest_analysis_run(self, matter_id: str) -> AnalysisRunRecord | None:
        row = self._one(
            "SELECT * FROM workbench_analysis_run WHERE matter_id=? "
            "ORDER BY created_at DESC,analysis_id DESC LIMIT 1",
            (matter_id,),
        )
        return self._analysis_run(row) if row is not None else None

    def review_findings(
        self, matter_id: str, *, kind: str = ""
    ) -> tuple[ReviewFindingRecord, ...]:
        if kind and kind not in {"comparison", "contradiction"}:
            raise ValueError("invalid review finding kind")
        parameters: tuple[object, ...] = (matter_id, kind) if kind else (matter_id,)
        condition = " AND kind=?" if kind else ""
        rows = self._rows(
            "SELECT * FROM workbench_review_finding WHERE matter_id=? AND active=1"
            + condition
            + " ORDER BY CASE status WHEN 'confirmed' THEN 0 WHEN 'needs_review' THEN 1 "
            "WHEN 'suggested' THEN 2 ELSE 3 END,updated_at DESC,finding_id",
            parameters,
        )
        return tuple(self._review_finding(row) for row in rows)

    def review_finding_references(
        self, matter_id: str, finding_id: str
    ) -> tuple[ReviewFindingReferenceRecord, ...]:
        if not re.fullmatch(r"review-finding-[0-9a-f]{32}", finding_id):
            raise KeyError(finding_id)
        rows = self._rows(
            "SELECT * FROM workbench_review_finding_reference "
            "WHERE matter_id=? AND finding_id=? ORDER BY ordinal",
            (matter_id, finding_id),
        )
        return tuple(self._review_finding_reference(row) for row in rows)

    def update_review_finding_status(
        self, matter_id: str, finding_id: str, status: str, actor_id: str
    ) -> ReviewFindingRecord:
        if status not in {"suggested", "confirmed", "needs_review", "dismissed"}:
            raise WorkspaceProblem("Choose a valid review status.")
        if not re.fullmatch(r"review-finding-[0-9a-f]{32}", finding_id):
            raise KeyError(finding_id)
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        now = self._now()
        with self._lock, self.connection:
            self.membership(matter_id, actor)
            changed = self.connection.execute(
                "UPDATE workbench_review_finding SET status=?,updated_by=?,updated_at=? "
                "WHERE matter_id=? AND finding_id=? AND active=1",
                (status, actor, now, matter_id, finding_id),
            ).rowcount
            if not changed:
                raise KeyError(finding_id)
            row = self._one(
                "SELECT * FROM workbench_review_finding "
                "WHERE matter_id=? AND finding_id=?",
                (matter_id, finding_id),
            )
        if row is None:
            raise KeyError(finding_id)
        return self._review_finding(row)
