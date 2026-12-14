"""Fail-closed comparison of attributed accounts attached to evidence assertions."""

from dataclasses import asdict, dataclass
import hashlib
import json
from itertools import batched, combinations, groupby, product
import re

from .evidence_clock_values import read_clock, without_clocks
from .workspace_store import WorkspaceProblem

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


_DIFFERENCE_JSON = {
    label: json.dumps(label)
    for label in ("unresolved clock", "time", "place", "color", "visibility", "direction", "quantity")
}


class _TextFeatures:
    __slots__ = ("text", "_folded", "_times", "_places", "_colors", "_visibility", "_directions", "_numbers")

    def __init__(self, text):
        self.text = text
        self._folded = self._times = self._places = None
        self._colors = self._visibility = self._directions = self._numbers = None

    @property
    def folded(self):
        if self._folded is None:
            self._folded = self.text.casefold()
        return self._folded

    @property
    def times(self):
        if self._times is None:
            self._times = _time_minutes(self.text)
        return self._times

    @property
    def places(self):
        if self._places is None:
            self._places = {_normalized(value) for value in _PLACE.findall(self.text)} - {"end", "night"}
        return self._places

    @property
    def colors(self):
        if self._colors is None:
            self._colors = {(attribute, subject) for attribute, subject in _COLOR.findall(self.folded)}
        return self._colors

    @property
    def visibility(self):
        if self._visibility is None:
            self._visibility = {(attribute, subject) for attribute, subject in _VISIBILITY.findall(self.folded)}
        return self._visibility

    @property
    def directions(self):
        if self._directions is None:
            self._directions = set(_DIRECTION.findall(self.folded))
        return self._directions

    @property
    def numbers(self):
        if self._numbers is None:
            self._numbers = set(_QUANTITY.findall(_TIME.sub("", self.text)))
        return self._numbers


class _AccountProfile:
    __slots__ = ("row", "account_id", "citation", "citation_json", "raw", "clock", "_stripped", "_attributed")

    def __init__(self, row, citation):
        self.row = row
        self.account_id = row["account_id"]
        self.citation = citation
        self.citation_json = json.dumps(asdict(citation), sort_keys=True, separators=(",", ":"))
        text = row["_review_text"]
        self.raw = _TextFeatures(text)
        self.clock = read_clock(text)
        self._stripped = None
        self._attributed = None

    @property
    def stripped(self):
        if self._stripped is None:
            stripped_text = without_clocks(self.raw.text)
            self._stripped = self.raw if stripped_text == self.raw.text else _TextFeatures(stripped_text)
        return self._stripped

    @property
    def attributed(self):
        if self._attributed is None:
            self._attributed = _normalized(self.row["attributed_to"])
        return self._attributed


def _profile_differences(first, second):
    """Equivalent to _differences() using per-account cached features."""
    if first.raw.text == second.raw.text:
        return ""
    left_clock, right_clock = first.clock, second.clock
    if left_clock.raw or right_clock.raw:
        if left_clock.instant is None or right_clock.instant is None:
            if (left_clock.raw != right_clock.raw
                    and (left_clock.raw or first.raw.times)
                    and (right_clock.raw or second.raw.times)):
                return "unresolved clock"
        elif left_clock.instant != right_clock.instant:
            return "time"
        lhs_feat, rhs_feat = first.stripped, second.stripped
    else:
        lhs_feat, rhs_feat = first.raw, second.raw
    if lhs_feat.times and rhs_feat.times and lhs_feat.times != rhs_feat.times:
        return "time"
    if lhs_feat.places - rhs_feat.places and rhs_feat.places - lhs_feat.places:
        return "place"
    for lhs, rhs, label in ((lhs_feat.colors, rhs_feat.colors, "color"),
                            (lhs_feat.visibility, rhs_feat.visibility, "visibility")):
        if len(lhs) == len(rhs) == 1:
            (a, first_subject), = lhs
            (b, second_subject), = rhs
            if first_subject == second_subject and (
                bool(a) != bool(b) if label == "visibility" else a.replace("grey", "gray") != b.replace("grey", "gray")
            ):
                return label
    if lhs_feat.directions and rhs_feat.directions and lhs_feat.directions.isdisjoint(rhs_feat.directions):
        return "direction"
    if lhs_feat.numbers and rhs_feat.numbers and lhs_feat.numbers != rhs_feat.numbers:
        return "quantity"
    return ""


def _candidate_id_for_profiles(matter_json, difference, first, second):
    a_json, b_json = (
        (first.citation_json, second.citation_json)
        if first.account_id <= second.account_id
        else (second.citation_json, first.citation_json)
    )
    diff_json = _DIFFERENCE_JSON.get(difference) or json.dumps(difference)
    identity = f"[{matter_json},{diff_json},[{a_json},{b_json}]]"
    return "witness-inconsistency-" + hashlib.sha256(identity.encode()).hexdigest()


def _differences(first, second):
    """Return only explicit, bounded surface differences; make no truth finding.

    A one-sided place superset is intentionally ignored: extra location detail
    alone need not contradict the shared place.
    """
    if first == second:
        return ""
    left, right = read_clock(first), read_clock(second)
    if left.raw or right.raw:
        if left.instant is None or right.instant is None:
            if left.raw != right.raw and (left.raw or _time_minutes(first)) and (right.raw or _time_minutes(second)):
                return "unresolved clock"
        elif left.instant != right.instant:
            return "time"
        first, second = without_clocks(first), without_clocks(second)
    left_times, right_times = _time_minutes(first), _time_minutes(second)
    if left_times and right_times and left_times != right_times:
        return "time"
    left_places = {_normalized(value) for value in _PLACE.findall(first)} - {"end", "night"}
    right_places = {_normalized(value) for value in _PLACE.findall(second)} - {"end", "night"}
    if left_places - right_places and right_places - left_places:
        return "place"
    for pattern, label in ((_COLOR, "color"), (_VISIBILITY, "visibility")):
        lhs = {(attribute, subject) for attribute, subject in pattern.findall(first.casefold())}
        rhs = {(attribute, subject) for attribute, subject in pattern.findall(second.casefold())}
        if len(lhs) == len(rhs) == 1:
            a, first_subject = lhs.pop()
            b, second_subject = rhs.pop()
            if first_subject == second_subject and (
                bool(a) != bool(b) if label == "visibility" else a.replace("grey", "gray") != b.replace("grey", "gray")
            ):
                return label
    one, two = set(_DIRECTION.findall(first.casefold())), set(_DIRECTION.findall(second.casefold()))
    if one and two and one.isdisjoint(two):
        return "direction"
    # Times are a kind of number and have already received the more useful label.
    left_numbers = set(_QUANTITY.findall(_TIME.sub("", first)))
    right_numbers = set(_QUANTITY.findall(_TIME.sub("", second)))
    if left_numbers and right_numbers and left_numbers != right_numbers:
        return "quantity"
    return ""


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
    def _candidate_note(first_text, second_text, difference, *, clocks=None):
        places = [_PLACE.findall(text) for text in (first_text, second_text)]
        note = f"The cited passages differ in stated {difference}."
        has_clock = any(clock.raw for clock in clocks) if clocks is not None else any(
            read_clock(text).raw for text in (first_text, second_text))
        if difference == "time" and not has_clock:
            times = [_TIME.search(text) for text in (first_text, second_text)]
            if all(times):
                note += f" Compare “{times[0].group()}” and “{times[1].group()}”. The date or zone remains unresolved."
        if all(places) and places[0] != places[1]:
            note += f" Compare the locations “{places[0][0]}” and “{places[1][0]}”."
        return note

    @staticmethod
    def _candidate(matter_id, first, second, comparison, difference):
        ordered = [asdict(WitnessInconsistencyService._citation(account))
                   for account in sorted((first, second), key=lambda row: row["account_id"])]
        identity = json.dumps([matter_id, difference, ordered], sort_keys=True, separators=(",", ":"))
        candidate_id = "witness-inconsistency-" + hashlib.sha256(identity.encode()).hexdigest()
        wording = tuple(row.get("_review_text", row["excerpt"]) for row in (first, second))
        note = WitnessInconsistencyService._candidate_note(wording[0], wording[1], difference)
        return InconsistencyCandidate(candidate_id, LABEL, note,
            WitnessInconsistencyService._citation(first),
            WitnessInconsistencyService._citation(second), comparison)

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
            if index not in valid or self._citation(row) is None:
                continue
            if self.verify_source is not None and not self.verify_source(row["document_id"]):
                continue
            text = row["excerpt"]
            row["_review_text"] = self.evidence_filter(text) if self.evidence_filter else text
            current.append(row)
        return current

    def _profiles(self, rows):
        return [_AccountProfile(row, self._citation(row)) for row in self._valid(rows)]

    def _event_pairs(self, repo, matter_id, accounts, document_ids):
        """Visit each pair once, keeping at most two batches of evidence text in memory."""
        def scoped(rows):
            return (row for row in rows if document_ids is None or row["document_id"] in document_ids)

        for block in batched(scoped(accounts), _ACCOUNT_BATCH):
            valid = self._profiles(block)
            yield from combinations(valid, 2)
            if valid and len(block) == _ACCOUNT_BATCH:
                cursor = (block[-1]["assertion_id"], block[-1]["account_id"])
                remaining = self._account_rows(repo, matter_id, later_in_event=cursor)
                for following in batched(scoped(remaining), _ACCOUNT_BATCH):
                    yield from product(valid, self._profiles(following))

    def _candidate_matches(self, repo, matter_id, document_ids=None):
        matter_json = json.dumps(matter_id)
        rows = self._account_rows(repo, matter_id)
        for _, accounts in groupby(rows, key=lambda row: row["assertion_id"]):
            for first, second in self._event_pairs(repo, matter_id, accounts, document_ids):
                difference = _profile_differences(first, second)
                if difference:
                    yield _candidate_id_for_profiles(matter_json, difference, first, second), first, second, difference

    def _find_current(self, repo, matter_id, *, dismissed=False, offset=0, document_ids=None, linked_tokens=None):
        states = {row["candidate_id"]: row["state"] for row in repo.connection.execute(
            "SELECT candidate_id,state FROM workbench_witness_inconsistency_review WHERE matter_id=?",
            (matter_id,))}
        results, not_shown, skipped = [], 0, 0
        for candidate_id, first, second, difference in self._candidate_matches(repo, matter_id, document_ids):
            state = states.get(candidate_id, "unreviewed")
            if (state == "dismissed") == dismissed:
                if linked_tokens is not None:
                    linked_tokens.update((first.citation.support_token, second.citation.support_token))
                if offset > 0:
                    offset -= 1
                    skipped += 1
                    continue
                if len(results) < MAX_CANDIDATES:
                    comparison = "same witness" if first.attributed == second.attributed else "different witnesses on the same event"
                    note = self._candidate_note(first.raw.text, second.raw.text, difference, clocks=(first.clock, second.clock))
                    results.append(InconsistencyCandidate(
                        candidate_id, LABEL, note, first.citation, second.citation, comparison, review_state=state))
                else:
                    not_shown += 1
        return CandidateResults(results, not_shown, skipped)

    def _set_state(self, matter_id, actor_id, candidate_id, state):
        if (state not in _REVIEW_STATES or not isinstance(candidate_id, str)
                or not re.fullmatch(r"witness-inconsistency-[0-9a-f]{64}", candidate_id)):
            raise WorkspaceProblem("Choose a current inconsistency candidate and review state.")
        with self.entities.source_guard():
            with self.repository.reading(matter_id, actor_id) as repo:
                selected = next(([first.row, second.row]
                                 for matched_id, first, second, _ in self._candidate_matches(repo, matter_id)
                                 if matched_id == candidate_id), None)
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
