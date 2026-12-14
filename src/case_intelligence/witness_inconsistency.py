"""Fail-closed comparison of attributed accounts attached to evidence assertions."""

from dataclasses import asdict, dataclass
import hashlib
import json
from itertools import batched, combinations, groupby, product
import re

from .evidence_clock_values import ClockReading, read_clock, without_clocks
from .store_records import WorkspaceProblem

LABEL = "possible inconsistency for review"
MAX_CANDIDATES = 500
_ACCOUNT_BATCH = 1024
_REVIEW_STATES = frozenset(("unreviewed", "reviewed", "dismissed"))
_TIME = re.compile(
    r"\b(?:(noon|midnight)|([01]?\d|2[0-3])"
    r"(?::([0-5]\d)(?:\s*([ap])\.?m\.?)?|\s*([ap])\.?m\.?))(?!\w)", re.I)
_COLOR = re.compile(
    r"\b(red|blue|green|white|black|yellow|grey|gray|silver|brown|orange|purple|tan)"
    r"\s+(car|sedan|van|truck|shirt|jacket|sweater|hat|coat|vehicle|suv)\b", re.I)
_VISIBILITY = re.compile(
    r"\b(?:could|can|did)\s*(not|n't)?\s+see\s+(?:the\s+)?([a-z]{2,32})\b", re.I)
_DIRECTION = re.compile(r"\b(?:traveling|travelling|heading|moving)\s+(north|south|east|west)(?:bound)?\b", re.I)
_QUANTITY = re.compile(r"\b\d+(?:\.\d+)?\b")
_PLACE = re.compile(
    r"\b(?:beside|inside|outside|near|at)\s+"
    r"(?!\d|(?:the\s+)?(?:time|noon|midnight|least|once)\b)(?:the\s+)?"
    r"([a-z][a-z -]{2,40}?)(?=[.,;]|\s+(?:beside|inside|outside|near|at|on|in|by|"
    r"before|after|under|over|from|to|with)\b|$)", re.I)


@dataclass(frozen=True)
class CitedPassage:
    account_id: str
    document_id: str
    source_version_id: str
    source_name: str
    location: str
    excerpt: str
    support_token: str
    attributed_to: str


@dataclass(frozen=True)
class InconsistencyCandidate:
    candidate_id: str
    label: str
    note: str
    first: CitedPassage
    second: CitedPassage
    comparison: str
    review_state: str = "unreviewed"


class CandidateResults(tuple):
    """Tuple-compatible cited leads, with an exact count omitted by the display cap."""

    def __new__(cls, candidates, not_shown, skipped=0):
        result = super().__new__(cls, candidates)
        result.not_shown = not_shown
        result.total = len(candidates) + not_shown + skipped
        return result


def _normalized(value):
    return " ".join(value.casefold().split())


def _time_minutes(text):
    result = set()
    for named, hours, minutes, marker, hour_marker in _TIME.findall(text):
        if named:
            result.add(720 if named.casefold() == "noon" else 0)
            continue
        hour, marker = int(hours), marker or hour_marker
        if marker:
            hour = hour % 12 + (12 if marker.casefold() == "p" else 0)
        result.add(hour * 60 + int(minutes or "0"))
    return result


@dataclass(frozen=True, slots=True)
class _Surface:
    times: frozenset[int]
    places: frozenset[str]
    color: tuple[str, str] | None
    visibility: tuple[str, str] | None
    directions: frozenset[str]
    numbers: frozenset[str]


def _surface(text):
    folded = text.casefold()

    def single(pattern):
        matches = set(pattern.findall(folded))
        return matches.pop() if len(matches) == 1 else None

    return _Surface(
        frozenset(_time_minutes(text)),
        frozenset(map(_normalized, _PLACE.findall(text))) - {"end", "night"},
        single(_COLOR), single(_VISIBILITY),
        frozenset(_DIRECTION.findall(folded)),
        frozenset(_QUANTITY.findall(_TIME.sub("", text))),
    )


@dataclass(frozen=True, slots=True)
class _Features:
    clock: ClockReading
    literal: _Surface
    stripped: _Surface


def _features(text):
    literal = _surface(text)
    stripped = without_clocks(text)
    return _Features(read_clock(text), literal, literal if stripped == text else _surface(stripped))


def _differences(first, second):
    return _compare(_features(first), _features(second))


def _compare(first, second):
    """Compare only explicit features. Extra detail about a shared place is insufficient."""
    left, right = first.clock, second.clock
    a, b = first.literal, second.literal
    if left.raw or right.raw:
        if left.instant is None or right.instant is None:
            if left.raw != right.raw and (left.raw or a.times) and (right.raw or b.times):
                return "unresolved clock"
        elif left.instant != right.instant:
            return "time"
        a, b = first.stripped, second.stripped
    if a.times and b.times and a.times != b.times:
        return "time"
    if a.places - b.places and b.places - a.places:
        return "place"
    if a.color and b.color and a.color[1] == b.color[1]:
        if a.color[0].replace("grey", "gray") != b.color[0].replace("grey", "gray"):
            return "color"
    if a.visibility and b.visibility and a.visibility[1] == b.visibility[1]:
        if bool(a.visibility[0]) != bool(b.visibility[0]):
            return "visibility"
    if a.directions and b.directions and a.directions.isdisjoint(b.directions):
        return "direction"
    if a.numbers and b.numbers and a.numbers != b.numbers:
        return "quantity"
    return ""


def _encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _identity(prefix, left, right):
    # Preserve the canonical JSON array used by existing review decisions.
    digest = hashlib.sha256(prefix + left + b"," + right + b"]]")
    return "witness-inconsistency-" + digest.hexdigest()


def _prefix(matter_id, difference):
    return b"[" + _encoded(matter_id) + b"," + _encoded(difference) + b",["


class WitnessInconsistencyService:
    """Find review leads without preserving generated text or inferring credibility."""

    def __init__(self, assertion_repository, entity_service, *, verify_source=None, evidence_filter=None):
        self.verify_source = verify_source
        self.evidence_filter = evidence_filter
        self.repository = assertion_repository
        self.entities = entity_service

    @staticmethod
    def _citation(account):
        required = ("account_id", "document_id", "source_version_id", "source_name",
                    "location", "excerpt", "support_token", "attributed_to")
        if any(not isinstance(account.get(key), str) or not account[key].strip() for key in required):
            return None
        return CitedPassage(**{key: account[key] for key in required})

    @staticmethod
    def _candidate(matter_id, first, second, comparison, difference, *, review_state="unreviewed"):
        citations = [row.get("_passage") or WitnessInconsistencyService._citation(row) for row in (first, second)]
        ordered = sorted(citations, key=lambda passage: passage.account_id)
        candidate_id = _identity(_prefix(matter_id, difference), *(_encoded(asdict(row)) for row in ordered))
        wording = tuple(row.get("_review_text", row["excerpt"]) for row in (first, second))
        places = [_PLACE.findall(text) for text in wording]
        note = f"The cited passages differ in stated {difference}."
        if difference == "time" and not any(read_clock(text).raw for text in wording):
            times = [_TIME.search(text) for text in wording]
            if all(times):
                note += f" Compare “{times[0].group()}” and “{times[1].group()}”. The date or zone remains unresolved."
        if all(places) and places[0] != places[1]:
            note += f" Compare the locations “{places[0][0]}” and “{places[1][0]}”."
        return InconsistencyCandidate(candidate_id, LABEL, note, *citations, comparison, review_state)

    def find(self, matter_id, actor_id, *, offset=0, document_ids=None, linked_tokens=None):
        with self.entities.source_guard(), self.repository.reading(matter_id, actor_id) as repo:
            return self._find_current(repo, matter_id, offset=offset, document_ids=document_ids, linked_tokens=linked_tokens)

    def list_dismissed(self, matter_id, actor_id):
        with self.entities.source_guard(), self.repository.reading(matter_id, actor_id) as repo:
            return self._find_current(repo, matter_id, dismissed=True)

    def _account_rows(self, repo, matter_id, account_ids=(), *, later_in_event=()):
        selection = " AND a.account_id IN (?,?)" if account_ids else ""
        if later_in_event:
            selection += " AND a.assertion_id=? AND a.account_id>?"
        return (dict(row) for row in repo.connection.execute(
            "SELECT a.* FROM workbench_assertion_account a "
            "JOIN workbench_assertion r ON r.matter_id=a.matter_id AND r.assertion_id=a.assertion_id "
            "WHERE a.matter_id=? AND r.record_type='event'" + selection +
            " ORDER BY a.assertion_id,a.account_id", (matter_id, *account_ids, *later_in_event)))

    def _accounts(self, repo, matter_id, account_ids):
        return self._valid(list(self._account_rows(repo, matter_id, account_ids)))

    def _valid(self, rows):
        valid = self.entities.validate_references(rows)
        current = []
        for index, row in enumerate(rows):
            if index not in valid or (passage := self._citation(row)) is None:
                continue
            if self.verify_source is not None and not self.verify_source(row["document_id"]):
                continue
            text = row["excerpt"]
            row["_review_text"] = self.evidence_filter(text) if self.evidence_filter else text
            row["_features"] = _features(row["_review_text"])
            row["_passage"] = passage
            row["_encoded"] = _encoded(asdict(passage))
            current.append(row)
        return current

    def _event_pairs(self, repo, matter_id, accounts, document_ids):
        """Visit each pair once, keeping at most two batches of evidence text in memory."""
        def scoped(rows):
            return (row for row in rows if document_ids is None or row["document_id"] in document_ids)

        for block in batched(scoped(accounts), _ACCOUNT_BATCH):
            valid = self._valid(block)
            yield from combinations(valid, 2)
            if valid and len(block) == _ACCOUNT_BATCH:
                cursor = (block[-1]["assertion_id"], block[-1]["account_id"])
                remaining = self._account_rows(repo, matter_id, later_in_event=cursor)
                for following in batched(scoped(remaining), _ACCOUNT_BATCH):
                    yield from product(valid, self._valid(following))

    def _candidate_pairs(self, repo, matter_id, document_ids=None, *, need_identity=True):
        rows = self._account_rows(repo, matter_id)
        prefixes = {}
        for _, accounts in groupby(rows, key=lambda row: row["assertion_id"]):
            for first, second in self._event_pairs(repo, matter_id, accounts, document_ids):
                difference = _compare(first["_features"], second["_features"])
                if not difference:
                    continue
                candidate_id = None
                if need_identity:
                    # Both batched combinations and cross-block pairs follow SQL account order.
                    if difference not in prefixes:
                        prefixes[difference] = _prefix(matter_id, difference)
                    candidate_id = _identity(prefixes[difference], first["_encoded"], second["_encoded"])
                yield candidate_id, first, second, difference

    def _find_current(self, repo, matter_id, *, dismissed=False, offset=0, document_ids=None, linked_tokens=None):
        states = {row["candidate_id"]: row["state"] for row in repo.connection.execute(
            "SELECT candidate_id,state FROM workbench_witness_inconsistency_review WHERE matter_id=?",
            (matter_id,))}
        results, not_shown, skipped = [], 0, 0
        pairs = self._candidate_pairs(repo, matter_id, document_ids, need_identity=bool(states))
        for identifier, first, second, difference in pairs:
            state = states.get(identifier, "unreviewed")
            if (state == "dismissed") == dismissed:
                if linked_tokens is not None:
                    linked_tokens.update((first["support_token"], second["support_token"]))
                if offset > 0:
                    offset -= 1
                    skipped += 1
                    continue
                if len(results) < MAX_CANDIDATES:
                    same = _normalized(first["attributed_to"]) == _normalized(second["attributed_to"])
                    comparison = "same witness" if same else "different witnesses on the same event"
                    results.append(self._candidate(matter_id, first, second, comparison, difference,
                                                   review_state=state))
                else:
                    not_shown += 1
        return CandidateResults(results, not_shown, skipped)

    def _set_state(self, matter_id, actor_id, candidate_id, state):
        if (state not in _REVIEW_STATES or not isinstance(candidate_id, str)
                or not re.fullmatch(r"witness-inconsistency-[0-9a-f]{64}", candidate_id)):
            raise WorkspaceProblem("Choose a current inconsistency candidate and review state.")
        with self.entities.source_guard():
            with self.repository.reading(matter_id, actor_id) as repo:
                pairs = self._candidate_pairs(repo, matter_id)
                selected = next(([a, b] for identifier, a, b, _ in pairs if identifier == candidate_id), None)
            with self.repository.transaction(matter_id, actor_id) as repo:
                previous = repo.connection.execute(
                    "SELECT state FROM workbench_witness_inconsistency_review WHERE matter_id=? AND candidate_id=?",
                    (matter_id, candidate_id)).fetchone()
                if selected is not None:
                    account_ids = tuple(row["account_id"] for row in selected)
                    if self._accounts(repo, matter_id, account_ids) != selected:
                        raise WorkspaceProblem("The current inconsistency candidate changed. Refresh before reviewing.")
                elif previous is None:
                    raise WorkspaceProblem("Choose a current inconsistency candidate and review state.")
                old_state = previous[0] if previous else "unreviewed"
                if old_state == state:
                    return
                if state == "unreviewed":
                    repo.connection.execute(
                        "DELETE FROM workbench_witness_inconsistency_review WHERE matter_id=? AND candidate_id=?",
                        (matter_id, candidate_id))
                else:
                    repo.connection.execute(
                        "INSERT INTO workbench_witness_inconsistency_review VALUES (?,?,?,?,?) "
                        "ON CONFLICT(matter_id,candidate_id) DO UPDATE SET state=excluded.state,"
                        "actor_id=excluded.actor_id,updated_at=excluded.updated_at",
                        (matter_id, candidate_id, state, actor_id, repo.now()))
                repo.entities.audit(actor_principal_id=actor_id, session_id=None, matter_id=matter_id,
                    request_id=candidate_id, action="witness_inconsistency.review", outcome="success",
                    object_type="witness_inconsistency", object_id=candidate_id,
                    details=dict(old_state=old_state, new_state=state))

    def reopen(self, matter_id, actor_id, candidate_id):
        self._set_state(matter_id, actor_id, candidate_id, "unreviewed")

    def mark_reviewed(self, matter_id, actor_id, candidate_id):
        self._set_state(matter_id, actor_id, candidate_id, "reviewed")

    def dismiss(self, matter_id, actor_id, candidate_id):
        self._set_state(matter_id, actor_id, candidate_id, "dismissed")
