"""Frozen bindings to the existing application services and route helpers."""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlencode
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Iterator, Mapping, Protocol, TypeVar, Generic

from anyio import CapacityLimiter
from fastapi import HTTPException, Request
from fastapi.responses import Response
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from .derived_text import presentation_text
from .identity import AuthContext, IdentityService
from .store_records import MatterRecord, WorkspaceProblem

if TYPE_CHECKING:
    from .export_contracts import ExportArtifact


class ResponseLeaseOwner(Protocol):
    def begin_matter_response(self, matter: MatterRecord, *, allowed_states: frozenset[str]) -> str: ...
    def finish_matter_response(self, matter_id: str, lease_id: str) -> None: ...


Services = TypeVar("Services", bound=ResponseLeaseOwner)


def query_url(path: str, **values: str) -> str:
    filtered = {key: value for key, value in values.items() if value}
    return path + (("?" + urlencode(filtered)) if filtered else "")


@dataclass(frozen=True)
class AppContext(Generic[Services]):
    """One application's shared bindings; referenced services remain mutable."""

    bench: Services
    identity: IdentityService
    templates: Jinja2Templates
    auth_context: Callable[[Request], AuthContext]
    authorized_matter: Callable[[Request, str], MatterRecord]
    require_csrf: Callable[..., Awaitable[None]]
    require_csrf_header: Callable[..., Awaitable[None]]
    audit: Callable[..., None]
    requested_path: Callable[[Request], str]
    base_context: Callable[..., dict[str, object]]
    present_value: Callable[[Any], Any]
    download_response: Callable[[Request, ExportArtifact], Response]
    require_matter_response_lease: Callable[[Request, str], Iterator[None]]
    require_matter_bundle_response_lease: Callable[[Request, str], Iterator[None]]
    response_lease_matter: Callable[[Request, str], MatterRecord]
    transfer_matter_response_lease: Callable[..., Response]
    recording_decision_limit: int
    recording_decision_capacity: CapacityLimiter
    recording_decisions_pending: set[str]
    report_labels: Mapping[str, str]
    report_citation_hrefs: Callable[..., dict[str, str]]
    report_edit_recovery: Callable[..., Response]
    report_work_choices: Callable[..., tuple[list[dict[str, object]], list[str]]]
    render_report_compilation: Callable[..., Response]
    add_report_material: Callable[..., Response]
    query_url: Callable[..., str] = query_url


def present_value(value):
    if not isinstance(value, str):
        return value
    projected = presentation_text(value)
    # Preserve Jinja's escaping boundary for already-escaped markup.
    return Markup(projected) if isinstance(value, Markup) else projected


def auth_context(request: Request) -> AuthContext:
    context = getattr(request.state, "auth", None)
    if not isinstance(context, AuthContext):
        raise HTTPException(401, "Sign in is required.")
    return context


def requested_path(request: Request) -> str:
    value = request.url.path
    if request.url.query:
        value += "?" + request.url.query
    return IdentityService.safe_next(value)


def matter_response_dependency(
    bench: ResponseLeaseOwner,
    request: Request,
    matter: MatterRecord,
    *,
    allowed_states: frozenset[str],
) -> Iterator[None]:
    try:
        lease_id = bench.begin_matter_response(
            matter, allowed_states=allowed_states
        )
    except WorkspaceProblem as exc:
        raise HTTPException(409, str(exc)) from exc
    state = {
        "matter": matter,
        "lease_id": lease_id,
        "transferred": False,
    }
    request.state.matter_response_lease = state
    try:
        yield
    finally:
        # Transferred leases belong to the outer ASGI send, including
        # cancellation and errors. Release untransferred admissions here.
        if not state["transferred"]:
            bench.finish_matter_response(matter.matter_id, lease_id)


def response_lease_matter(request: Request, slug: str) -> MatterRecord:
    state = getattr(request.state, "matter_response_lease", None)
    matter = state.get("matter") if isinstance(state, dict) else None
    if not isinstance(matter, MatterRecord) or matter.slug != slug:
        raise HTTPException(409, "The download admission could not be verified.")
    return matter


def transfer_matter_response_lease(
    request: Request, response: Response,
) -> Response:
    """Keep a deletion lease through the final response body byte."""

    state = getattr(request.state, "matter_response_lease", None)
    if not isinstance(state, dict) or state.get("transferred"):
        raise RuntimeError("matter response lease is unavailable")
    matter = state.get("matter")
    lease_id = state.get("lease_id")
    if not isinstance(matter, MatterRecord) or not isinstance(lease_id, str):
        raise RuntimeError("matter response lease is invalid")
    state["send_owned"] = True
    state["transferred"] = True
    return response
