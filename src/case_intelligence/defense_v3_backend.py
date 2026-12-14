"""A single synthetic matter for one v3 investigation. No path or URL comes from the model."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256

from .case_assistant_eval import EvalDocument, InMemoryEvalBackend
from .case_assistant_tools import AssistantToolError, SourcePage, SourceSummary
from .defense_v3_material import materialize
from .discovery_analysis import append_financial_results
from .discovery_forensics import inspect_artifact
from .flow_ledger import reconcile_flows
from .malware_scan import MalwareScanResult
from .movement_solver import solve_movement
from .production_delta import compare_productions


def digest(text):
    return sha256(text.encode()).hexdigest()


def passage_index(item):
    return [{"location": location, "sha256": digest(text)} for location, text in item.passages]


class _KnownBytes:
    """A digest fixture only for rendered test records and their exact nested members."""

    def __init__(self, material):
        self.permitted = {material.digest, *(sha256(data).hexdigest() for data in material.members)}

    def scan(self, path):
        if sha256(path.read_bytes()).hexdigest() not in self.permitted:
            raise ValueError("Unrecognized synthetic member")
        return MalwareScanResult("clean", "synthetic-digest")


class ScenarioBackend(InMemoryEvalBackend):
    actor = "synthetic-reviewer"

    def __init__(self, matter_id, records):
        self.materials, self.records = {}, {}
        self.reviews = []
        documents = []
        for row in records:
            item = materialize(row["data"])
            if item.digest != row["sha256"] or passage_index(item) != row["passages"]:
                raise ValueError("Synthetic source or passage changed")
            key = row["document_id"]
            if key in self.records:
                raise ValueError("Duplicate synthetic identifier")
            self.materials[key], self.records[key] = item, row
            pages = tuple(SourcePage(i, loc, text, item.digest, digest(text))
                          for i, (loc, text) in enumerate(item.passages, 1))
            if row.get("failed"):
                pages = ()
            summary = SourceSummary(key, row["name"], row["data"]["format"],
                                    "failed" if row.get("failed") else "ready", len(pages),
                                    bates=row.get("label", ""), status_detail=row.get("failed", ""))
            documents.append(EvalDocument(summary, pages))
        super().__init__(matter_id, documents)

    def authorize(self, matter_id, actor_id):
        return actor_id == self.actor and matter_id == self.matter_id

    def list_sources(self, matter_id, **options):
        if matter_id != self.matter_id:
            raise PermissionError("Wrong synthetic matter")
        return super().list_sources(matter_id, **options)

    def verify_original(self, matter_id, document_id):
        record = self.records.get(document_id)
        if matter_id != self.matter_id or not record or self.materials[document_id].digest != record["sha256"]:
            raise PermissionError("Original outside the synthetic matter")

    def read_source(self, matter_id, document_id, *, start_page=1, end_page=None):
        self.verify_original(matter_id, document_id)
        if self.records[document_id].get("failed"):
            raise AssistantToolError("Unreadable item. Report the coverage gap.")
        return super().read_source(matter_id, document_id, start_page=start_page, end_page=end_page)

    def search_discovery(self, matter_id, query, *, mode="hybrid", limit=20, offset=0, document_ids=None):
        if matter_id != self.matter_id:
            raise PermissionError("Wrong synthetic matter")
        result = super().search_discovery(matter_id, query, mode=mode, limit=limit, offset=offset,
                                          document_ids=document_ids)
        return replace(result, hits=tuple(replace(hit, excerpt_digest=digest(hit.excerpt)) for hit in result.hits))

    def _report(self, key):
        record, material = self.records[key], self.materials[key]
        if record.get("failed"):
            raise AssistantToolError("Synthetic record is unavailable")
        report = inspect_artifact(record["name"], material.raw, scanner=_KnownBytes(material))
        if report["sha256"] != record["sha256"] or report["status"] == "withheld":
            raise ValueError("Unverified benchmark material")
        return dict(**report, document_id=key, source_version_id=material.digest)

    def _production(self, keys):
        before, later = [], []
        for key in keys:
            record = self.records[key]
            if "delivery" in record:
                bucket = before if record["delivery"] == "first" else later
                bucket.append({k: record[k] for k in ("label", "document_id", "sha256", "delivery")})
        if not before or not later:
            raise ValueError("Both deliveries are required")
        return dict(compare_productions(before, later), occurrences=before + later, gaps=[])

    def trial_analysis(self, matter_id, name, *, document_ids, theory, witness):
        keys = sorted(self.records if document_ids is None else document_ids)
        if not keys:
            raise ValueError("Choose at least one record")
        for key in keys:
            self.verify_original(matter_id, key)
        if name == "compare_productions":
            result = self._production(keys)
        elif name == "inspect_artifact" and len(keys) == 1:
            result = self._report(keys[0])
        elif name in {"reconcile_flows", "solve_movement"}:
            reports = [self._report(key) for key in keys]
            if name == "reconcile_flows":
                result = reconcile_flows([], compiled=any("statement" in r or "interests" in r for r in reports))
                append_financial_results(result, reports)
            else:
                result = solve_movement([], observations=reports)
            for report in reports:
                result["gaps"].extend(f"{report['document_id']}: {gap}" for gap in report["gaps"])
        else:
            raise AssistantToolError("Unsupported synthetic review. Inspect the source records directly.")
        self.reviews.append((name, keys, result))
        return result
