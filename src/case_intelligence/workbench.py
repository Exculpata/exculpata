"""Compose workspace services, session guards, workers and the single application."""

from __future__ import annotations

from .app_context import query_url as _query_url
from .request_authority import _MatterResponseSendLeaseMiddleware as _MatterResponseSendLeaseMiddleware

from case_intelligence.legacy_names import LEGACY_ENV_PREFIX

from time import monotonic
import argparse
import ipaddress
import json
import logging
import os
import socket
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace as dataclass_replace
import inspect
from pathlib import Path
from typing import Any, Callable, Iterable

import anyio
import uvicorn
from fastapi import FastAPI, Request
from fastapi.datastructures import DefaultPlaceholder
from fastapi.params import Body as FastApiBody, Depends as FastApiDepends, Param as FastApiParam
from fastapi.responses import FileResponse, Response
from fastapi.routing import APIRoute, request_response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .compat_env import env, response_headers
from .static_assets import asset_url
from .source_cache import SourceCacheLock, source_cache_guard
from .source_find import highlight_find
from .answer_jobs import AnswerCoordinator
from .answer_queries import MAX_SEARCH_CHARS as MAX_SEARCH_CHARS
from .answer_presentation import GENERATED_REVIEW_NOTICE, answer_introduction, answer_limitation, answer_passages, modality_coverage_notice, research_content, rejected_answer_notice, review_rejection_notice
from .branding import PRODUCT_DESCRIPTION, PRODUCT_NAME, PRODUCT_TAGLINE
from .exact_search_results import ExactSearchBackend
from .indexed_search import IndexedExactSearchBackend
from .identity import (
    LOGIN_CHALLENGE_COOKIE as LOGIN_CHALLENGE_COOKIE,
    IdentityService,
    KerberosSettings,
    LocalAccountSettings,
    local_principal_enabled,
    resolve_auth_mode,
    OidcProviderClient,
    OidcSettings,
)
from .full_text_review import iter_text_export
from .text_ledger_response import TextLedgerStreamingResponse
from .generation import (
    GeneratorClient,
    GroundedGenerationService,
    generator_from_environment,
)
from .workbench_retrieval import WorkbenchRetrieval
from .answer_question_drafts import AnswerQuestionDrafts
from .ingestion import IngestionCoordinator
from .report_compilation_flow import ReportCompilationFlow
from .media_enrichment import enrich_transcript
from .speech_endpoint import transcribe_recording
from .media_evidence import (
    MediaCoordinator, MediaProcessor, TranscriptionV2Client,
    render_clip,
)
from .managed_storage import ManagedMatterStorage, StoragePolicy, storage_reserve_notice
from .malware_scan import MalwareScanner, scanner_from_environment, scanner_status
from .media_playback import BrowserPlaybackCoordinator
from .pilot_uploads import PilotStore, RawUploadLimitMiddleware
from .source_ocr import pdf_ocr_mode
from .postgres_settings import postgres_dsn_from_environment
from .embedding_index import MISSING_EMBEDDINGS, note_populated_index
from .postgres_retrieval import (
    apply_postgres_migrations,
)
from .source_locations import (
    SourceLocationRegistry,
    source_registry_from_environment,
)
from .service_endpoints import open_service_request, validate_service_endpoint
from .workspace_store import WorkspaceStore
from .store_records import MatterRecord as MatterRecord
from .workflow_jobs import (
    ResearchCoordinator,
    ReviewCoordinator,
)
from .export_contracts import ExportArtifact
from .workbench_views import (
    _backup_status_projection, MediaSummaryFailureView as MediaSummaryFailureView, _media_summary_failure_view, WorkbenchCitation,
    _READER_STATE_KEYS, _source_browse_href, _source_find_href, _entity_context_href,
    _source_review_return_href, _workspace_citation_href,
)
from .workbench_lifecycle import MatterLifecycle, MatterMaintenanceCoordinator
from .workbench_sources import SourceLibrary
from .workbench_support import SourceSupport, _source_coverage
from .workbench_discovery import AutomaticDiscovery, AutomaticDiscoveryCoordinator, AutomaticDiscoveryPass as AutomaticDiscoveryPass, LOGGER
from .workbench_notebook import NotebookActions
from .workbench_reports import ReportActions
from .workbench_index import SourceIndex
from .workbench_answers import FocusedAnswers, MAX_QUESTION_CHARS, ANSWER_STAGE_LABELS, _focused_answer_scope as _focused_answer_scope
from .workbench_synthesis import SourceReview
from .workbench_research import ResearchActions


PACKAGE_ROOT = Path(__file__).resolve().parent
_AUDIT_DEVICE_REPLAY = "auth.device.replay"
PROJECT_ROOT = PACKAGE_ROOT.parents[1]
DEFAULT_RUNTIME = PROJECT_ROOT / ".tmp/milestone-a-workbench"
MAX_UPLOAD_PREFLIGHT_REQUEST_BYTES = 6 * 1024 * 1024


class CaseIntelligenceWorkbench(
    MatterLifecycle, SourceLibrary, SourceSupport, AutomaticDiscovery, NotebookActions, ReportActions,
    SourceIndex, FocusedAnswers, SourceReview, ResearchActions,
    AnswerQuestionDrafts, WorkbenchRetrieval,
):
    """Matter-isolated Milestone A runtime behind an explicit actor boundary."""

    def __init__(
        self,
        runtime_dir: Path,
        *,
        generator: GeneratorClient | None = None,
        postgres_connection=None,
        embedding=None,
        reranker=None,
        learned_retrieval: bool | None = None,
        source_registry: SourceLocationRegistry | None = None,
        background_ingestion: bool = False,
        ingestion_workers: int = 2,
        answer_workers: int = 2,
        media_processor: MediaProcessor | None = None,
        media_poll_seconds: float = 2.0,
        managed_storage_root: Path | None = None,
        storage_policy: StoragePolicy | None = None,
        malware_scanner: MalwareScanner | None = None,
        malware_scan_mode: str | None = None,
        exact_search_backend: ExactSearchBackend | None = None,
        principal_enabled: Callable[[str, str], bool] | None = None,
    ) -> None:
        self.runtime_dir = Path(runtime_dir).absolute()
        self.exact_search_backend = exact_search_backend or IndexedExactSearchBackend()
        self._prepare_runtime()
        self.storage_policy = storage_policy or StoragePolicy.from_environment()
        configured_storage = managed_storage_root
        if configured_storage is None:
            configured_value = os.getenv(
                "CASE_INTELLIGENCE_MANAGED_STORAGE_ROOT", ""
            ).strip()
            configured_storage = Path(configured_value) if configured_value else None
        if configured_storage is None:
            self.storage = ManagedMatterStorage.legacy_runtime(
                self.runtime_dir, policy=self.storage_policy
            )
        else:
            legacy_matters = self.runtime_dir / "matters"
            if legacy_matters.exists() and any(legacy_matters.iterdir()):
                raise RuntimeError(
                    "legacy matter bytes require an explicit migration before managed storage activation"
                )
            self.storage = ManagedMatterStorage(
                Path(configured_storage).absolute(),
                policy=self.storage_policy,
                require_marker=True,
            )
        self.workspace = WorkspaceStore(self.runtime_dir / "workbench.sqlite", principal_enabled=principal_enabled)
        self.workspace.observe_model_destinations()
        self.workspace.case_lifecycle.discard_confirmations_on_startup()
        from .entity_unit_reader import EntityUnitReader
        self.entity_unit_reader = EntityUnitReader()
        self.workspace.recover_interrupted_matter_purges()
        self.workspace.recover_running_analysis_runs()
        self._stores: dict[str, PilotStore] = {}
        self._install_lifecycle_catalog_hooks()
        self._store_lock = SourceCacheLock(lambda: self.workspace._lock)
        self._matter_source_locks: dict[str, threading.RLock] = {}
        self._storage_reservation_lock = threading.RLock()
        self._playback_reservations: dict[tuple[str, str], int] = {}
        self._preservation_reservations: dict[str, int] = {}
        self._clip_export_lock = threading.RLock()
        self._clip_exports: dict[str, set[Path]] = {}
        self._response_lease_lock = threading.RLock()
        self._response_leases: dict[str, set[str]] = {}
        self._reconcile_clip_exports()
        self.malware_scanner = malware_scanner or scanner_from_environment()
        self.malware_scan_mode = (
            malware_scan_mode
            if malware_scan_mode is not None
            else os.getenv("CASE_INTELLIGENCE_MALWARE_SCAN_MODE", "extended")
        ).strip().casefold()
        if self.malware_scan_mode not in {"disabled", "extended", "all"}:
            raise RuntimeError("CASE_INTELLIGENCE_MALWARE_SCAN_MODE is invalid")
        self._postgres_lock = threading.RLock()
        self.source_registry = source_registry or source_registry_from_environment()
        self.background_ingestion = bool(background_ingestion)
        self.ingestion: IngestionCoordinator | None = None
        self.media: MediaCoordinator | None = None
        self.playback: BrowserPlaybackCoordinator | None = None
        self.answers: AnswerCoordinator | None = None
        self.research: ResearchCoordinator | None = None
        self.full_review: ReviewCoordinator | None = None
        self.maintenance: MatterMaintenanceCoordinator | None = None
        self.automatic_discovery: AutomaticDiscoveryCoordinator | None = None
        self._automatic_discovery_reported: set[str] = set()
        try:
            generation_concurrency = int(
                os.getenv("CASE_INTELLIGENCE_GENERATION_CONCURRENCY", "2")
            )
        except ValueError:
            generation_concurrency = 2
        self.generator = GroundedGenerationService(
            generator or generator_from_environment(),
            maximum_active=generation_concurrency,
        )
        configured_postgres_dsn = postgres_dsn_from_environment()
        self._postgres_projection_configured = bool(
            postgres_connection is not None or configured_postgres_dsn
        )
        self.postgres_connection = postgres_connection
        self._owns_postgres = False
        if self.postgres_connection is None:
            self.postgres_connection = self._connect_postgres(configured_postgres_dsn)
            self._owns_postgres = self.postgres_connection is not None
        self._configure_retrieval(embedding, reranker, learned_retrieval)
        if learned_retrieval is None:
            learned_retrieval = self.embedding is not None or self.reranker is not None
        self.learned_retrieval = bool(learned_retrieval and self.postgres_connection is not None)
        self.postgres_ready = False
        if self.postgres_connection is not None:
            try:
                with self.postgres_connection.cursor() as cursor:
                    apply_postgres_migrations(cursor)
                self.postgres_connection.commit()
                self.postgres_ready = True
            except Exception:
                logging.getLogger(__name__).warning("PostgreSQL schema migration failed; vector retrieval disabled")
                self.postgres_connection.rollback()
                self.learned_retrieval = False
        self.embedding_index_warning = self._embedding_index_warning() if self._embedding_selected else ""
        if self.embedding_status == "endpoint verified" and not self.embedding_index_warning:
            from .retrieval_endpoints import require_index_identity
            try:
                require_index_identity(require_record=True, check_fingerprint=True)
            except RuntimeError as exc:
                self.embedding_index_warning = str(exc)
        if self.embedding_index_warning:
            LOGGER.warning("%s", self.embedding_index_warning)
        from .artifact_inspection import ArtifactInspection
        self.artifact_inspection = ArtifactInspection(resolve_matter=self._matter_by_id, resolve_store=self.source_store,
                                                      lifecycle=self.workspace.matter_lifecycle)
        self._rebuild_all_indexes()
        if self.background_ingestion:
            self.ingestion = IngestionCoordinator(
                self.workspace,
                self.source_registry,
                self.storage.ingestion_staging,
                resolve_matter=self._matter_by_id,
                resolve_store=self.source_store,
                index_document=self._index_document,
                workers=ingestion_workers,
            )
        configured_processor = media_processor or TranscriptionV2Client.from_environment()
        self.media = MediaCoordinator(
            self.workspace,
            configured_processor,
            resolve_matter=self._matter_by_id,
            resolve_store=self.source_store,
            project_transcript=self._project_media_transcript,
            transcribe_recording=transcribe_recording,
            enrich_transcript=enrich_transcript,
            summarize_transcript=self._summarize_media_transcript,
            poll_seconds=media_poll_seconds,
        )
        self.playback = BrowserPlaybackCoordinator(
            resolve_matter=self._matter_by_id,
            resolve_store=self.source_store,
            reserve_capacity=self.reserve_temporary_space,
            release_capacity=self.release_temporary_space,
            admit_matter=lambda matter: (
                self.workspace.matter_lifecycle(matter.matter_id).state == "active"
            ),
        )
        from .matter_search import MatterSearchService

        self.matter_search = MatterSearchService()
        self.answers = AnswerCoordinator(
            self.workspace,
            process=self._process_answer_job,
            finish=self._finish_answer_job,
            workers=answer_workers,
        )
        try:
            research_workers = int(
                os.getenv("CASE_INTELLIGENCE_RESEARCH_WORKERS", "1")
            )
        except ValueError:
            research_workers = 1
        try:
            review_workers = int(
                os.getenv("CASE_INTELLIGENCE_FULL_REVIEW_WORKERS", "1")
            )
        except ValueError:
            review_workers = 1
        try:
            review_source_concurrency = int(
                os.getenv("CASE_INTELLIGENCE_FULL_REVIEW_SOURCE_CONCURRENCY", "2")
            )
        except ValueError:
            review_source_concurrency = 2
        self.research = ResearchCoordinator(
            self.workspace,
            process=self._process_research_job,
            finish=self._finish_research_job,
            workers=research_workers,
        )
        self.full_review = ReviewCoordinator(
            self.workspace,
            process=self._process_review_decision,
            record=self._record_review_decision,
            finish=self._finish_review_run,
            workers=review_workers,
            source_concurrency=review_source_concurrency,
        )
        self.report_compilation = ReportCompilationFlow(self,
            full_text_support_resolver=self._resolve_full_text_report_support)
        if os.getenv("CASE_INTELLIGENCE_MAINTENANCE_ENABLED", "").strip().casefold() in {
            "1",
            "true",
            "yes",
            "on",
        }:
            try:
                maintenance_interval = float(
                    os.getenv("CASE_INTELLIGENCE_MAINTENANCE_INTERVAL_SECONDS", "900")
                )
            except ValueError:
                maintenance_interval = 900.0
            self.maintenance = MatterMaintenanceCoordinator(
                self.run_maintenance_once,
                interval_seconds=maintenance_interval,
            )
        if os.getenv("CASE_INTELLIGENCE_AUTOMATIC_DISCOVERY", "").strip().casefold() in {
            "1",
            "true",
            "yes",
            "on",
        }:
            self.automatic_discovery = AutomaticDiscoveryCoordinator(
                self.automatic_discovery_pass
            )

    def _prepare_runtime(self) -> None:
        if self.runtime_dir.exists() and (
            self.runtime_dir.is_symlink() or not self.runtime_dir.is_dir()
        ):
            raise RuntimeError("workbench runtime directory is unsafe")
        self.runtime_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    @staticmethod
    def _connect_postgres(dsn: str):
        if not dsn:
            return None
        try:
            import psycopg

            return psycopg.connect(dsn, connect_timeout=2, autocommit=True)
        except Exception:
            logging.getLogger(__name__).warning("PostgreSQL connection failed; vector retrieval unavailable")
            return None

    @staticmethod
    def _retrieval_worker_ready(url: str) -> bool:
        try:
            endpoint = validate_service_endpoint(
                url,
                environment_name="CASE_INTELLIGENCE_RETRIEVAL_ALLOWED_HOSTS",
                label="retrieval worker endpoint",
                schemes=frozenset({"http"}),
                origin_only=True,
            )
        except ValueError:
            return False
        try:
            with open_service_request(endpoint + "/health", timeout=2, environment_name="CASE_INTELLIGENCE_RETRIEVAL_ALLOWED_HOSTS") as response:
                payload = json.load(response)
            return bool(
                isinstance(payload, dict)
                and payload.get("status") == "ok"
                and payload.get("embedding_loaded") is True
                and payload.get("reranker_loaded") is True
            )
        except Exception:
            return False

    def close(self) -> None:
        if getattr(self, "review_sweep", None) is not None:
            self.review_sweep.close()
        self.artifact_inspection.close()
        if self.automatic_discovery is not None:
            self.automatic_discovery.close()
        if self.maintenance is not None:
            self.maintenance.close()
        if getattr(self, "report_compilation", None) is not None:
            self.report_compilation.close()
        if self.full_review is not None:
            self.full_review.close()
        if self.research is not None:
            self.research.close()
        if self.answers is not None:
            self.answers.close()
        if self.playback is not None:
            self.playback.close()
        if self.media is not None:
            self.media.close()
        if self.ingestion is not None:
            self.ingestion.close()
        with source_cache_guard(self):
            stores = tuple(self._stores.values())
            self._stores.clear()
        for store in stores:
            store.close()
        self.workspace.close()
        if self.postgres_connection is not None:
            self.postgres_connection.close()

    def _embedding_index_warning(self) -> str:
        from .embedding_index import (
            UNKNOWN_WARNING, configured_embedding, embedding_change_warning,
            embedding_index_path, load_embedding_index,
        )

        if self.postgres_ready and self.postgres_connection is not None:
            if embedding_index_path() is None:
                return UNKNOWN_WARNING
            try:
                with self.postgres_connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT EXISTS (SELECT 1 FROM review_chunk WHERE embedding IS NOT NULL), "
                        "EXISTS (SELECT 1 FROM review_chunk WHERE embedding IS NULL)"
                    )
                    populated, missing = cursor.fetchone()
            except Exception:
                return UNKNOWN_WARNING
            if missing:
                return MISSING_EMBEDDINGS
            return note_populated_index(populated=populated)
        path = embedding_index_path()
        if path is None:
            return ""
        model, revision = configured_embedding()
        return embedding_change_warning(load_embedding_index(path), model=model, revision=revision)

    def capabilities(self) -> dict[str, str]:
        storage = self.storage_capacity_projection(include_managed_usage=False)
        malware = scanner_status(self.malware_scanner)
        client = getattr(self.generator, "client", None)
        refresh = getattr(client, "refresh_schema_status", None)
        if callable(refresh):
            refresh()
        schema_mode = str(getattr(client, "schema_mode", "unprobed") or "unprobed")
        schema_label = {
            "verified": "verified",
            "validate_and_retry": "not enforced / validated locally",
            "refused": "refused",
            "unreachable": "not checked",
        }.get(schema_mode, "not checked")
        index_status = "unavailable"
        if self.postgres_ready and self._embedding_selected:
            index_status = self._embedding_blocker() or "ready"
        embedding_ready = self.learned_retrieval and self.embedding is not None and index_status == "ready"
        if embedding_ready and self.reranker is not None:
            search = "word + meaning"
        elif embedding_ready:
            search = "word search with embeddings"
        elif self.learned_retrieval and self.reranker is not None:
            search = "word search with reranking"
        else:
            search = "word search only"
        return {
            "search": search,
            "embedding": self.embedding_status,
            "reranking": self.rerank_status,
            "embedding_index": index_status,
            "answering": "ready" if self.generator.available else "temporarily unavailable",
            "schema_enforcement": schema_label,
            "schema_detail": str(getattr(client, "schema_detail", "") or ""),
            "model_qualification": str(getattr(client, "model_notice", "") or ""),
            "embedding_index_warning": index_status if index_status not in {"ready", "unavailable"} else "",
            "source_review": "ready",
            "ingestion": "background queue" if self.background_ingestion else "request-bound",
            "ocr": pdf_ocr_mode(),
            "malware_scan": (
                "not required"
                if self.malware_scan_mode == "disabled"
                else (
                    "ready"
                    if malware.ready
                    else "administrator setup required"
                )
            ),
            "transcription": (
                "external speech API"
                if self.media is not None and self.media.available and getattr(self.media, "external_asr_configured", False)
                else (
                    "local WhisperX v2"
                    if self.media is not None and self.media.available
                    else "temporarily unavailable"
                )
            ),
            "postgres": (
                "ready"
                if self.postgres_ready
                else ("unavailable" if self._postgres_projection_configured else "not configured")
            ),
            "storage": "ready" if storage["ready"] else "capacity attention required",
        }


_LOGIN_TRUST_WARNINGS: dict[str, float] = {}
_LOGIN_TRUST_WARNING_LOCK = threading.Lock()


def _local_login_trust_warning(kind: str, message: str, *, once: bool = False) -> None:
    with _LOGIN_TRUST_WARNING_LOCK:
        now = monotonic()
        previous = _LOGIN_TRUST_WARNINGS.get(kind)
        if previous is not None and (once or now - previous < 300):
            return
        _LOGIN_TRUST_WARNINGS[kind] = now
    LOGGER.warning(message)


def _local_login_client_key(
    request: Request, trusted_gateway_peers: tuple[str, ...] | None = None,
) -> str:
    """Use one gateway-written IP literal only after checking its direct TCP peer."""
    peer = request.client.host if request.client is not None else "unknown"
    values = request.headers.getlist("x-forwarded-for")
    configured = env(f"{LEGACY_ENV_PREFIX}LOCAL_LOGIN_TRUST_GATEWAY", "")
    container = env(f"{LEGACY_ENV_PREFIX}ALLOW_CONTAINER_BIND", "") == "1"
    if container and not configured:
        _local_login_trust_warning("unset", "Local login gateway trust is unset in container mode.", once=True)
    if trusted_gateway_peers is None:
        trusted_gateway_peers = ()
        if configured == "1":
            try:
                trusted_gateway_peers = tuple(
                    str(ipaddress.ip_address(address[0])) for family, _, _, _, address in socket.getaddrinfo(
                        "gateway", None, type=socket.SOCK_STREAM,
                    ) if family in {socket.AF_INET, socket.AF_INET6}
                )
                if not trusted_gateway_peers:
                    raise ValueError("no gateway addresses")
            except (OSError, ValueError):
                _local_login_trust_warning("resolve", "Local login gateway resolution failed; using the direct peer.")
    try:
        trusted = {ipaddress.ip_address(value) for value in trusted_gateway_peers}
        trusted = {getattr(address, "ipv4_mapped", None) or address for address in trusted}
        address = ipaddress.ip_address(peer)
        is_trusted = (getattr(address, "ipv4_mapped", None) or address) in trusted
    except ValueError:
        is_trusted = False
    if not is_trusted:
        if values and (container or configured == "1"):
            _local_login_trust_warning("untrusted", "Local login ignored a forwarded header from an untrusted peer.")
        return peer
    try:
        if len(values) != 1 or len(values[0]) > 45 or "%" in values[0]:
            raise ValueError("invalid forwarded header")
        return str(ipaddress.ip_address(values[0]))
    except ValueError:
        _local_login_trust_warning("malformed", "Local login gateway header is missing or malformed; using the direct peer.")
        return peer


_ROUTE_BLUEPRINT_LOCK = threading.Lock()
_ROUTE_BLUEPRINT_CACHE: dict[tuple[Any, ...], _RouteBlueprint] = {}
_MAX_ROUTE_BLUEPRINTS = 1024


@dataclass(frozen=True, slots=True)
class _RouteBlueprint:
    name: str
    path_regex: Any
    path_format: str
    param_convertors: dict[str, Any]
    methods: frozenset[str]
    unique_id: str
    status_code: int | None
    description: str
    response_fields: dict[Any, Any]
    dependant: Any
    body_field: Any
    embed_body_fields: bool
    is_sse_stream: bool
    is_json_stream: bool
    stream_item_type: Any
    response_model: Any
    response_field: Any
    stream_item_field: Any
    response_class: Any
    generate_unique_id_function: Any
    strict_content_type: Any
    dep_codes: tuple[Any, ...]


def _hashable_option(value: Any) -> tuple[bool, Any]:
    if isinstance(value, DefaultPlaceholder):
        ok, inner = _hashable_option(value.value)
        return (ok, ("_DefaultPlaceholder", inner)) if ok else (False, None)
    try:
        hash(value)
    except TypeError:
        return False, None
    return True, value


def _fingerprint_param_default(value: Any, live_param_deps: list[Callable[..., Any]]) -> tuple[bool, Any]:
    if isinstance(value, FastApiDepends):
        dep = value.dependency
        if not inspect.isfunction(dep) or hasattr(dep, "__wrapped__"):
            return False, None
        live_param_deps.append(dep)
        return True, ("Depends", dep.__code__, value.use_cache)
    if isinstance(value, (FastApiParam, FastApiBody)):
        try:
            default_sig = ("_empty_list",) if isinstance(value.default, list) and not value.default else value.default
            meta = tuple(
                (type(item), tuple(sorted(item.__dict__.items()))) if hasattr(item, "__dict__") else item
                for item in value.metadata
            )
            key = (
                type(value),
                default_sig,
                value.default_factory,
                value.alias,
                value.title,
                value.description,
                value.deprecated,
                getattr(value, "in_", None),
                getattr(value, "media_type", None),
                getattr(value, "embed", None),
                getattr(value, "include_in_schema", None),
                meta,
            )
            hash(key)
        except TypeError:
            return False, None
        return True, key
    return _hashable_option((type(value), value))


def _build_route_cache_key(
    path: str,
    endpoint: Any,
    kwargs: dict[str, Any],
) -> tuple[tuple[Any, ...] | None, list[Callable[..., Any]]]:
    if not inspect.isfunction(endpoint) or hasattr(endpoint, "__wrapped__"):
        return None, []
    if kwargs.get("callbacks") or kwargs.get("responses"):
        return None, []
    try:
        annotations_sig = tuple(sorted(endpoint.__annotations__.items()))
        hash(annotations_sig)
    except TypeError:
        return None, []

    live_param_deps: list[Callable[..., Any]] = []
    defaults_sig: list[Any] = []
    for default in endpoint.__defaults__ or ():
        ok, fp = _fingerprint_param_default(default, live_param_deps)
        if not ok:
            return None, []
        defaults_sig.append(fp)

    kwdefaults_sig: list[tuple[str, Any]] = []
    kwdefaults = endpoint.__kwdefaults__ or {}
    if kwdefaults:
        code = endpoint.__code__
        kw_names = code.co_varnames[code.co_argcount : code.co_argcount + code.co_kwonlyargcount]
        for param_name in kw_names:
            if param_name in kwdefaults:
                ok, fp = _fingerprint_param_default(kwdefaults[param_name], live_param_deps)
                if not ok:
                    return None, []
                kwdefaults_sig.append((param_name, fp))

    live_route_deps: list[Callable[..., Any]] = []
    route_deps_sig: list[Any] = []
    for dep_item in kwargs.get("dependencies") or ():
        if not isinstance(dep_item, FastApiDepends):
            return None, []
        dep_fn = dep_item.dependency
        if not inspect.isfunction(dep_fn) or hasattr(dep_fn, "__wrapped__"):
            return None, []
        live_route_deps.append(dep_fn)
        route_deps_sig.append((dep_fn.__code__, dep_item.use_cache))

    methods = kwargs.get("methods")
    methods_sig = tuple(sorted(method.upper() for method in (methods or ["GET"])))

    option_names = (
        "response_model",
        "status_code",
        "name",
        "operation_id",
        "response_model_include",
        "response_model_exclude",
        "response_model_by_alias",
        "response_model_exclude_unset",
        "response_model_exclude_defaults",
        "response_model_exclude_none",
        "include_in_schema",
        "response_class",
        "generate_unique_id_function",
        "strict_content_type",
    )
    options_sig: list[Any] = []
    for opt_name in option_names:
        if opt_name in kwargs:
            ok, hashed = _hashable_option(kwargs[opt_name])
            if not ok:
                return None, []
            options_sig.append((opt_name, hashed))

    cache_key = (
        path,
        endpoint.__code__,
        endpoint.__name__,
        methods_sig,
        annotations_sig,
        tuple(defaults_sig),
        tuple(kwdefaults_sig),
        tuple(route_deps_sig),
        tuple(options_sig),
    )
    # FastAPI places route-level dependencies before parameter-level dependencies.
    return cache_key, [*live_route_deps, *live_param_deps]


class _CachedSchemaAPIRoute(APIRoute):
    """Reuse immutable FastAPI/Pydantic parameter schemas across workbench app instances.

    Every route instance binds fresh closures (endpoint and dependencies),
    dependency_overrides_provider, and ASGI request handler so no mutable state
    ever crosses between workbench instances. Any unhashable, nested-dependency,
    or unrecognized route shape fails closed to ``super().__init__``.
    """

    def __init__(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:
        cache_key, live_deps = _build_route_cache_key(path, endpoint, kwargs)
        if cache_key is None:
            super().__init__(path, endpoint, **kwargs)
            return

        with _ROUTE_BLUEPRINT_LOCK:
            blueprint = _ROUTE_BLUEPRINT_CACHE.get(cache_key)

        if blueprint is not None and (
            len(live_deps) == len(blueprint.dep_codes)
            and all(dep.__code__ is code for dep, code in zip(live_deps, blueprint.dep_codes, strict=True))
        ):
            self.path = path
            self.endpoint = endpoint
            self.stream_item_type = blueprint.stream_item_type
            self.summary = kwargs.get("summary")
            self.response_description = kwargs.get("response_description", "Successful Response")
            self.deprecated = kwargs.get("deprecated")
            self.operation_id = kwargs.get("operation_id")
            self.response_model_include = kwargs.get("response_model_include")
            self.response_model_exclude = kwargs.get("response_model_exclude")
            self.response_model_by_alias = kwargs.get("response_model_by_alias", True)
            self.response_model_exclude_unset = kwargs.get("response_model_exclude_unset", False)
            self.response_model_exclude_defaults = kwargs.get("response_model_exclude_defaults", False)
            self.response_model_exclude_none = kwargs.get("response_model_exclude_none", False)
            self.include_in_schema = kwargs.get("include_in_schema", True)
            self.response_class = blueprint.response_class
            self.dependency_overrides_provider = kwargs.get("dependency_overrides_provider")
            self.callbacks = kwargs.get("callbacks")
            self.openapi_extra = kwargs.get("openapi_extra")
            self.generate_unique_id_function = blueprint.generate_unique_id_function
            self.strict_content_type = blueprint.strict_content_type
            self.tags = list(kwargs.get("tags") or [])
            self.responses = dict(kwargs.get("responses") or {})
            self.name = blueprint.name
            self.path_regex = blueprint.path_regex
            self.path_format = blueprint.path_format
            self.param_convertors = blueprint.param_convertors
            self.methods = set(blueprint.methods)
            self.unique_id = blueprint.unique_id
            self.status_code = blueprint.status_code
            self.dependencies = list(kwargs.get("dependencies") or [])
            explicit_description = kwargs.get("description")
            self.description = (
                explicit_description.split("\f")[0].strip()
                if explicit_description
                else blueprint.description
            )
            self.response_fields = dict(blueprint.response_fields)
            rebound_deps = [
                dataclass_replace(sub_dep, call=live_dep)
                for sub_dep, live_dep in zip(blueprint.dependant.dependencies, live_deps, strict=True)
            ]
            self.dependant = dataclass_replace(
                blueprint.dependant,
                call=endpoint,
                dependencies=rebound_deps,
            )
            self.body_field = blueprint.body_field
            self._embed_body_fields = blueprint.embed_body_fields
            self.is_sse_stream = blueprint.is_sse_stream
            self.is_json_stream = blueprint.is_json_stream
            self.response_model = blueprint.response_model
            self.response_field = blueprint.response_field
            self.stream_item_field = blueprint.stream_item_field
            self.app = request_response(self.get_route_handler())
            return

        super().__init__(path, endpoint, **kwargs)
        # Only cache when compiled dependant matches depth <= 1 and exact live dependency order.
        sub_deps = self.dependant.dependencies
        if (
            len(sub_deps) == len(live_deps)
            and all(not sub.dependencies and sub.call is live for sub, live in zip(sub_deps, live_deps, strict=True))
        ):
            new_blueprint = _RouteBlueprint(
                name=self.name,
                path_regex=self.path_regex,
                path_format=self.path_format,
                param_convertors=self.param_convertors,
                methods=frozenset(self.methods),
                unique_id=self.unique_id,
                status_code=self.status_code,
                description=self.description,
                response_fields=dict(self.response_fields),
                dependant=dataclass_replace(
                    self.dependant,
                    call=None,
                    dependencies=[dataclass_replace(sub, call=None) for sub in sub_deps],
                ),
                body_field=self.body_field,
                embed_body_fields=self._embed_body_fields,
                is_sse_stream=self.is_sse_stream,
                is_json_stream=self.is_json_stream,
                stream_item_type=self.stream_item_type,
                response_model=self.response_model,
                response_field=self.response_field,
                stream_item_field=self.stream_item_field,
                response_class=self.response_class,
                generate_unique_id_function=self.generate_unique_id_function,
                strict_content_type=self.strict_content_type,
                dep_codes=tuple(live.__code__ for live in live_deps),
            )
            with _ROUTE_BLUEPRINT_LOCK:
                if len(_ROUTE_BLUEPRINT_CACHE) < _MAX_ROUTE_BLUEPRINTS:
                    _ROUTE_BLUEPRINT_CACHE[cache_key] = new_blueprint


def create_workbench_app(
    runtime_dir: Path | None = None,
    *,
    generator: GeneratorClient | None = None,
    postgres_connection=None,
    embedding=None,
    reranker=None,
    learned_retrieval: bool | None = None,
    source_registry: SourceLocationRegistry | None = None,
    background_ingestion: bool | None = None,
    ingestion_workers: int | None = None,
    answer_workers: int | None = None,
    media_processor: MediaProcessor | None = None,
    media_poll_seconds: float = 2.0,
    auth_mode: str | None = None,
    secure_cookie: bool | None = None,
    local_settings: LocalAccountSettings | None = None,
    local_gateway_peers: tuple[str, ...] | None = None,
    oidc_settings: OidcSettings | None = None,
    oidc_client: OidcProviderClient | None = None,
    kerberos_settings: KerberosSettings | None = None,
    kerberos_profile_resolver: Callable[[str], tuple[str, str]] | None = None,
    kerberos_group_resolver: Callable[[str], Iterable[str]] | None = None,
    managed_storage_root: Path | None = None,
    storage_policy: StoragePolicy | None = None,
    malware_scanner: MalwareScanner | None = None,
    malware_scan_mode: str | None = None,
) -> FastAPI:
    selected_auth_mode = resolve_auth_mode(auth_mode)
    if background_ingestion is None:
        background_ingestion = os.getenv("CASE_INTELLIGENCE_BACKGROUND_INGESTION", "0") == "1"
    if ingestion_workers is None:
        try:
            ingestion_workers = int(os.getenv("CASE_INTELLIGENCE_INGESTION_WORKERS", "2"))
        except ValueError:
            ingestion_workers = 2
    if answer_workers is None:
        try:
            answer_workers = int(os.getenv("CASE_INTELLIGENCE_ANSWER_WORKERS", "2"))
        except ValueError:
            answer_workers = 2
    # Recovery coordinators start in the workbench constructor. Install the
    # live account boundary before they can inspect any restored local jobs.
    if selected_auth_mode == "local":
        local_settings = local_settings or LocalAccountSettings.from_env()
    bench = CaseIntelligenceWorkbench(
        runtime_dir or DEFAULT_RUNTIME,
        generator=generator,
        postgres_connection=postgres_connection,
        embedding=embedding,
        reranker=reranker,
        learned_retrieval=learned_retrieval,
        source_registry=source_registry,
        background_ingestion=background_ingestion,
        ingestion_workers=ingestion_workers,
        answer_workers=answer_workers,
        media_processor=media_processor,
        media_poll_seconds=media_poll_seconds,
        managed_storage_root=managed_storage_root,
        storage_policy=storage_policy,
        malware_scanner=malware_scanner,
        malware_scan_mode=malware_scan_mode,
        principal_enabled=lambda provider, subject: local_principal_enabled(local_settings, provider, subject),
    )

    recording_decision_limit = 2
    recording_decision_capacity = anyio.CapacityLimiter(recording_decision_limit)
    recording_decisions_pending: set[str] = set()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        bench.close()

    app = FastAPI(title=PRODUCT_NAME, description=PRODUCT_DESCRIPTION, lifespan=lifespan)
    app.router.route_class = _CachedSchemaAPIRoute
    app.add_middleware(RawUploadLimitMiddleware, handoff_quota=bench.storage_policy.matter_quota_bytes)
    app.state.workbench = bench
    try:
        identity = IdentityService(
            bench.workspace,
            bench.runtime_dir,
            auth_mode=selected_auth_mode,
            secure_cookie=secure_cookie,
            local_settings=local_settings,
            oidc_settings=oidc_settings,
            oidc_client=oidc_client,
            kerberos_settings=kerberos_settings,
            kerberos_profile_resolver=kerberos_profile_resolver,
            kerberos_group_resolver=kerberos_group_resolver,
        )
    except Exception:
        bench.close()
        raise
    app.state.identity = identity
    from .case_lifecycle_authority import install_current_session_authority
    install_current_session_authority(identity)
    from .app_context import (
        AppContext, auth_context, matter_response_dependency, present_value,
        requested_path, response_lease_matter, transfer_matter_response_lease,
    )

    templates = Jinja2Templates(directory=str(PACKAGE_ROOT / "templates"))
    templates.env.finalize = present_value
    templates.env.globals.update(
        answer_introduction=answer_introduction,
        research_content=research_content,
        rejected_answer_notice=rejected_answer_notice,
        review_rejection_notice=review_rejection_notice,
        answer_limitation=answer_limitation, answer_passages=answer_passages,
        modality_coverage_notice=modality_coverage_notice,
        generated_review_notice=GENERATED_REVIEW_NOTICE,
        product_name=PRODUCT_NAME,
        product_tagline=PRODUCT_TAGLINE,
        storage_reserve_notice=storage_reserve_notice(bench.storage_policy.reserve_bytes),
        citation_href=_workspace_citation_href,
        entity_context_href=_entity_context_href,
        source_browse_href=_source_browse_href,
        source_find_href=_source_find_href,
        source_review_return_href=_source_review_return_href,
        asset_url=asset_url,
        highlight_find=highlight_find,
    )
    app.mount("/static", StaticFiles(directory=str(PACKAGE_ROOT / "static")), name="static")

    from functools import partial
    from .request_authority import install_request_authority
    (
        audit, require_csrf, require_csrf_header, authorized_matter,
        require_matter_response_lease, require_matter_bundle_response_lease, refresh_context_authority,
    ) = install_request_authority(
        app, identity=identity, record_audit=lambda **entry: bench.workspace.append_audit_event(**entry),
        resolve_matter=lambda *a, **kw: bench.matter(*a, **kw),
        closure_matter=lambda *a, **kw: bench.matter_for_closure(*a, **kw),
        response_lease=partial(matter_response_dependency, bench),
        release_response=bench.finish_matter_response, release_clip=bench.finish_media_clip_export,
    )

    from .activity_projections import build_activity_projections
    (
        answer_projection, matter_resume_projection, media_activity_projection,
        source_browser_projection, source_catalog_href, source_catalog_projection,
        upload_compact_projection, upload_delta_projection, upload_projection,
    ) = build_activity_projections(
        ANSWER_STAGE_LABELS=ANSWER_STAGE_LABELS, _READER_STATE_KEYS=_READER_STATE_KEYS,
        _entity_context_href=_entity_context_href, _query_url=_query_url,
        _source_review_return_href=_source_review_return_href, auth_context=auth_context, bench=bench,
    )

    from .workspace_projections import build_workspace_projections
    (
        activity_center_projection, assistant_context, base_context, matter_readiness_projection,
    ) = build_workspace_projections(
        _query_url=_query_url, _source_coverage=_source_coverage, answer_projection=answer_projection,
        auth_context=auth_context, bench=bench, identity=identity, requested_path=requested_path,
    )

    def download_response(request: Request, artifact: ExportArtifact) -> Response:
        response = Response(
            content=artifact.body,
            media_type=artifact.media_type,
            headers={
                "Content-Disposition": f'attachment; filename="{artifact.filename}"',
                **response_headers("Export", "work-product"),
            },
        )
        return transfer_matter_response_lease(request, response)

    from .bundle_routes import install_bundle_routes, notebook_export_entries
    notebook_entries = partial(notebook_export_entries, bench.workspace)

    from .account_routes import install_account_routes
    install_account_routes(
        app, PACKAGE_ROOT=PACKAGE_ROOT, _AUDIT_DEVICE_REPLAY=_AUDIT_DEVICE_REPLAY,
        _backup_status_projection=_backup_status_projection,
        _local_login_client_key=_local_login_client_key, _query_url=_query_url, audit=audit,
        auth_context=auth_context, authorized_matter=authorized_matter, base_context=base_context,
        bench=bench, identity=identity, local_gateway_peers=local_gateway_peers,
        require_csrf=require_csrf, templates=templates,
    )

    from .matter_management_routes import install_matter_management_routes
    (
        matter_home, reconcile_upload_session,
    ) = install_matter_management_routes(
        app, MAX_UPLOAD_PREFLIGHT_REQUEST_BYTES=MAX_UPLOAD_PREFLIGHT_REQUEST_BYTES,
        _query_url=_query_url, activity_center_projection=activity_center_projection,
        assistant_context=assistant_context, audit=audit, auth_context=auth_context,
        authorized_matter=authorized_matter, base_context=base_context, bench=bench,
        identity=identity, matter_readiness_projection=matter_readiness_projection,
        matter_resume_projection=matter_resume_projection,
        media_activity_projection=media_activity_projection, require_csrf=require_csrf,
        require_matter_bundle_response_lease=require_matter_bundle_response_lease,
        source_catalog_projection=source_catalog_projection, templates=templates,
        transfer_matter_response_lease=transfer_matter_response_lease,
    )

    from .review_routes import install_review_routes
    research_status_projection = install_review_routes(
        app, _entity_context_href=_entity_context_href, _query_url=_query_url,
        _source_review_return_href=_source_review_return_href, audit=audit, auth_context=auth_context,
        authorized_matter=authorized_matter, base_context=base_context, bench=bench,
        download_response=download_response, matter_readiness_projection=matter_readiness_projection,
        open_text_export=lambda *a, **kw: iter_text_export(*a, **kw), require_csrf=require_csrf,
        require_matter_response_lease=require_matter_response_lease,
        response_lease_matter=response_lease_matter, stream_text_ledger=lambda *a, **kw:
        TextLedgerStreamingResponse(*a, **kw), templates=templates,
        transfer_matter_response_lease=transfer_matter_response_lease,
    )

    from .search_routes import install_search_routes
    install_search_routes(
        app, WorkbenchCitation=WorkbenchCitation, _query_url=_query_url,
        _source_coverage=_source_coverage, answer_projection=answer_projection, audit=audit,
        auth_context=auth_context, authorized_matter=authorized_matter, base_context=base_context,
        bench=bench, matter_readiness_projection=matter_readiness_projection,
        media_activity_projection=media_activity_projection, templates=templates,
    )

    from .intake_routes import install_intake_routes
    read_intake_json, upload_sources = install_intake_routes(
        app, MAX_UPLOAD_PREFLIGHT_REQUEST_BYTES=MAX_UPLOAD_PREFLIGHT_REQUEST_BYTES,
        _query_url=_query_url, audit=audit, auth_context=auth_context,
        authorized_matter=authorized_matter, base_context=base_context, bench=bench,
        download_response=download_response, reconcile_upload_session=reconcile_upload_session,
        recording_decision_capacity=recording_decision_capacity,
        recording_decision_limit=recording_decision_limit,
        recording_decisions_pending=recording_decisions_pending, require_csrf=require_csrf,
        require_csrf_header=require_csrf_header,
        require_matter_response_lease=require_matter_response_lease,
        response_lease_matter=response_lease_matter, templates=templates,
        upload_compact_projection=upload_compact_projection,
        upload_delta_projection=upload_delta_projection, upload_projection=upload_projection,
    )

    from .source_review_routes import install_source_review_routes
    install_source_review_routes(
        app, _media_summary_failure_view=_media_summary_failure_view, _query_url=_query_url,
        render_clip=lambda source, clip, **options: render_clip(source, clip, **options),
        clip_response=lambda output, **options: FileResponse(output, **options),
        _source_coverage=_source_coverage, _source_review_return_href=_source_review_return_href,
        audit=audit, auth_context=auth_context, authorized_matter=authorized_matter,
        base_context=base_context, bench=bench, refresh_context_authority=refresh_context_authority,
        require_csrf=require_csrf, require_csrf_header=require_csrf_header,
        require_matter_response_lease=require_matter_response_lease,
        response_lease_matter=response_lease_matter,
        source_browser_projection=source_browser_projection, source_catalog_href=source_catalog_href,
        templates=templates, transfer_matter_response_lease=transfer_matter_response_lease,
    )

    from .conversation_routes import install_conversation_routes
    install_conversation_routes(
        app, _query_url=_query_url, audit=audit, auth_context=auth_context,
        authorized_matter=authorized_matter, base_context=base_context, bench=bench,
        require_csrf=require_csrf, templates=templates,
    )

    from .entity_routes import install_entity_routes
    install_entity_routes(app, service_for=bench.entity_service, discovery_for=bench.entity_discovery,
                          assertions_for=bench.assertion_service,
                          authorized_matter=authorized_matter, auth_context=auth_context,
                          require_csrf=require_csrf, templates=templates,
                          base_context=base_context, audit=audit,
                          require_response_lease=require_matter_response_lease,
                          transfer_response_lease=transfer_matter_response_lease,
                          automatic_progress=bench.automatic_discovery_progress,
                          wake_automatic=bench.wake_automatic_discovery)
    from .assertion_routes import install_assertion_routes
    install_assertion_routes(app, service_for=bench.assertion_service, entities_for=bench.entity_service,
                             authorized_matter=authorized_matter, auth_context=auth_context,
                             require_csrf=require_csrf, templates=templates, base_context=base_context,
                             audit=audit, require_response_lease=require_matter_response_lease,
                             transfer_response_lease=transfer_matter_response_lease,
                             model_notice=lambda: str(getattr(getattr(bench.generator, "client", None), "model_notice", "") or ""))
    from .timeline_routes import install_timeline_routes
    install_timeline_routes(app, bench=bench, authorized_matter=authorized_matter, auth_context=auth_context, require_csrf=require_csrf, templates=templates, base_context=base_context, audit=audit, require_response_lease=require_matter_response_lease, transfer_response_lease=transfer_matter_response_lease)
    from .production_summary_routes import install_production_summary_routes
    install_production_summary_routes(app, bench=bench, authorized_matter=authorized_matter,
                                      auth_context=auth_context, templates=templates, base_context=base_context,
                                      audit=audit, require_response_lease=require_matter_response_lease,
                                      transfer_response_lease=transfer_matter_response_lease)
    from .modules import ModuleContext, ModuleDatabase
    from .modules.registry import REGISTERED
    def module_ensure_capacity(n: int) -> None:
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise ValueError("module capacity request must be a non-negative byte count")
        with bench._storage_reservation_lock:
            bench.storage.ensure_capacity(bench.workspace.pending_upload_bytes() + bench._playback_reserved_bytes() + n)
    module_context = ModuleContext(
        db=ModuleDatabase(bench.workspace.connection, bench.workspace._lock),
        membership=bench.workspace.membership, source_store=bench.source_store,
        matters_root=bench.storage.matters, scanner=bench.malware_scanner,
        scan_mode=bench.malware_scan_mode, ensure_capacity=module_ensure_capacity)
    for module in REGISTERED:
        if module.route_hook is not None:
            module.route_hook(app, context=module_context, authorized_matter=authorized_matter,
                              auth_context=auth_context, require_csrf=require_csrf,
                              require_csrf_header=require_csrf_header, templates=templates,
                              base_context=base_context, audit=audit,
                              require_response_lease=require_matter_response_lease,
                              transfer_response_lease=transfer_matter_response_lease)
    from .evidence_graph_routes import install_evidence_graph_routes
    install_evidence_graph_routes(app, assertions_for=bench.assertion_service,
                                  authorized_matter=authorized_matter, auth_context=auth_context,
                                  templates=templates, base_context=base_context)

    from .production_inspection_routes import install_production_inspection
    install_production_inspection(app, bench=bench, auth_context=auth_context,
        refresh_authority=refresh_context_authority, require_csrf_header=require_csrf_header,
        require_response_lease=require_matter_response_lease, response_matter=response_lease_matter,
        transfer_lease=transfer_matter_response_lease)
    from .external_model_grant_routes import install_model_grants
    install_model_grants(app, workspace=bench.workspace, templates=templates,
        authorized_matter=authorized_matter, auth_context=auth_context,
        refresh_authority=refresh_context_authority, require_csrf=require_csrf)
    from .production_field_profile_routes import install_producer_profile
    install_producer_profile(app, workspace=bench.workspace, auth_context=auth_context, read_intake_json=read_intake_json,
        refresh_authority=refresh_context_authority, require_csrf_header=require_csrf_header,
        require_response_lease=require_matter_response_lease, response_matter=response_lease_matter,
        transfer_lease=transfer_matter_response_lease)
    from .matter_purpose_routes import install_matter_purpose
    install_matter_purpose(app, workspace=bench.workspace, authorized_matter=authorized_matter,
        auth_context=auth_context, refresh_authority=refresh_context_authority, require_csrf=require_csrf,
        require_csrf_header=require_csrf_header, templates=templates, base_context=base_context)
    from .source_role_routes import install_source_roles
    install_source_roles(app, bench=bench, authorized_matter=authorized_matter, auth_context=auth_context,
        refresh_authority=refresh_context_authority, require_csrf=require_csrf,
        require_csrf_header=require_csrf_header, templates=templates, base_context=base_context)
    from .matter_context_routes import install_context_routes
    install_context_routes(app, assertions_for=bench.assertion_service, authorized_matter=authorized_matter,
                           auth_context=auth_context, refresh_authority=refresh_context_authority,
                           require_csrf=require_csrf, templates=templates, base_context=base_context)

    from .analysis_routes import install_analysis_routes
    install_analysis_routes(
        app, _query_url=_query_url, audit=audit, auth_context=auth_context,
        authorized_matter=authorized_matter, base_context=base_context, bench=bench,
        identity=identity, require_csrf=require_csrf, templates=templates,
    )

    from .report_bindings import build_report_bindings
    (
        add_report_material, render_report_compilation, report_citation_hrefs, report_edit_recovery,
        report_labels, report_work_choices,
    ) = build_report_bindings(
        _query_url=_query_url, audit=audit, auth_context=auth_context,
        authorized_matter=authorized_matter, base_context=base_context, bench=bench,
        templates=templates,
    )

    app_context = AppContext(
        bench=bench, identity=identity, templates=templates,
        auth_context=auth_context, authorized_matter=authorized_matter,
        require_csrf=require_csrf, require_csrf_header=require_csrf_header,
        audit=audit, requested_path=requested_path, base_context=base_context,
        present_value=present_value, download_response=download_response,
        require_matter_response_lease=require_matter_response_lease,
        require_matter_bundle_response_lease=require_matter_bundle_response_lease,
        response_lease_matter=response_lease_matter, transfer_matter_response_lease=transfer_matter_response_lease,
        recording_decision_limit=recording_decision_limit, recording_decision_capacity=recording_decision_capacity,
        recording_decisions_pending=recording_decisions_pending,
        report_labels=report_labels, report_citation_hrefs=report_citation_hrefs,
        report_edit_recovery=report_edit_recovery, report_work_choices=report_work_choices,
        render_report_compilation=render_report_compilation, add_report_material=add_report_material,
    )
    app.state.app_context = app_context

    from .report_routes import install_report_routes
    install_report_routes(
        app, app_context=app_context, require_csrf=require_csrf,
        require_matter_response_lease=require_matter_response_lease,
    )

    from .notebook_routes import install_notebook_routes
    install_notebook_routes(
        app, _query_url=_query_url, _source_review_return_href=_source_review_return_href,
        audit=audit, auth_context=auth_context, authorized_matter=authorized_matter,
        base_context=base_context, bench=bench, download_response=download_response,
        notebook_export_entries=notebook_entries,
        refresh_context_authority=refresh_context_authority, require_csrf=require_csrf,
        require_matter_response_lease=require_matter_response_lease,
        response_lease_matter=response_lease_matter, templates=templates,
        transfer_matter_response_lease=transfer_matter_response_lease,
    )

    prepare_matter_work_product = install_bundle_routes(
        app, workspace=bench.workspace, templates=templates, audit=audit,
        base_context=base_context, download_response=download_response,
        require_matter_bundle_response_lease=require_matter_bundle_response_lease,
        freeze_sources=lambda *args: bench.assert_frozen_final_bundle_source_state(*args),
        export_reports=lambda *args, **kw: bench.export_report_work_products(*args, **kw),
        export_research=lambda *args, **kw: bench.export_research_work_product(*args, **kw),
        hydrate_decisions=lambda *args: bench._hydrate_full_text_export_decisions(*args),
        current_model_notice=lambda: str(getattr(getattr(bench.generator, "client", None), "model_notice", "") or ""),
    )

    from .answer_routes import install_answer_routes
    ask_question = install_answer_routes(
        app, MAX_QUESTION_CHARS=MAX_QUESTION_CHARS, _query_url=_query_url,
        _source_review_return_href=_source_review_return_href, answer_projection=answer_projection,
        audit=audit, auth_context=auth_context, authorized_matter=authorized_matter,
        base_context=base_context, bench=bench, refresh_context_authority=refresh_context_authority,
        require_csrf=require_csrf, research_status_projection=research_status_projection,
        templates=templates,
    )

    from .one_box_routes import install_one_box_routes
    install_one_box_routes(app, authorized_matter=authorized_matter, require_csrf=require_csrf,
                           templates=templates, ask=ask_question, readiness_for=bench.workspace.matter_readiness, home=matter_home)
    from .upload_review import install_upload_review
    install_upload_review(app, bench=bench, authorized_matter=authorized_matter,
                          auth_context=auth_context, templates=templates, base_context=base_context)
    from .briefing_home import install_briefing_home
    install_briefing_home(templates, bench=bench, auth_context=auth_context, readiness_for=matter_readiness_projection)
    from .workbench_proof import install_proof_route
    install_proof_route(app, bench=bench, response_lease_matter=response_lease_matter,
                        require_lease=require_matter_response_lease, auth_context=auth_context,
                        download=download_response, audit=audit)
    from .dossier_routes import install_dossier
    install_dossier(app, refresh_authority=refresh_context_authority)
    from .trial_review_routes import install_trial_review
    install_trial_review(app, bench=bench, authorized_matter=authorized_matter, auth_context=auth_context,
                         refresh_authority=refresh_context_authority, require_csrf=require_csrf,
                         templates=templates, base_context=base_context)
    from .workbench_assistant import install_assistant_proposal_routes
    install_assistant_proposal_routes(app, bench=bench, authorized_matter=authorized_matter, require_csrf=require_csrf, auth_context=auth_context)
    from .forensics_routes import install_forensics_routes
    install_forensics_routes(app, bench=bench, authorized_matter=authorized_matter, auth_context=auth_context,
                             refresh_authority=refresh_context_authority, templates=templates, audit=audit,
                             require_csrf=require_csrf, upload_sources=upload_sources)

    from .evidence_studio_routes import install_evidence_studio_routes
    install_evidence_studio_routes(app, bench=bench, authorized_matter=authorized_matter, auth_context=auth_context, templates=templates, audit=audit)
    from .courtroom_binder import install_courtroom_binder_routes
    install_courtroom_binder_routes(app, bench=bench, auth_context=auth_context, require_matter_bundle_response_lease=require_matter_bundle_response_lease, response_lease_matter=response_lease_matter, prepare_matter_work_product=prepare_matter_work_product, download_response=download_response, audit=audit)
    return app


def main(*, default_port=8786, loopback_only=False) -> None:
    parser = argparse.ArgumentParser(description=f"Run the {PRODUCT_NAME} workbench")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=default_port)
    parser.add_argument("--runtime", type=Path, default=DEFAULT_RUNTIME)
    args = parser.parse_args()
    if args.host != "127.0.0.1" and not (
        not loopback_only and args.host == "0.0.0.0"
        and env(f"{LEGACY_ENV_PREFIX}ALLOW_CONTAINER_BIND", "") == "1"
    ):
        parser.error("this command is restricted to 127.0.0.1" if loopback_only else
                     "non-loopback binding is allowed only in the isolated container profile")
    try:
        selected_auth_mode = resolve_auth_mode()
    except RuntimeError as exc:
        parser.error(str(exc))
    uvicorn.run(
        create_workbench_app(args.runtime, auth_mode=selected_auth_mode),
        host=args.host,
        port=args.port,
        access_log=False,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
