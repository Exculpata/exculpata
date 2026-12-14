"""Hybrid retrieval over authorized source candidates with per-query extraction caching."""
from __future__ import annotations

from itertools import pairwise
from .review_budget import validate_primary_limit
import hashlib
import math
import re
from contextlib import nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Callable, Iterable, Sequence
from .review_ranking import rank_exact_record_candidates, rank_temporal_candidates
from .retrieval_endpoints import EndpointFailure, RetrievalGrantRequired
from .retrieval_candidates import Candidate, EmbeddingAdapter, RerankerAdapter, HybridBackend


@dataclass(frozen=True)
class _CachedUnit:
    excerpt_digest: str
    text_digest: str
    location_label: str | None


_ExtractionUnitCache = dict[tuple[object, str, str], dict[tuple[str, str], _CachedUnit]]
_search_extraction_units: ContextVar[_ExtractionUnitCache | None] = ContextVar(
    "search_extraction_units", default=None,
)


_TOKEN = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> tuple[str, ...]:
    return tuple(_TOKEN.findall(text.casefold()))


class DeterministicEmbeddingAdapter:
    """Small, reproducible test/demo adapter; not a learned semantic model."""

    dimensions = 768
    available = True

    def embed(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        vectors: list[tuple[float, ...]] = []
        for text in texts:
            values = [0.0] * self.dimensions
            for token in _tokens(text):
                digest = hashlib.blake2s(token.encode(), digest_size=4).digest()
                slot = int.from_bytes(digest, "big") % self.dimensions
                values[slot] += 1.0
            norm = math.sqrt(sum(value * value for value in values)) or 1.0
            vectors.append(tuple(value / norm for value in values))
        return tuple(vectors)


class DeterministicReranker:
    """Pool-invariant overlap reranker for core tests and the no-dependency demo."""

    available = True
    _STOP_WORDS = frozenset({
        "a", "an", "and", "are", "as", "at", "be", "been", "by", "did", "do",
        "does", "for", "from", "had", "has", "have", "how", "in", "is", "it",
        "of", "on", "or", "that", "the", "their", "there", "these", "this",
        "to", "was", "were", "what", "when", "where", "which", "who", "with",
    })

    def rerank(self, query: str, candidates: Sequence[Candidate]) -> tuple[Candidate, ...]:
        query_tokens = tuple(token for token in _tokens(query) if token not in self._STOP_WORDS)
        query_terms = tuple(dict.fromkeys(query_tokens))
        query_pairs = set(pairwise(query_tokens))
        clauses = [set(_tokens(part)) - self._STOP_WORDS
                   for part in re.split(r"[?;]|\b(?:and|or)\b", query.casefold())]
        clauses = [terms for terms in clauses if terms]
        weights = {term: max(len(query_terms) / (len(clauses) * len(terms))
                             for terms in clauses if term in terms) for term in query_terms}
        scored = []
        for candidate in candidates:
            tokens = tuple(token for token in _tokens(candidate.text) if token not in self._STOP_WORDS)
            terms = set(tokens)
            overlap = sum(weights[term] for term in query_terms if term in terms)
            pairs = set(pairwise(tokens))
            bonus = 0.35 * len(query_pairs.intersection(pairs))
            heading_bonus = 0.0
            if "\n" in candidate.text and query_tokens:
                first_line = next((line.strip() for line in candidate.text.splitlines() if line.strip()), "")
                heading = tuple(token for token in _tokens(first_line) if token not in self._STOP_WORDS)
                span = len(heading)
                if 2 <= span <= 8 and any(query_tokens[i:i + span] == heading for i in range(len(query_tokens) - span + 1)):
                    heading_bonus = max(len(query_terms), 4) * 0.65
            scored.append(replace(candidate, score=(overlap + bonus + heading_bonus) * 100 + candidate.score))
        return tuple(sorted(scored, key=lambda item: (-item.score, item.page_number, item.chunk_id)))


class InMemoryHybridBackend:
    """Matter-filtered deterministic backend used for fallback and contract tests."""

    def __init__(
        self,
        candidates: Iterable[Candidate],
        adversarial_mixed: bool = False,
        document_ids: frozenset[str] | None = None,
    ) -> None:
        self.candidates = tuple(candidates)
        self.adversarial_mixed = adversarial_mixed
        self.document_ids = document_ids
        self.calls: list[tuple[str, str]] = []

    def _rows(self, matter_id: str) -> tuple[Candidate, ...]:
        rows = (
            self.candidates
            if self.adversarial_mixed
            else tuple(item for item in self.candidates if item.matter_id == matter_id)
        )
        if self.document_ids is None:
            return tuple(rows)
        return tuple(item for item in rows if item.document_id in self.document_ids)

    def lexical(self, matter_id: str, query: str, limit: int) -> tuple[Candidate, ...]:
        self.calls.append(("lexical", matter_id))
        terms = set(_tokens(query))
        rows = []
        for item in self._rows(matter_id):
            overlap = len(terms.intersection(_tokens(item.text)))
            if overlap:
                rows.append(replace(item, score=float(overlap)))
        return tuple(sorted(rows, key=lambda item: (-item.score, item.page_number)))[:limit]

    def dense(
        self, matter_id: str, query_vector: Sequence[float], query: str, limit: int
    ) -> tuple[Candidate, ...]:
        self.calls.append(("dense", matter_id))
        terms = set(_tokens(query))
        rows = []
        embedder = DeterministicEmbeddingAdapter()
        for item in self._rows(matter_id):
            # Require one shared token in the deterministic fallback so nonsense abstains.
            if not terms.intersection(_tokens(item.text)):
                continue
            vector = embedder.embed([item.text])[0]
            similarity = sum(left * right for left, right in zip(query_vector, vector, strict=True))
            rows.append(replace(item, score=similarity))
        return tuple(sorted(rows, key=lambda item: (-item.score, item.page_number)))[:limit]


class PostgresHybridBackend:
    """PostgreSQL FTS + pgvector backend with mandatory matter predicates."""

    def __init__(
        self,
        connection,
        *,
        lock=None,
        pilot_store=None,
        pilot_store_factory=None,
        document_ids: frozenset[str] | None = None,
    ) -> None:
        self.connection = connection
        self.pilot_store = pilot_store
        self.pilot_store_factory = pilot_store_factory
        self.lock = lock
        self.document_ids = document_ids

    def _connection_guard(self):
        return self.lock if self.lock is not None else nullcontext()

    def _candidate(self, row, unit_cache: _ExtractionUnitCache | None = None) -> Candidate:
        location_label = None
        if unit_cache is None:
            unit_cache = _search_extraction_units.get()
        if unit_cache is None:
            unit_cache = {}
        if self.pilot_store is None and self.pilot_store_factory is not None:
            self.pilot_store = self.pilot_store_factory()
        if self.pilot_store is not None:
            key = (self, row[1], row[9])
            if key not in unit_cache:
                try:
                    document = self.pilot_store.get(row[1])
                except KeyError:
                    document = None
                unit_cache[key] = {
                    (document.document_id, f"chunk-{ordinal}"): _CachedUnit(
                        excerpt_digest=unit.excerpt_digest,
                        text_digest=hashlib.sha256(unit.text.encode("utf-8")).hexdigest(),
                        location_label=unit.location_label,
                    )
                    for ordinal, unit in enumerate(document.iter_parsed_units(), 1)
                } if document is not None and document.version_id == row[9] else {}
            unit = unit_cache[key].get((row[1], row[2]))
            if (unit is not None and unit.excerpt_digest == row[10]
                    and unit.text_digest == hashlib.sha256(row[5].encode("utf-8")).hexdigest()):
                location_label = unit.location_label or None
        return Candidate(
            matter_id=row[0], document_id=row[1], chunk_id=row[2], source_name=row[3],
            page_number=row[4], text=row[5], score=float(row[6]),
            line_start=row[7], line_end=row[8], source_version_id=row[9], excerpt_digest=row[10],
            location_label=location_label,
        )

    def lexical(self, matter_id: str, query: str, limit: int) -> tuple[Candidate, ...]:
        if self.document_ids is not None and not self.document_ids:
            return ()
        scope_sql = " AND c.document_id = ANY(%s)" if self.document_ids is not None else ""
        sql = """
            WITH search_query AS (
                SELECT CASE WHEN %s OR parsed.query::text ~ '!'
                            THEN parsed.query
                            ELSE replace(parsed.query::text, ' & ', ' | ')::tsquery
                       END AS query
                  FROM (SELECT websearch_to_tsquery('english', %s) AS query) parsed
            )
            SELECT c.matter_id,c.document_id,c.chunk_id,d.display_name,p.page_number,c.text,
                   ts_rank_cd(c.search_vector, q.query) AS score,
                   c.line_start,c.line_end,c.source_version_id,c.excerpt_digest
              FROM review_chunk c
              CROSS JOIN search_query q
              JOIN review_document d ON (d.matter_id,d.document_id)=(c.matter_id,c.document_id)
              JOIN review_page p ON (p.matter_id,p.document_id,p.page_id)=(c.matter_id,c.document_id,c.page_id)
             WHERE c.matter_id=%s AND c.search_vector @@ q.query
        """ + scope_sql + """
             ORDER BY score DESC,c.document_id,c.chunk_id LIMIT %s
        """
        parameters: list[object] = ['"' in query, query, matter_id]
        if self.document_ids is not None:
            parameters.append(sorted(self.document_ids))
        parameters.append(limit)
        with self._connection_guard():
            with self.connection.cursor() as cursor:
                cursor.execute(sql, tuple(parameters))
                rows = tuple(cursor)
        unit_cache = _search_extraction_units.get()
        if unit_cache is None:
            unit_cache = {}
        return tuple(self._candidate(row, unit_cache) for row in rows)

    def dense(
        self, matter_id: str, query_vector: Sequence[float], query: str, limit: int
    ) -> tuple[Candidate, ...]:
        if self.document_ids is not None and not self.document_ids:
            return ()
        vector = "[" + ",".join(f"{value:.8f}" for value in query_vector) + "]"
        scope_sql = " AND c.document_id = ANY(%s)" if self.document_ids is not None else ""
        sql = """
            SELECT c.matter_id,c.document_id,c.chunk_id,d.display_name,p.page_number,c.text,
                   1-(c.embedding <=> %s::vector) AS score,c.line_start,c.line_end,
                   c.source_version_id,c.excerpt_digest
              FROM review_chunk c
              JOIN review_document d ON (d.matter_id,d.document_id)=(c.matter_id,c.document_id)
              JOIN review_page p ON (p.matter_id,p.document_id,p.page_id)=(c.matter_id,c.document_id,c.page_id)
             WHERE c.matter_id=%s AND c.embedding IS NOT NULL
        """ + scope_sql + """
             ORDER BY c.embedding <=> %s::vector,c.document_id,c.chunk_id LIMIT %s
        """
        parameters: list[object] = [vector, matter_id]
        if self.document_ids is not None:
            parameters.append(sorted(self.document_ids))
        parameters.extend((vector, limit))
        with self._connection_guard():
            with self.connection.cursor() as cursor:
                cursor.execute(sql, tuple(parameters))
                rows = tuple(cursor)
        unit_cache = _search_extraction_units.get()
        if unit_cache is None:
            unit_cache = {}
        return tuple(self._candidate(row, unit_cache) for row in rows)


class HybridRetriever:
    """Fuse lexical matches with an optional dense lane, then rerank the bounded pool."""

    def __init__(
        self, backend: HybridBackend, embedder: EmbeddingAdapter | None, reranker: RerankerAdapter | None,
        lane_limit: int = 100, rerank_limit: int = 40, rrf_k: int = 60,
        minimum_dense_score: float | None = None,
        minimum_rerank_score: float | None = None,
        *, endpoint_failed: Callable[[str, str], None] | None = None,
    ) -> None:
        self.backend = backend
        self.embedder = embedder
        self.reranker = reranker if reranker is not None else DeterministicReranker()
        self.endpoint_failed = endpoint_failed
        self.lane_limit = min(max(lane_limit, 1), 100)
        self.rerank_limit = min(max(rerank_limit, 1), 40)
        self.rrf_k = max(rrf_k, 1)
        if (minimum_dense_score is None) != (minimum_rerank_score is None):
            raise ValueError("dense-only evidence thresholds must be configured together")
        self.minimum_dense_score = minimum_dense_score
        self.minimum_rerank_score = minimum_rerank_score

    def search(
        self,
        matter_id: str,
        query: str,
        limit: int = 8,
        *,
        stage_callback: Callable[[str], None] | None = None,
    ) -> tuple[Candidate, ...]:
        limit = validate_primary_limit(limit)
        if not _tokens(query):
            return ()
        if stage_callback is not None:
            stage_callback("retrieving")
        extraction_token = _search_extraction_units.set({})
        try:
            lexical = tuple(self.backend.lexical(matter_id, query, self.lane_limit))
            dense = ()
            if self.embedder is not None:
                try:
                    query_vector = self.embedder.embed([query])[0]
                except RetrievalGrantRequired:
                    pass
                except EndpointFailure as exc:
                    if self.endpoint_failed is None:
                        raise
                    self.endpoint_failed("EMBEDDING", str(exc))
                else:
                    dense = tuple(self.backend.dense(matter_id, query_vector, query, self.lane_limit))
            lanes = (lexical, dense)
        finally:
            _search_extraction_units.reset(extraction_token)
        if any(item.matter_id != matter_id for lane in lanes for item in lane):
            raise RuntimeError("matter boundary violation in retrieval candidates")
        lexical_keys = {
            (item.matter_id, item.document_id, item.chunk_id) for item in lanes[0]
        }
        dense_scores = {
            (item.matter_id, item.document_id, item.chunk_id): item.score
            for item in lanes[1]
        }
        fused: dict[tuple[str, str, str], Candidate] = {}
        scores: dict[tuple[str, str, str], float] = {}
        for lane in lanes:
            for rank, item in enumerate(lane, start=1):
                key = (item.matter_id, item.document_id, item.chunk_id)
                existing = fused.get(key)
                if existing is not None and (
                    existing.matter_id,
                    existing.document_id,
                    existing.chunk_id,
                    existing.source_name,
                    existing.page_number,
                    existing.text,
                ) != (
                    item.matter_id,
                    item.document_id,
                    item.chunk_id,
                    item.source_name,
                    item.page_number,
                    item.text,
                ):
                    raise RuntimeError("conflicting retrieval candidate identity")
                fused[key] = replace(item, score=0.0)
                scores[key] = scores.get(key, 0.0) + 1.0 / (self.rrf_k + rank)
        def candidate_pool(keys):
            ordered = sorted(keys, key=lambda key: (-scores[key], key))[: self.rerank_limit]
            return tuple(replace(fused[key], score=scores[key]) for key in ordered)

        if stage_callback is not None:
            stage_callback("reranking")
        candidates = candidate_pool(fused)
        try:
            reranked = self.reranker.rerank(query, candidates)
        except EndpointFailure as exc:
            if not isinstance(exc, RetrievalGrantRequired):
                if self.endpoint_failed is None:
                    raise
                self.endpoint_failed("RERANK", str(exc))
            reranked = DeterministicReranker().rerank(query, candidate_pool(lexical_keys))
        if any(item.matter_id != matter_id for item in reranked):
            raise RuntimeError("matter boundary violation after reranking")
        if self.minimum_dense_score is not None:
            minimum_rerank_score = self.minimum_rerank_score
            if minimum_rerank_score is None:  # Constructor enforces the pair.
                raise RuntimeError("dense-only evidence thresholds are incomplete")
            reranked = tuple(
                item
                for item in reranked
                if (item.matter_id, item.document_id, item.chunk_id) in lexical_keys
                or (
                    dense_scores.get(
                        (item.matter_id, item.document_id, item.chunk_id), float("-inf")
                    )
                    >= self.minimum_dense_score
                    and item.score >= minimum_rerank_score
                )
            )
        reranked = rank_exact_record_candidates(
            query,
            reranked,
            matter_id=matter_id,
        )
        reranked = rank_temporal_candidates(query, reranked, matter_id=matter_id)
        return tuple(reranked[:limit])
