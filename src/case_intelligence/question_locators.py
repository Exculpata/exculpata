"""Recognize typed document locations and explicit transcript positions."""
from __future__ import annotations

import re


def typed_locator(item):
    """Recognize the supported location grammar, not arbitrary metadata digits."""
    if item.evidence_kind == "transcript":
        if re.fullmatch(r"\d{2,}:[0-5]\d:[0-5]\d", item.location):
            return {"kind": "transcript_position", "value": item.location}
    elif item.evidence_kind == "document":
        match = re.fullmatch(r"(Row|Page|Line|Paragraph) ([1-9]\d*)", item.location, re.I)
        if match:
            return {"kind": match[1].lower(), "value": item.location}
    return None


def transcript_says_source(text, cited):
    """Bind explicit 'machine transcript ... say' framing to a cited source."""
    match = re.match(r"^What does the machine transcript(?: of the (?P<name>[\w -]{1,60}recording))?"
                     r"(?: at (?P<position>\d{2,}:[0-5]\d:[0-5]\d))? say\b", text, re.I)
    if not match:
        return False
    return any(item.evidence_kind == "transcript"
               and (not match['position'] or match['position'] == item.location)
               and (not match['name'] or match['name'].casefold() ==
                    item.source_name.casefold().removeprefix('synthetic ').rsplit('.', 1)[0])
               for item in cited)


def transcript_record_references(text, cited):
    """Recognize a whole existence question about one supplied transcript record.

    This grammar contains no account of an event or speaker. Its descriptive
    name and every listed position must identify the same cited recording. It
    cannot admit an appended assertion, quoted metadata or a distractor citation.
    Other wording still needs the ordinary excerpt and speaker checks.
    """
    if (not cited or any(item.evidence_kind != "transcript" or not typed_locator(item) for item in cited)
            or len({item.source_name for item in cited}) != 1
            or len({item.document_id for item in cited}) != 1):
        return []
    source = re.fullmatch(r"(?:Synthetic )?([A-Za-z][A-Za-z -]{0,59}) recording\.[A-Za-z0-9]{1,8}",
                          cited[0].source_name, re.I)
    if not source:
        return []
    label = re.escape(source[1])
    timestamp = r"\d{2,}:[0-5]\d:[0-5]\d"
    match = re.fullmatch(
        r"Are there any (?:other )?(?:records|versions|records or versions) of the " + label
        + r" transcript (?:that exist )?(?:beyond|besides) the machine transcript"
        + r"(?: of the " + label + r" recording)? at (?P<positions>" + timestamp
        + r"(?: and " + timestamp + r"){0,3})\?", text, re.I)
    if not match:
        return []
    positions = list(re.finditer(timestamp, match['positions']))
    by_location = {item.location: item.evidence_id for item in cited}
    if (len(by_location) != len(cited) or len(positions) != len(cited)
            or {position[0] for position in positions} != set(by_location)):
        return []
    offset = match.start('positions')
    return [(offset + position.start(), offset + position.end(), by_location[position[0]])
            for position in positions]


def locator_references(text, cited):
    """Return exact source-bound spans and their supplied evidence IDs."""
    references = transcript_record_references(text, cited)
    for item in cited:
        locator = typed_locator(item)
        if locator is None:
            continue
        nouns = (r"(?:recording|transcript|audio|video|passage|segment|source)"
                 if locator["kind"] == "transcript_position" else
                 r"(?:record|entry|sheet|log|report|document|source|passage|note)s?")
        anchor = rf"(?:\b{nouns}|(?<!\w){re.escape(item.source_name)})"
        suffix = r"(?P<locator>" + re.escape(item.location) + r")(?![\w:-]|\.\d)"
        patterns = [anchor + r"\s+(?:at|from|in|on|for)\s+(?:the\s+)?" + suffix]
        if item.evidence_kind == 'document':
            # The exact source name binds this appositive; a generic "file"
            # must not borrow another passage's location.
            patterns.append(r"(?<!\w)" + re.escape(item.source_name)
                            + r"(?:\s+file)?\s*,\s*specifically\s+" + suffix)
        for match in (m for pattern in patterns for m in re.finditer(pattern, text, re.I)):
            context = re.split(r"[;?!]", text[:match.start('locator')])[-1]
            named = [(m.start(), source.source_name) for source in cited
                     for m in re.finditer(re.escape(source.source_name), context, re.I)]
            if named and max(named)[1] != item.source_name:
                continue
            references.append((*match.span('locator'), item.evidence_id))
    return references


def without_locator_references(text, cited):
    """Mask reference occurrences, never a numeric value everywhere it occurs.

    Quotes are checked first. A second occurrence as an event time/count still
    needs excerpt support; a named source cannot borrow another source's locator.
    """
    spans = {(start, end) for start, end, _ in locator_references(text, cited)}
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + "cited location" + text[end:]
    return text
