"""Versioned, restartable synthesis of saved findings against original sources.

The DAG contains claim references, never summary-as-evidence citations. The
existing generation verifier is run against originals at both levels and when
reading saved nodes. JSON lives in the research job's transactional checkpoint.
"""
from __future__ import annotations

from copy import deepcopy
import json
import time
from typing import Callable

from .generation_errors import GenerationGroundingRejected
from .synthesis_receipts import (
    VERSION, POLICY, LEGACY_POLICY, LEGACY_FINDING_NOTICE as LEGACY_FINDING_NOTICE, digest, original,
    valid_claim, findings_from_passes, groups_for, node_spec, retained_parents, omitted_parents,
    validate_node, level_claims as level_claims, matter_inputs, validate_state, completion_receipt,
    upgrade_checkpoint, synthesis_answer as synthesis_answer, synthesis_notice as synthesis_notice,
    portable_hierarchy as portable_hierarchy,
)


def run_synthesis(question, passes, evidence, generator, checkpoint: Callable,
                  boundary: Callable, saved=None, *, now=time.time):
    if saved and (saved.get("version") not in {1, VERSION}
                  or saved.get("policy") != (LEGACY_POLICY if saved.get("version") == 1 else POLICY)):
        raise ValueError("Unknown hierarchical synthesis version or policy.")
    basis = digest({"passes": passes, "evidence": evidence})
    ledger = {item["support_token"]: item for item in evidence}
    findings, rejected = findings_from_passes(passes, ledger)
    if saved and saved.get("basis") == basis:
        state = deepcopy(saved)
    else:
        # New searches or source invalidation discard derived nodes, not spent
        # generation budget or the first-start deadline of this investigation.
        state = {"version": VERSION, "policy": dict(POLICY), "basis": basis,
                 "requests_spent": (saved or {}).get("requests_spent", 0),
                 "started_at": (saved or {}).get("started_at", now()),
                 "issue": [], "matter": [], "rejected_findings": rejected}
    validate_state(state, passes, evidence)
    if state["version"] == 1:
        upgrade_checkpoint(state, findings, ledger)
        validate_state(state, passes, evidence)
    state.update(stop_reason="running", partial=True, omitted_groups=[])
    checkpoint(state)

    for level in ("issue", "matter"):
        inputs = findings if level == "issue" else matter_inputs(state["issue"])
        groups = groups_for(inputs)
        for ordinal, claims in enumerate(groups[:POLICY["max_groups"]]):
            spec = node_spec(level, ordinal, claims)
            if ordinal < len(state[level]):
                continue
            boundary()
            if state["requests_spent"] >= POLICY["generation_requests"]:
                state["stop_reason"] = "generation_budget"
                break
            if now() - state["started_at"] >= POLICY["wall_seconds"]:
                state["stop_reason"] = "time_budget"
                break
            state["requests_spent"] += 1
            checkpoint(state)  # Charge before dispatch; interrupted calls stay spent.
            remaining = POLICY["characters_per_call"]
            packet = []
            for index, token in enumerate(spec["support_tokens"], 1):
                item = original(token, ledger, f"S{index}")
                if len(item.excerpt) > remaining:
                    break
                packet.append(item)
                remaining -= len(item.excerpt)
            if len(packet) != len(spec["support_tokens"]):
                # Never drop some of a claim's support to squeeze in a packet.
                state["stop_reason"] = "character_budget"
                break
            context = json.dumps({"task": synthesis_instructions(level), "derived_findings_not_evidence": [
                {"text": claim["text"], "original_sources": [
                    f"S{spec['support_tokens'].index(token) + 1}" for token in claim["support_tokens"]]}
                for claim in claims]}, ensure_ascii=False)
            try:
                answer = generator.answer(
                    question, tuple(packet), working_context=context)
            except GenerationGroundingRejected:
                answer = None
            boundary()
            node = {**spec, "state": "gap", "claims": [],
                    "omitted_claims": answer.omitted_claims if answer else len(claims)}
            if answer and answer.answerable:
                accepted = list(answer.claims)
                limitation = answer.source_limitation if answer.verification_notice else answer.limitation
                if limitation and limitation.evidence_ids:
                    accepted.append(limitation)
                for claim in accepted:
                    value = {"text": claim.text,
                             "support_tokens": [spec["support_tokens"][int(identifier[1:]) - 1]
                                                for identifier in claim.evidence_ids],
                             "parents": []}
                    if valid_claim(value, ledger):
                        value["parents"] = retained_parents(value, claims)
                        node["claims"].append(value)
                    else:
                        node["omitted_claims"] += 1
                if node["claims"]:
                    node["state"] = "complete"
            node["omitted_parents"] = omitted_parents(node["claims"], claims)
            validate_node(node, spec, ledger, claims)
            state[level].append(node)
            checkpoint(state)
        state["omitted_groups"].extend(f"{level}{i + 1}" for i in range(len(state[level]), len(groups)))
        if state["stop_reason"] != "running":
            if level == "issue":
                state["omitted_groups"].append("matter_pending_issue_completion")
            break
    if state["stop_reason"] == "running":
        state["stop_reason"] = "group_budget" if state["omitted_groups"] else "completed"
    state.update(completion_receipt(state, findings, ledger))
    validate_state(state, passes, evidence, final=True)
    checkpoint(state)
    return state


def synthesis_instructions(level):
    """Keep stage instructions separate from the complete generator question."""
    instruction = ("Develop an issue-level section from the saved findings." if level == "issue" else
                   "Develop a matter-level section from the issue summaries.")
    return (instruction + " Retain supporting AND competing accounts with separate original citations; "
            "do not reconcile a contradiction without source support. Identify unresolved questions.")
