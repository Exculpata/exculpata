"""Deterministic generation fixtures shared with browser and backend workflows."""


class SourceEcho:
    """Record calls and echo the requested synthetic evidence, without interpreting it."""
    available = True
    sources, characters, missing, empty_answer = 1, None, "", False

    def __init__(self):
        self.calls = []

    def generate(self, **kwargs):
        self.calls.append(kwargs)
        evidence = kwargs["evidence"]
        claims = [{"text": item.excerpt[:self.characters], "evidence_ids": [item.evidence_id]}
                  for item in evidence[:self.sources]]
        return dict(answerable=bool(evidence) or self.empty_answer, claims=claims, limitation=None,
                    missing_information="" if evidence else self.missing)


class ReviewEcho(SourceEcho):
    characters = 600


class EmailEcho(SourceEcho):
    missing = "No matching support."


class SynthesisEcho(SourceEcho):
    sources = 8


class PopulatedEcho(SynthesisEcho):
    empty_answer = True
