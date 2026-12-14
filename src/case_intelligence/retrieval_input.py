"""Stable rejection contract between intake and index preparation."""
from __future__ import annotations




INPUT_BLOCKED_STAGE = "Search input needs attention"


class RetrievalInputProblem(RuntimeError):
    """Permanent input rejection; never expose the service response or input."""

    retryable = False

    def __init__(self):
        super().__init__(
            "Search preparation rejected this input. Ask an administrator to check "
            "search-service limits, then remove and import the source again."
        )


class RetrievalUnavailable(RuntimeError):
    """The configured retrieval path failed; this is not a substantive no-match."""
