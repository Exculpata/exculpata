"""Frozen bindings to the existing application services and route helpers."""
from __future__ import annotations

from dataclasses import dataclass, replace as dataclass_replace
import inspect
import threading
from urllib.parse import urlencode
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Iterator, Mapping, Protocol, TypeVar, Generic

from anyio import CapacityLimiter
from fastapi import HTTPException, Request
from fastapi.datastructures import DefaultPlaceholder
from fastapi.params import Body as FastApiBody, Depends as FastApiDepends, Param as FastApiParam
from fastapi.responses import Response
from fastapi.routing import APIRoute, request_response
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


_ROUTE_BLUEPRINT_LOCK = threading.Lock()
_ROUTE_BLUEPRINT_CACHE: dict[tuple[Any, ...], _RouteBlueprint] = {}
_MAX_ROUTE_BLUEPRINTS = 1024
_EMPTY_LIST = object()
_DEFAULT_PARAM_EXAMPLE = FastApiParam().example
_UNSUPPORTED_FIELD_ATTRS: tuple[tuple[str, Any], ...] = (
    ("examples", None),
    ("example", _DEFAULT_PARAM_EXAMPLE),
    ("openapi_examples", None),
    ("json_schema_extra", None),
    ("discriminator", None),
    ("validate_default", None),
    ("strict", None),
    ("union_mode", None),
    ("fail_fast", None),
    ("exclude", None),
    ("frozen", None),
    ("init", None),
    ("init_var", None),
    ("kw_only", None),
    ("repr", True),
)


@dataclass(frozen=True, slots=True)
class _RouteBlueprint:
    name: str
    path_regex: Any
    path_format: str
    param_convertors: dict[str, Any]
    methods: frozenset[str]
    unique_id: str
    status_code: int | None
    default_description: str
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


def _hashable_typed(value: Any) -> tuple[bool, Any]:
    if isinstance(value, DefaultPlaceholder):
        ok, inner = _hashable_typed(value.value)
        return (ok, ("_DefaultPlaceholder", inner)) if ok else (False, None)
    if getattr(value, "__closure__", None):
        return False, None
    typed = (type(value), value)
    try:
        hash(typed)
    except TypeError:
        return False, None
    return True, typed


def _fingerprint_callable_signature(
    fn: Any,
    live_param_deps: list[Callable[..., Any]],
    *,
    allow_depends: bool,
) -> tuple[bool, Any]:
    if not inspect.isfunction(fn) or hasattr(fn, "__wrapped__"):
        return False, None
    try:
        annotations_sig = tuple(sorted((k, (type(v), v)) for k, v in fn.__annotations__.items()))
        hash(annotations_sig)
    except TypeError:
        return False, None

    defaults_sig: list[Any] = []
    for default in fn.__defaults__ or ():
        ok, fp = _fingerprint_param_default(default, live_param_deps, allow_depends=allow_depends)
        if not ok:
            return False, None
        defaults_sig.append(fp)

    kwdefaults_sig: list[tuple[str, Any]] = []
    kwdefaults = fn.__kwdefaults__ or {}
    if kwdefaults:
        code = fn.__code__
        kw_names = code.co_varnames[code.co_argcount : code.co_argcount + code.co_kwonlyargcount]
        for param_name in kw_names:
            if param_name in kwdefaults:
                ok, fp = _fingerprint_param_default(
                    kwdefaults[param_name], live_param_deps, allow_depends=allow_depends
                )
                if not ok:
                    return False, None
                kwdefaults_sig.append((param_name, fp))

    return True, (fn.__code__, fn.__name__, annotations_sig, tuple(defaults_sig), tuple(kwdefaults_sig))


def _fingerprint_param_default(
    value: Any,
    live_param_deps: list[Callable[..., Any]],
    *,
    allow_depends: bool,
) -> tuple[bool, Any]:
    if isinstance(value, FastApiDepends):
        if not allow_depends or type(value) is not FastApiDepends:
            return False, None
        dep = value.dependency
        nested: list[Callable[..., Any]] = []
        ok, dep_sig = _fingerprint_callable_signature(dep, nested, allow_depends=False)
        if not ok or nested:
            return False, None
        live_param_deps.append(dep)
        return True, ("Depends", dep_sig, value.use_cache, getattr(value, "scope", None))
    if isinstance(value, (FastApiParam, FastApiBody)):
        for attr, expected in _UNSUPPORTED_FIELD_ATTRS:
            actual = getattr(value, attr, expected)
            if actual is not expected and actual != expected:
                return False, None
        if value.default_factory is not None and getattr(value.default_factory, "__closure__", None):
            return False, None
        try:
            default_sig = (
                _EMPTY_LIST
                if isinstance(value.default, list) and not value.default
                else (type(value.default), value.default)
            )
            meta = tuple(
                (type(item), tuple(sorted((k, (type(v), v)) for k, v in item.__dict__.items())))
                if hasattr(item, "__dict__")
                else (type(item), item)
                for item in value.metadata
            )
            key = (
                type(value),
                default_sig,
                value.default_factory,
                value.alias,
                value.alias_priority,
                value.validation_alias,
                value.serialization_alias,
                (type(value.annotation), value.annotation),
                value.title,
                value.description,
                value.deprecated,
                getattr(value, "in_", None),
                getattr(value, "media_type", None),
                getattr(value, "embed", None),
                getattr(value, "include_in_schema", None),
                getattr(value, "convert_underscores", None),
                meta,
            )
            hash(key)
        except TypeError:
            return False, None
        return True, key
    return _hashable_typed(value)


def _clone_dependant(dep: Any, *, call: Any, dependencies: list[Any]) -> Any:
    return dataclass_replace(
        dep,
        path_params=list(dep.path_params),
        query_params=list(dep.query_params),
        header_params=list(dep.header_params),
        cookie_params=list(dep.cookie_params),
        body_params=list(dep.body_params),
        own_oauth_scopes=list(dep.own_oauth_scopes) if dep.own_oauth_scopes is not None else None,
        parent_oauth_scopes=list(dep.parent_oauth_scopes) if dep.parent_oauth_scopes is not None else None,
        call=call,
        dependencies=dependencies,
    )


def _build_route_cache_key(
    path: str,
    endpoint: Any,
    kwargs: dict[str, Any],
) -> tuple[tuple[Any, ...] | None, list[Callable[..., Any]]]:
    if kwargs.get("callbacks") or kwargs.get("responses"):
        return None, []

    live_param_deps: list[Callable[..., Any]] = []
    ok, endpoint_sig = _fingerprint_callable_signature(endpoint, live_param_deps, allow_depends=True)
    if not ok:
        return None, []

    live_route_deps: list[Callable[..., Any]] = []
    route_deps_sig: list[Any] = []
    for dep_item in kwargs.get("dependencies") or ():
        if type(dep_item) is not FastApiDepends:
            return None, []
        dep_fn = dep_item.dependency
        nested: list[Callable[..., Any]] = []
        ok, dep_sig = _fingerprint_callable_signature(dep_fn, nested, allow_depends=False)
        if not ok or nested:
            return None, []
        live_route_deps.append(dep_fn)
        route_deps_sig.append((dep_sig, dep_item.use_cache, getattr(dep_item, "scope", None)))

    methods = kwargs.get("methods")
    methods_sig = tuple(sorted(method.upper() for method in (["GET"] if methods is None else methods)))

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
            ok, hashed = _hashable_typed(kwargs[opt_name])
            if not ok:
                return None, []
            options_sig.append((opt_name, hashed))

    cache_key = (
        path,
        endpoint_sig,
        methods_sig,
        tuple(route_deps_sig),
        tuple(options_sig),
    )
    return cache_key, [*live_route_deps, *live_param_deps]


class CachedSchemaAPIRoute(APIRoute):
    """Reuse immutable FastAPI/Pydantic parameter schemas across workbench app instances.

    Every route instance binds fresh closures (endpoint and dependencies),
    dependency_overrides_provider, and ASGI request handler so no mutable state
    ever crosses between workbench instances. Any Security dependency, nested
    dependency, closure-bearing option, or unrecognized parameter attribute fails
    closed to ``super().__init__``.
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
            self.param_convertors = dict(blueprint.param_convertors)
            self.methods = set(blueprint.methods)
            self.unique_id = blueprint.unique_id
            self.status_code = blueprint.status_code
            self.dependencies = list(kwargs.get("dependencies") or [])
            explicit_description = kwargs.get("description")
            self.description = (
                explicit_description.split("\f")[0].strip()
                if explicit_description
                else blueprint.default_description
            )
            self.response_fields = dict(blueprint.response_fields)
            rebound_deps = [
                _clone_dependant(sub_dep, call=live_dep, dependencies=[])
                for sub_dep, live_dep in zip(blueprint.dependant.dependencies, live_deps, strict=True)
            ]
            self.dependant = _clone_dependant(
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
        sub_deps = self.dependant.dependencies
        if (
            len(sub_deps) == len(live_deps)
            and all(not sub.dependencies and sub.call is live for sub, live in zip(sub_deps, live_deps, strict=True))
        ):
            default_description = inspect.cleandoc(endpoint.__doc__ or "").split("\f")[0].strip()
            new_blueprint = _RouteBlueprint(
                name=self.name,
                path_regex=self.path_regex,
                path_format=self.path_format,
                param_convertors=dict(self.param_convertors),
                methods=frozenset(self.methods),
                unique_id=self.unique_id,
                status_code=self.status_code,
                default_description=default_description,
                response_fields=dict(self.response_fields),
                dependant=_clone_dependant(
                    self.dependant,
                    call=None,
                    dependencies=[_clone_dependant(sub, call=None, dependencies=[]) for sub in sub_deps],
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
