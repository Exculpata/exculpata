"""Grant-bound external retrieval and bounded local worker requests."""
from __future__ import annotations

import math
import json
from .service_endpoints import open_service_request
import urllib.request
import urllib.error
from copy import copy
from dataclasses import replace
from functools import partial
from typing import Sequence
from .retrieval_endpoints import EndpointFailure, RetrievalGrantRequired
from .retrieval_limits import MAX_EMBEDDING_TEXTS, MAX_RERANK_TEXTS, request_batches, text_fragments
from .retrieval_input import RetrievalInputProblem
from .retrieval_candidates import Candidate


class _RemoteRetrievalAdapter:
    available = True

    def __init__(self, base_url: str, timeout: float = 120.0, *, request=None) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._custom_request = request
        self._request = request or _model_request
        self._matter_id = None

    def for_matter(self, matter_id, grant_allows):
        bound = copy(self)
        bound._matter_id = matter_id
        bound._request = partial(_model_request, matter_id=matter_id, grant_allows=grant_allows,
                                 custom_request=self._custom_request)
        return bound


class RemoteEmbeddingAdapter(_RemoteRetrievalAdapter):
    """Embed through the configured retrieval service in bounded batches."""

    batch_limit = MAX_EMBEDDING_TEXTS

    def embed(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        # A single vector remains attached to the original evidence unit. Only
        # oversized model inputs are split; persisted ordinals/digests stay stable.
        totals: list[list[float] | None] = [None] * len(texts)
        originals: list[tuple[float, ...] | None] = [None] * len(texts)
        counts = [0] * len(texts)
        dimensions = None
        for batch, body in request_batches(text_fragments(texts), maximum=min(self.batch_limit, MAX_EMBEDDING_TEXTS)):
            payload = self._request(self.base_url, "embed", body, self.timeout)
            rows = _model_numbers(payload, "vectors", len(batch), vectors=True)
            for (ordinal, fragment), vector in zip(batch, rows, strict=True):
                if dimensions is None:
                    dimensions = len(vector)
                if len(vector) != dimensions:
                    raise RuntimeError("model worker returned an invalid embedding batch")
                originals[ordinal] = vector
                counts[ordinal] += 1
                if totals[ordinal] is None:
                    totals[ordinal] = [0.0] * dimensions
                weight = len(fragment) / len(texts[ordinal])
                for index, value in enumerate(vector):
                    totals[ordinal][index] += value * weight
        vectors = []
        for total, original, count in zip(totals, originals, counts, strict=True):
            if original is None or total is None:
                raise RuntimeError("model worker returned an invalid embedding batch")
            # Keep existing single-fragment behavior exactly. Multi-fragment
            # vectors use a character-weighted mean, normalized for cosine search.
            norm = math.hypot(*total) or 1.0
            vectors.append(original if count == 1 else tuple(value / norm for value in total))
        return tuple(vectors)


def _model_request(base_url: str, operation: str, body: bytes, timeout: float, *,
                   matter_id=None, grant_allows=None, custom_request=None):
    from .external_model_grants import model_destination
    from .retrieval_endpoints import INVALID_CONFIGURATION, configured_endpoint, endpoint_batch, require_index_identity

    try:
        config = configured_endpoint("EMBEDDING" if operation == "embed" else "RERANK")
        if config is None and not base_url and custom_request is None:
            raise EndpointFailure("The external retrieval endpoint is no longer configured.")
        if operation == "embed" and (config is not None or custom_request is None):
            record = require_index_identity(require_record=True)
        if config is not None:
            capability = "embedding" if operation == "embed" else "reranking"
            destination = model_destination(capability, config.url, config.model)
    except ValueError:
        raise EndpointFailure(INVALID_CONFIGURATION) from None
    if config is not None:
        if not matter_id or grant_allows is None or grant_allows(matter_id, destination) is not True:
            raise RetrievalGrantRequired("This matter requires approval for the external retrieval destination.")
        if operation == "embed":
            from .retrieval_endpoints import verify_fingerprint
            if verify_fingerprint(config, record) and grant_allows(matter_id, destination) is not True:
                raise RetrievalGrantRequired("This matter requires approval for the external retrieval destination.")
        if custom_request is not None:
            return custom_request(config.url, operation, body, timeout)
        return endpoint_batch(config, operation, json.loads(body))
    request = custom_request or _local_model_request
    return request(base_url, operation, body, timeout)


def _local_model_request(base_url, operation, body, timeout):
    request = urllib.request.Request(f"{base_url}/{operation}", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with open_service_request(request, timeout=timeout, environment_name="CASE_INTELLIGENCE_RETRIEVAL_ALLOWED_HOSTS") as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code in {413, 422}:
            raise RetrievalInputProblem() from None
        raise


def _model_numbers(payload, key: str, count: int, *, vectors: bool = False):
    label = "embedding" if vectors else "reranking"
    try:
        rows = payload[key]
        if not isinstance(rows, list) or len(rows) != count:
            raise ValueError
        if vectors:
            if any(not isinstance(row, list) or not row for row in rows):
                raise ValueError
            result = tuple(tuple(float(value) for value in row) for row in rows)
            finite = all(math.isfinite(value) for row in result for value in row)
        else:
            result = tuple(float(value) for value in rows)
            finite = all(math.isfinite(value) for value in result)
        if not finite:
            raise ValueError
        return result
    except (KeyError, TypeError, ValueError, OverflowError):
        raise RuntimeError(f"model worker returned an invalid {label} batch") from None


class RemoteRerankerAdapter(_RemoteRetrievalAdapter):
    """Rerank a bounded candidate set through the loopback model worker."""

    def rerank(self, query: str, candidates: Sequence[Candidate]) -> tuple[Candidate, ...]:
        if self._matter_id is not None and any(item.matter_id != self._matter_id for item in candidates):
            raise RuntimeError("matter boundary violation before reranking")
        scores = [float("-inf")] * len(candidates)
        for batch, body in request_batches(text_fragments(item.text for item in candidates),
                                           maximum=MAX_RERANK_TEXTS, query=query):
            payload = self._request(self.base_url, "rerank", body, self.timeout)
            values = _model_numbers(payload, "scores", len(batch))
            for (ordinal, _fragment), score in zip(batch, values, strict=True):
                scores[ordinal] = max(scores[ordinal], score)
        ranked = [
            replace(candidate, score=float(score))
            for candidate, score in zip(candidates, scores, strict=True)
        ]
        return tuple(
            sorted(ranked, key=lambda item: (-item.score, item.page_number, item.chunk_id))
        )
