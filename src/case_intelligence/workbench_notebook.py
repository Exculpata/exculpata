"""Save verified answer and source references and compute reviewer suggestions."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Mapping, Sequence
from urllib.parse import parse_qs, urlparse
from .matter_analysis import MAX_ANALYSIS_UNITS, analyze_candidates
from .upload_contracts import is_media_type
from .pilot_records import PilotDocument
from .pilot_uploads import PilotStore
from .retrieval_candidates import Candidate
from .store_records import MatterRecord, NotebookItemRecord, NotebookReferenceRecord, WorkspaceProblem


_DATE_REFERENCE = re.compile(
    r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"\s+[0-3]?\d(?:st|nd|rd|th)?(?:,?\s+\d{4})?\b|"
    r"\b(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])/(?:\d{2}|\d{4})\b"
)

_PERSON_REFERENCE = re.compile(
    r"\b(?:Officer|Detective|Det\.|Agent|Sergeant|Sgt\.|Lieutenant|Lt\.|"
    r"Captain|Capt\.|Dr\.|Mr\.|Mrs\.|Ms\.|Judge|Attorney)\s+"
    r"[A-Z][A-Za-z'’-]{1,40}(?:\s+[A-Z][A-Za-z'’-]{1,40}){0,2}\b"
)

_PLACE_REFERENCE = re.compile(
    r"\b(?:at|near|inside|outside|located at|arrived at)\s+(?:the\s+)?"
    r"(?P<place>[A-Z][A-Za-z0-9'’.-]{1,40}(?:\s+(?:[A-Z][A-Za-z0-9'’.-]{1,40}|"
    r"Street|Road|Avenue|Boulevard|Drive|Lane|Park|Center|Hospital|School|Station)){0,3})"
)


class NotebookActions:
    def notebook_reference_from_support(
        self, matter: MatterRecord, token: str, *, store: PilotStore | None = None
    ) -> dict[str, object]:
        document, units, index = self._find_support(matter, token, store=store)
        unit = units[index]
        candidate = self._candidate(matter, document, unit, index + 1)
        location = candidate.citation
        if token not in self._support_tokens(candidate):
            from .workbench_assistant_search import secondary_note_candidate
            store = store if store is not None else self.source_store(matter)
            candidate = secondary_note_candidate(self, matter, store, document, token, unit.number)
            if candidate is None or candidate.text != unit.text or candidate.excerpt_digest != unit.excerpt_digest:
                raise KeyError(token)
            location = candidate.location_label or candidate.citation
        self._citation(matter, candidate, store=store)
        return {
            "document_id": candidate.document_id,
            "source_version_id": candidate.source_version_id,
            "source_name": candidate.source_name,
            "location": location,
            "unit_number": unit.number,
            "chunk_id": candidate.chunk_id,
            "excerpt_digest": candidate.excerpt_digest,
            "excerpt": candidate.text[:6_000],
            "support_token": token,
        }

    def available_notebook_support_tokens(
        self,
        matter: MatterRecord,
        references: Sequence[NotebookReferenceRecord],
    ) -> frozenset[str]:
        store = self.source_store(matter)
        by_document: dict[str, list[NotebookReferenceRecord]] = {}
        for reference in references:
            by_document.setdefault(reference.document_id, []).append(reference)
        available: set[str] = set()
        for document_id, expected in by_document.items():
            try:
                document = store.get(document_id)
            except KeyError:
                continue
            units = document.parsed_units() if document.state == "ready" else ()
            for reference in expected:
                if reference.chunk_id.startswith(("img-p", "attachment-")):
                    from .workbench_assistant_search import secondary_note_candidate
                    selected = secondary_note_candidate(
                        self, matter, store, document, reference.support_token, reference.unit_number
                    )
                    if (selected and selected.chunk_id == reference.chunk_id
                            and selected.source_version_id == reference.source_version_id
                            and selected.excerpt_digest == reference.excerpt_digest):
                        available.add(reference.support_token)
                    continue
                try:
                    ordinal = int(reference.chunk_id.removeprefix("chunk-"))
                except ValueError:
                    continue
                if not 1 <= ordinal <= len(units):
                    continue
                unit = units[ordinal - 1]
                candidate = self._candidate(matter, document, unit, ordinal)
                if (
                    document.version_id == reference.source_version_id
                    and unit.number == reference.unit_number
                    and unit.excerpt_digest == reference.excerpt_digest
                    and reference.support_token in self._support_tokens(candidate)
                ):
                    available.add(reference.support_token)
        return frozenset(available)

    @staticmethod
    def _citation_support_token(value: object) -> str:
        if not isinstance(value, Mapping):
            raise KeyError("citation")
        href = value.get("href")
        if not isinstance(href, str):
            raise KeyError("citation")
        tokens = parse_qs(urlparse(href).query).get("support", [])
        if len(tokens) != 1 or not re.fullmatch(r"[0-9a-f]{40}", tokens[0]):
            raise KeyError("citation")
        return tokens[0]

    @staticmethod
    def _notebook_title(value: str, maximum: int = 120) -> str:
        title = " ".join(value.split()).strip()
        if len(title) <= maximum:
            return title
        shortened = title[: maximum - 1].rstrip()
        if " " in shortened:
            shortened = shortened.rsplit(" ", 1)[0].rstrip(".,;:!?-")
        return (shortened or title[: maximum - 1]).rstrip() + "…"

    def save_answer_to_notebook(
        self,
        matter: MatterRecord,
        actor_id: str,
        conversation_id: str,
        message_id: str,
        claim_index: int,
        *,
        citation_index: int | None = None,
    ) -> tuple[NotebookItemRecord, bool]:
        self.workspace.membership(matter.matter_id, actor_id)
        with self.source_store(matter).mutation_guard(), self.workspace._lock:
            self.workspace.membership(matter.matter_id, actor_id)
            return self._save_answer_to_notebook(matter, actor_id, conversation_id,
                message_id, claim_index, citation_index=citation_index)

    def _answer_claim(self, matter: MatterRecord, conversation_id: str, message_id: str,
                      claim_index: int) -> Mapping[str, object]:
        """One verified claim of a saved generated answer, or KeyError."""
        messages = self.workspace.messages(matter.matter_id, conversation_id)
        message = next(
            (
                item
                for item in messages
                if item.message_id == message_id and item.role == "assistant"
            ),
            None,
        )
        if message is None or message.payload.get("kind") != "generated":
            raise KeyError(message_id)
        claims = message.payload.get("claims")
        if not isinstance(claims, list) or not 0 <= claim_index < len(claims):
            raise KeyError(str(claim_index))
        claim = claims[claim_index]
        if not isinstance(claim, Mapping) or not isinstance(claim.get("text"), str):
            raise KeyError(str(claim_index))
        return claim

    def _verified_answer_units(self, matter: MatterRecord, citations: Sequence[Mapping[str, object]]):
        """One bounded check of saved citations, returning their current units; all or nothing."""
        from .report_materials import resolve_saved_answer_units

        values = []
        for citation in citations:
            token = self._citation_support_token(citation)
            if citation.get("support_token") not in (None, "", token):
                raise WorkspaceProblem("The saved answer has conflicting source support. Ask the question again in a new conversation.")
            values.append({**citation, "support_token": token})
        return resolve_saved_answer_units(self, matter, values)

    def _answer_claim_passages(self, matter: MatterRecord, conversation_id: str, message_id: str,
                               claim_index: int):
        """The claim's distinct cited passages (up to 12) for discovery.

        Call under the source mutation guard and the workspace lock. Any changed
        or unavailable passage refuses the whole claim.
        """
        claim = self._answer_claim(matter, conversation_id, message_id, claim_index)
        citations = claim.get("citations")
        if not isinstance(citations, list) or not citations:
            raise WorkspaceProblem("That answer passage no longer has source support.")
        selected, tokens = [], set()
        for citation in citations:
            if not isinstance(citation, Mapping):
                raise WorkspaceProblem("The cited passages changed or are unavailable, so nothing was suggested.")
            token = self._citation_support_token(citation)
            if token not in tokens and len(selected) < 12:
                tokens.add(token)
                selected.append(citation)
        try:
            units = self._verified_answer_units(matter, selected)
        except WorkspaceProblem as exc:
            raise WorkspaceProblem("The cited passages changed or are unavailable, so nothing was suggested.") from exc
        passages, seen = [], set()
        for _reference, document, unit, ordinal in units:
            key = (document.document_id, ordinal)
            if key in seen:
                continue
            seen.add(key)
            passages.append((
                dict(document_id=document.document_id, source_version_id=document.version_id,
                     unit_ordinal=ordinal, unit_digest=hashlib.sha256(unit.text.encode()).hexdigest()),
                (unit.text, self._discovery_reference(matter, document, unit, ordinal)),
            ))
        return passages

    @staticmethod
    def _suggestion_basis(passages, proposal) -> str:
        """Names a proposal: the exact passages read and what it would create.

        The proposal holds the extractor version and each occurrence's key,
        label and kind, so a revised extractor cannot change what Add creates.
        """
        return hashlib.sha256(json.dumps([
            [[unit["document_id"], unit["source_version_id"], unit["unit_ordinal"], unit["unit_digest"]]
             for unit, _loaded in passages], proposal], separators=(",", ":")).encode()).hexdigest()

    def preview_answer_claim_suggestions(
        self, matter: MatterRecord, actor_id: str, conversation_id: str, message_id: str,
        claim_index: int,
    ) -> dict[str, object]:
        """What suggesting from a claim's cited passages would add; nothing is written."""
        self.workspace.membership(matter.matter_id, actor_id)
        with self.source_store(matter).mutation_guard(), self.workspace._lock:
            self.workspace.membership(matter.matter_id, actor_id)
            passages = self._answer_claim_passages(matter, conversation_id, message_id, claim_index)
            found, proposal, failed = self.entity_discovery(matter).preview_passages(matter.matter_id, actor_id, passages)
        return {"items": [{"label": label, "kind": kind, "count": count} for label, kind, count in found],
                "basis": self._suggestion_basis(passages, proposal), "failed": failed,
                "passages": [f"{loaded[1]['source_name']} · {loaded[1]['location']}" for _unit, loaded in passages]}

    def suggest_from_answer_claim(
        self, matter: MatterRecord, actor_id: str, conversation_id: str, message_id: str,
        claim_index: int, basis: str, *, record=None,
    ) -> dict[str, object]:
        """Add the previewed suggestions from a verified claim's cited passages.

        Runs the deterministic extractor that discovery uses on the cited
        passages, as the reviewer, in one transaction. New identities stay
        Suggested and record that they came from an answer; occurrences that
        discovery already suggested are not added again. The basis binds the
        passages and the exact occurrences previewed: if either changed since,
        nothing is written. record(added, passages), when given, runs inside the
        same transaction, so an audit event commits with the suggestions.
        """
        self.workspace.membership(matter.matter_id, actor_id)
        with self.source_store(matter).mutation_guard(), self.workspace._lock:
            self.workspace.membership(matter.matter_id, actor_id)
            passages = self._answer_claim_passages(matter, conversation_id, message_id, claim_index)

            def expect(proposal):
                # Checked inside the write transaction, so no other writer can interleave.
                if not hmac.compare_digest(str(basis), self._suggestion_basis(passages, proposal)):
                    raise WorkspaceProblem("The cited passages or their suggestions changed since the preview. Review the suggestions again.")
            added, kinds, failed = self.entity_discovery(matter).suggest_from_passages(
                matter.matter_id, actor_id, passages, expect=expect,
                record=(lambda count, _kinds: record(count, len(passages))) if record is not None else None)
        return {"added": added, "dates": kinds.count("date"), "passages": len(passages), "failed": failed}

    def _saved_answer_references(
        self, matter: MatterRecord, citations: Sequence[Mapping[str, object]],
        *, notebook_preview: bool = False, source_navigation: bool = False, source_windows=None,
    ) -> tuple[dict[str, object], ...]:
        from .report_materials import resolve_saved_answer_references

        values = []
        for citation in citations:
            token = self._citation_support_token(citation)
            if citation.get("support_token") not in (None, "", token):
                raise WorkspaceProblem("The saved answer has conflicting source support. Ask the question again in a new conversation.")
            values.append({**citation, "support_token": token})
        return resolve_saved_answer_references(self, matter, values,
            notebook_preview=notebook_preview, source_navigation=source_navigation, source_windows=source_windows)

    def _save_answer_to_notebook(
        self,
        matter: MatterRecord,
        actor_id: str,
        conversation_id: str,
        message_id: str,
        claim_index: int,
        *,
        citation_index: int | None = None,
    ) -> tuple[NotebookItemRecord, bool]:
        claim = self._answer_claim(matter, conversation_id, message_id, claim_index)
        citations = claim.get("citations")
        if not isinstance(citations, list) or not citations:
            raise WorkspaceProblem("That answer passage no longer has source support.")
        if citation_index is None:
            selected_citations = citations[:12]
            references = self._saved_answer_references(matter, selected_citations,
                notebook_preview=True)
            body = str(claim["text"])
            title = self._notebook_title(body)
            status = "suggested"
            origin = "answer"
            dedupe = f"answer:{message_id}:{claim_index}"
            item_type = "fact"
        else:
            if not 0 <= citation_index < len(citations):
                raise KeyError(str(citation_index))
            selected_citations = [citations[citation_index]]
            references = self._saved_answer_references(matter, selected_citations,
                notebook_preview=True)
            reference = references[0]
            body = str(reference["excerpt"])
            title = self._notebook_title(
                f"{reference['source_name']} · {reference['location']}"
            )
            status = "needs_review"
            origin = "citation"
            dedupe = f"citation:{message_id}:{claim_index}:{citation_index}"
            item_type = "note"
        return self.workspace.create_notebook_item(
            matter.matter_id,
            actor_id,
            item_type=item_type,
            status=status,
            title=title,
            body=body,
            origin=origin,
            source_conversation_id=conversation_id,
            source_message_id=message_id,
            dedupe_key=dedupe,
            references=references,
        )

    @staticmethod
    def source_note_basis(document: PilotDocument) -> str:
        """Fingerprint the displayed extraction without introducing stored state."""
        units = document.parsed_units() if document.state == "ready" else ()
        return hashlib.sha256(json.dumps([
            document.version_id,
            [(unit.number, unit.excerpt_digest, unit.start_ms, unit.end_ms,
              unit.line_start, unit.line_end) for unit in units],
        ], separators=(",", ":")).encode()).hexdigest()

    def save_source_note(
        self, matter: MatterRecord, actor_id: str, token: str, *,
        source_version_id: str, source_basis: str, body: str, request_key: str,
        unit_number: int = 1, start_ms: int = 0,
    ) -> tuple[NotebookItemRecord, bool]:
        """Capture a human note against a currently available canonical source unit."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", request_key):
            raise WorkspaceProblem("Reload the source before saving this note.")
        if not body.strip():
            raise WorkspaceProblem("Write a note before saving it.")
        store = self.source_store(matter)
        with store.mutation_guard(), self.workspace._lock:
            self.workspace.membership(matter.matter_id, actor_id)
            document = store.get_by_action_token(token)
            if document.version_id != source_version_id or document.state != "ready":
                raise WorkspaceProblem("This source changed or is unavailable. Reload it before saving your note.")
            if source_basis != self.source_note_basis(document):
                raise WorkspaceProblem("The source text changed while you were writing. Reload and check the source before saving your note.")
            units = document.parsed_units()
            if is_media_type(document.media_type):
                index = next((index for index, candidate in enumerate(units)
                    if int(candidate.start_ms if candidate.start_ms is not None else candidate.line_start or 0)
                    <= start_ms < int(candidate.end_ms if candidate.end_ms is not None else candidate.line_end or 0)), None)
                if index is None:
                    raise WorkspaceProblem("Choose a transcribed playback position before saving a source-linked note.")
            else:
                index = unit_number - 1
                if not 0 <= index < len(units):
                    raise WorkspaceProblem("Choose an available source page before saving your note.")
            candidate = self._candidate(matter, document, units[index], index + 1)
            support = self._citation(matter, candidate).support_token
            reference = self.notebook_reference_from_support(matter, support)
            # A draft identity belongs to one author. Reusing it with changed
            # content or source must not silently create or overwrite a note.
            digest = hashlib.sha256(json.dumps([actor_id, request_key]).encode()).hexdigest()
            item, created = self.workspace.create_notebook_item(
                matter.matter_id, actor_id, item_type="note", status="needs_review",
                title=self._notebook_title(body), body=body, origin="manual",
                dedupe_key=f"manual-source:{digest}", references=(reference,),
            )
            if not created:
                references = self.workspace.notebook_references(matter.matter_id, actor_id, item.item_id)
                normalized_body = self.workspace._derived_text(
                    body, label="Notebook details", maximum=20_000, required=False, multiline=True)
                if (item.origin != "manual" or item.body != normalized_body
                        or len(references) != 1 or references[0].support_token != support):
                    raise WorkspaceProblem("This draft was already saved with different text or source support. Start a new note to save these changes.")
            return item, created

    def save_support_to_notebook(
        self, matter: MatterRecord, actor_id: str, token: str
    ) -> tuple[NotebookItemRecord, bool]:
        reference = self.notebook_reference_from_support(matter, token)
        return self.workspace.create_notebook_item(
            matter.matter_id,
            actor_id,
            item_type="note",
            status="needs_review",
            title=self._notebook_title(
                f"{reference['source_name']} · {reference['location']}"
            ),
            body=str(reference["excerpt"]),
            origin="citation",
            dedupe_key=f"support:{token}",
            references=(reference,),
        )

    @staticmethod
    def _suggestion_context(text: str, start: int, end: int) -> str:
        left = max(text.rfind(".", 0, start), text.rfind("\n", 0, start))
        right_candidates = [
            position for position in (text.find(".", end), text.find("\n", end))
            if position >= 0
        ]
        right = min(right_candidates) + 1 if right_candidates else min(len(text), end + 240)
        context = " ".join(text[left + 1 : right].split()).strip()
        if len(context) > 500:
            context = context[:499].rstrip() + "…"
        return context

    def suggest_notebook_references(
        self,
        matter: MatterRecord,
        actor_id: str,
        *,
        source_set_id: str | None = None,
        maximum: int = 75,
        candidates_override: Sequence[Candidate] | None = None,
    ) -> dict[str, int | bool]:
        self.workspace.membership(matter.matter_id, actor_id)
        document_ids = (
            self.workspace.source_set_document_ids(matter.matter_id, source_set_id)
            if source_set_id
            else None
        )
        candidates = (
            tuple(candidates_override)
            if candidates_override is not None
            else self._candidates(matter, document_ids, maximum=2_501)
        )
        created_count = 0
        matched_count = 0
        scanned_units = 0
        seen: set[str] = set()
        capped = False
        for candidate in candidates:
            if scanned_units >= 2_500 or created_count >= maximum:
                capped = True
                break
            scanned_units += 1
            text = candidate.text[:6_000]
            reference = {
                "document_id": candidate.document_id,
                "source_version_id": candidate.source_version_id,
                "source_name": candidate.source_name,
                "location": candidate.citation,
                "unit_number": candidate.page_number,
                "chunk_id": candidate.chunk_id,
                "excerpt_digest": candidate.excerpt_digest,
                "excerpt": text,
                "support_token": self._support_token(candidate),
            }
            matches: list[tuple[str, str, re.Match[str]]] = []
            matches.extend(("date", match.group(0), match) for match in _DATE_REFERENCE.finditer(text))
            matches.extend(("person", match.group(0), match) for match in _PERSON_REFERENCE.finditer(text))
            matches.extend(("place", match.group("place"), match) for match in _PLACE_REFERENCE.finditer(text))
            matches.sort(key=lambda value: value[2].start())
            for item_type, raw_title, match in matches:
                title = " ".join(raw_title.split()).strip(" ,.;:")
                key_value = re.sub(r"[^a-z0-9]+", "-", title.casefold()).strip("-")
                dedupe = f"extraction:{item_type}:{key_value}"[:200]
                if not key_value or dedupe in seen:
                    continue
                seen.add(dedupe)
                matched_count += 1
                _, created = self.workspace.create_notebook_item(
                    matter.matter_id,
                    actor_id,
                    item_type=item_type,
                    status="suggested",
                    title=self._notebook_title(title),
                    body=self._suggestion_context(text, match.start(), match.end()),
                    date_label=title if item_type == "date" else "",
                    origin="extraction",
                    dedupe_key=dedupe,
                    references=(reference,),
                )
                if created:
                    created_count += 1
                if created_count >= maximum:
                    capped = True
                    break
        return {
            "created": created_count,
            "matched": matched_count,
            "scanned_units": scanned_units,
            "capped": capped,
        }

    def run_review_analysis(
        self, matter: MatterRecord, actor_id: str
    ):
        run = self.workspace.start_analysis_run(matter.matter_id, actor_id)
        try:
            candidates = self._candidates(
                matter, maximum=MAX_ANALYSIS_UNITS + 1
            )
            result = analyze_candidates(
                candidates,
                support_token=self._support_token,
            )
            suggestions = self.suggest_notebook_references(
                matter,
                actor_id,
                maximum=250,
                candidates_override=candidates[:MAX_ANALYSIS_UNITS],
            )
            completed = self.workspace.complete_analysis_run(
                run.analysis_id,
                matter.matter_id,
                actor_id,
                source_count=result.source_count,
                unit_count=result.unit_count,
                entity_count=result.entity_count,
                capped=bool(result.capped or suggestions["capped"]),
                findings=tuple(
                    {
                        "kind": finding.kind,
                        "signature": finding.signature,
                        "title": finding.title,
                        "summary": finding.summary,
                        "references": finding.references,
                    }
                    for finding in result.findings
                ),
            )
            return completed
        except Exception:
            self.workspace.fail_analysis_run(
                run.analysis_id,
                matter.matter_id,
                "The bounded review scan did not finish. No prior review decisions were removed.",
            )
            raise
