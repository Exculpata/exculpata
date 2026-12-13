"""Development-only local evaluation models, fixtures and Review Bench v2 public API."""

from __future__ import annotations

from .retrieval_models import (
    DEFAULT_EMBEDDING_MODEL, DEFAULT_EMBEDDING_REVISION, DEFAULT_RERANKER_MODEL, DEFAULT_RERANKER_REVISION,
)

import hashlib
import os
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Mapping, Sequence

from .native_pdf import PdfPage, extract_pdf_pages as extract_pdf_pages
from .retrieval_candidates import Candidate, EmbeddingAdapter
from .retrieval_adapters import (
    RemoteEmbeddingAdapter as RemoteEmbeddingAdapter, _model_request as _model_request,
    _local_model_request as _local_model_request, _model_numbers as _model_numbers,
    RemoteRerankerAdapter as RemoteRerankerAdapter,
)
from .hybrid_retrieval import (
    DeterministicEmbeddingAdapter, DeterministicReranker as DeterministicReranker,
    InMemoryHybridBackend as InMemoryHybridBackend, PostgresHybridBackend as PostgresHybridBackend,
    HybridRetriever as HybridRetriever,
)
from .postgres_retrieval import (
    PostgresMigrator as PostgresMigrator, _packaged_postgres_migrations as _packaged_postgres_migrations,
    postgres_migration_sql as postgres_migration_sql, apply_postgres_migrations,
    upsert_postgres_document as upsert_postgres_document,
    delete_postgres_document as delete_postgres_document,
    delete_postgres_matter_documents as delete_postgres_matter_documents,
    delete_postgres_matter as delete_postgres_matter,
    retain_postgres_workbench_matters as retain_postgres_workbench_matters,
)


def _in_process_device() -> dict[str, str]:
    """Pass an explicit CPU or GPU device. Unset keeps the library default and stays in-process."""

    device = os.getenv("CASE_REVIEW_MODEL_DEVICE", "").strip()
    return {"device": device} if device else {}
class LazySentenceTransformerEmbedding:
    """Environment-gated SentenceTransformers adapter imported only on first use."""

    def __init__(self, model_name: str, enabled: bool, local_only: bool = True) -> None:
        self._model_name = model_name
        self._enabled = enabled
        self._local_only = local_only
        self._model = None

    @classmethod
    def from_environment(cls) -> "LazySentenceTransformerEmbedding":
        return cls(
            os.getenv("CASE_REVIEW_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL),
            os.getenv("CASE_REVIEW_ENABLE_MODELS") == "1",
            os.getenv("CASE_REVIEW_MODEL_LOCAL_ONLY", "1") != "0",
        )

    @property
    def available(self) -> bool:
        return self._enabled

    def embed(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        if not self._enabled:
            raise RuntimeError("model-backed meaning search is not enabled")
        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError as exc:
                raise RuntimeError("model-backed meaning search is unavailable") from exc
            try:
                kwargs: dict[str, object] = {
                    "local_files_only": self._local_only,
                    "trust_remote_code": False,
                    **_in_process_device(),
                }
                if self._model_name == DEFAULT_EMBEDDING_MODEL and not Path(self._model_name).exists():
                    kwargs["revision"] = DEFAULT_EMBEDDING_REVISION
                if kwargs.get("device") == "cpu" or not kwargs.get("device"):
                    try:
                        import torch

                        if not torch.cuda.is_available():
                            kwargs["model_kwargs"] = {"dtype": torch.float32}
                    except Exception as exc:
                        import logging

                        logging.getLogger(__name__).debug("CPU dtype probe skipped (%s)", type(exc).__name__)
                self._model = SentenceTransformer(self._model_name, **kwargs)
                self._model.max_seq_length = min(int(getattr(self._model, "max_seq_length", 512) or 512), 512)
            except Exception as exc:
                raise RuntimeError("model-backed meaning search is unavailable") from exc
        bounded = [text[:2400] for text in texts]
        rows: list[tuple[float, ...]] = []
        for start in range(0, len(bounded), 8):
            chunk = bounded[start : start + 8]
            values = self._model.encode(chunk, normalize_embeddings=True)
            rows.extend(tuple(float(value) for value in row) for row in values)
        return tuple(rows)


class LazySentenceTransformerReranker:
    """Environment-gated CrossEncoder-compatible reranker loaded on first use."""

    def __init__(self, model_name: str, enabled: bool, local_only: bool = True) -> None:
        self._model_name = model_name
        self._enabled = enabled
        self._local_only = local_only
        self._model = None

    @classmethod
    def from_environment(cls) -> "LazySentenceTransformerReranker":
        return cls(
            os.getenv("CASE_REVIEW_RERANKER_MODEL", DEFAULT_RERANKER_MODEL),
            os.getenv("CASE_REVIEW_ENABLE_MODELS") == "1",
            os.getenv("CASE_REVIEW_MODEL_LOCAL_ONLY", "1") != "0",
        )

    @property
    def available(self) -> bool:
        return self._enabled

    def rerank(self, query: str, candidates: Sequence[Candidate]) -> tuple[Candidate, ...]:
        if not self._enabled:
            raise RuntimeError("model-backed ranking is not enabled")
        if self._model is None:
            try:
                from sentence_transformers import CrossEncoder
            except ImportError as exc:
                raise RuntimeError("model-backed ranking is unavailable") from exc
            try:
                options = _in_process_device()
                if self._model_name == DEFAULT_RERANKER_MODEL and not Path(self._model_name).exists():
                    options["revision"] = DEFAULT_RERANKER_REVISION
                self._model = CrossEncoder(self._model_name, local_files_only=self._local_only,
                                           trust_remote_code=False, **options)
            except Exception as exc:
                raise RuntimeError("model-backed ranking is unavailable") from exc
        scores = self._model.predict([(query, item.text) for item in candidates])
        ranked = [replace(item, score=float(score)) for item, score in zip(candidates, scores, strict=True)]
        return tuple(sorted(ranked, key=lambda item: (-item.score, item.page_number, item.chunk_id)))


def evaluation_adapters():
    """Select the v2 pair once, preserving the lexical fallback if either is unavailable."""
    worker_url = os.getenv("CASE_REVIEW_MODEL_WORKER_URL")
    if worker_url and os.getenv("CASE_REVIEW_ENABLE_MODELS") == "1":
        embedding, reranker = RemoteEmbeddingAdapter(worker_url), RemoteRerankerAdapter(worker_url)
    else:
        embedding = LazySentenceTransformerEmbedding.from_environment()
        reranker = LazySentenceTransformerReranker.from_environment()
    if embedding.available and reranker.available:
        return embedding, reranker, True
    return DeterministicEmbeddingAdapter(), DeterministicReranker(), False


def initialize_postgres_demo(
    connection,
    pages_by_matter: Mapping[str, Sequence[PdfPage]],
    *,
    embedder: EmbeddingAdapter | None = None,
) -> None:
    """Apply the owned schema and idempotently seed only the generated demo pages."""
    transaction = connection.transaction() if connection.autocommit else nullcontext()
    with transaction, connection.cursor() as cursor:
        apply_postgres_migrations(cursor)
        active_embedder = embedder or DeterministicEmbeddingAdapter()
        for matter_id, pages in pages_by_matter.items():
            vectors = active_embedder.embed([page.text for page in pages])
            if len(vectors) != len(pages) or any(len(vector) != 768 for vector in vectors):
                raise RuntimeError("embedding adapter returned an invalid page-vector batch")
            display = "North Entrance Review" if matter_id == "matter-alpha" else "South Entrance Review"
            cursor.execute(
                "INSERT INTO review_matter(matter_id,display_name) VALUES (%s,%s) "
                "ON CONFLICT (matter_id) DO UPDATE SET display_name=EXCLUDED.display_name",
                (matter_id, display),
            )
            cursor.execute(
                "INSERT INTO review_document(matter_id,document_id,display_name,media_type,page_count) "
                "VALUES (%s,'synthetic-report','Synthetic incident report.pdf','application/pdf',%s) "
                "ON CONFLICT (matter_id,document_id) DO UPDATE SET page_count=EXCLUDED.page_count",
                (matter_id, len(pages)),
            )
            cursor.execute(
                "INSERT INTO review_source_version(matter_id,document_id,source_version_id,content_digest,byte_size,media_type,storage_key,status) "
                "VALUES (%s,'synthetic-report','synthetic-v1',%s,0,'application/pdf','packaged-synthetic','ready') "
                "ON CONFLICT (matter_id,document_id,source_version_id) DO UPDATE SET status='ready'",
                (matter_id, hashlib.sha256(b''.join(page.text.encode('utf-8') for page in pages)).hexdigest()),
            )
            for page, page_vector in zip(pages, vectors, strict=True):
                page_id = f"page-{page.page_number}"
                chunk_id = f"page-{page.page_number}-chunk-1"
                cursor.execute(
                    "INSERT INTO review_page(matter_id,document_id,page_id,page_number,text,source_version_id) "
                    "VALUES (%s,'synthetic-report',%s,%s,%s,'synthetic-v1') "
                    "ON CONFLICT (matter_id,document_id,page_id) DO UPDATE SET text=EXCLUDED.text",
                    (matter_id, page_id, page.page_number, page.text),
                )
                vector = "[" + ",".join(f"{value:.8f}" for value in page_vector) + "]"
                cursor.execute(
                    "INSERT INTO review_chunk(matter_id,document_id,page_id,chunk_id,ordinal,text,embedding,source_version_id,excerpt_digest) "
                    "VALUES (%s,'synthetic-report',%s,%s,0,%s,%s::vector,'synthetic-v1',%s) "
                    "ON CONFLICT (matter_id,document_id,chunk_id) DO UPDATE SET "
                    "text=EXCLUDED.text,embedding=EXCLUDED.embedding",
                    (matter_id, page_id, chunk_id, page.text, vector, hashlib.sha256(page.text.encode('utf-8')).hexdigest()),
                )
            cursor.execute(
                "INSERT INTO review_processing_state(matter_id,document_id,stage,state,completed_units,total_units,source_version_id) "
                "VALUES (%s,'synthetic-report','native extraction','ready',%s,%s,'synthetic-v1') "
                "ON CONFLICT (matter_id,document_id,stage) DO UPDATE SET "
                "state='ready',completed_units=EXCLUDED.completed_units,total_units=EXCLUDED.total_units",
                (matter_id, len(pages), len(pages)),
            )
    if not connection.autocommit:
        connection.commit()


def connect_postgres_from_environment():
    """Return an optional development connection; failure intentionally triggers fallback."""
    dsn = os.getenv("CASE_REVIEW_POSTGRES_DSN")
    if not dsn:
        return None
    try:
        import psycopg
        return psycopg.connect(dsn, connect_timeout=1)
    except Exception:
        return None
