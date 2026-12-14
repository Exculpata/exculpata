"""Identity, CSRF, current matter grants and send-time lease ownership."""
from __future__ import annotations

from .app_context import auth_context, requested_path
from .app_context import query_url as _query_url
from .matter_delivery import guarded_matter_send
from case_intelligence.legacy_names import LEGACY_HEADER_PREFIX
import uuid
from pathlib import Path
from typing import Callable, Iterator, Mapping
from fastapi import Header, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from .compat_env import header, header_conflicts, kerberos_headers
from .header_policy import header_family_allowed
from .static_assets import static_cache_control
from .identity import KERBEROS_SECRET_HEADER, KERBEROS_USER_HEADER, SESSION_COOKIE, AuthContext
from .store_records import MatterRecord, WorkspaceProblem


class _MatterAuthorityDenied(HTTPException):
    """Carry the actor through transaction rollback to the denial audit handler."""
    audit_action = "matter.access"

    def __init__(self, context: AuthContext):
        super().__init__(404, "Matter is no longer available")
        self.context = context


class _MatterResponseSendLeaseMiddleware:
    """Release admitted downloads after the outer response send exits."""

    def __init__(self, app, *, release: Callable[[str, str], None],
                 release_clip: Callable[[str, Path], bool]):
        self.app = app
        self.release, self.release_clip = release, release_clip

    async def __call__(self, scope, receive, send):
        from .case_archive_delivery import ArchiveDelivery

        returned = disconnected = False

        def delivery():
            observer = scope.get("state", {}).get("case_archive_delivery")
            if isinstance(observer, ArchiveDelivery):
                if disconnected:
                    observer.disconnect()
                return observer
            return None

        async def outer_receive():
            nonlocal disconnected
            message = await receive()
            if message.get("type") == "http.disconnect":
                disconnected = True
                delivery()
            return message

        outer_send = guarded_matter_send(scope, receive, send, delivery)
        try:
            await self.app(scope, outer_receive, outer_send)
            returned = True
        finally:
            try:
                scope.get("state", {}).pop("matter_delivery_allowed", None)
                observer = delivery()
                if observer is not None:
                    await observer.finish(app_returned=returned)
            finally:
                try:
                    state = scope.get("state", {}).get("matter_response_lease")
                    if isinstance(state, dict) and state.get("send_owned"):
                        # BaseHTTPMiddleware can complete its inner response before
                        # the outer send. Release only after delivery bookkeeping.
                        self.release(state["matter"].matter_id, state["lease_id"])
                finally:
                    clip = scope.get("state", {}).get("media_clip_response_lease")
                    if clip is not None:
                        self.release_clip(*clip)


def install_request_authority(
    app, *, identity, record_audit, resolve_matter, closure_matter,
    response_lease, release_response, release_clip,
):
    """Mount identity before route registration and wrap its final response send."""
    def audit(
        request: Request,
        action: str,
        outcome: str,
        *,
        context: AuthContext | None = None,
        matter: MatterRecord | None = None,
        object_type: str | None = None,
        object_id: str | None = None,
        details: Mapping[str, object] | None = None,
    ) -> None:
        current = context or getattr(request.state, "auth", None)
        session = current.session if isinstance(current, AuthContext) else None
        if action == _MatterAuthorityDenied.audit_action and outcome == "denied":
            request.state.matter_access_denied = True
        record_audit(
            actor_principal_id=(current.principal_id if isinstance(current, AuthContext) else None),
            session_id=session.session_id if session is not None else None,
            matter_id=matter.matter_id if matter is not None else None,
            request_id=getattr(request.state, "request_id", f"request-{uuid.uuid4().hex}"),
            action=action,
            outcome=outcome,
            object_type=object_type,
            object_id=object_id,
            details=details,
        )

    @app.exception_handler(_MatterAuthorityDenied)
    def audit_matter_authority_denial(request: Request, exc: _MatterAuthorityDenied):
        audit(request, exc.audit_action, "denied", context=exc.context)
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    @app.middleware("http")
    async def identity_boundary(request: Request, call_next):
        if identity.kerberos_settings is not None and not header_family_allowed(
            request.headers, identity.kerberos_settings.header_family
        ):
            return Response(status_code=401, headers={"Cache-Control": "no-store"})
        if any(header_conflicts(request.headers, name) for name in (KERBEROS_USER_HEADER, KERBEROS_SECRET_HEADER)):
            return Response(status_code=401, headers={"Cache-Control": "no-store"})
        if request.url.path == "/internal/auth-mode":
            if (
                request.method != "GET"
                or request.client is None
                or request.client.host not in {"127.0.0.1", "::1"}
                or not identity.auth_diagnostic_authorized(header(request.headers, f"{LEGACY_HEADER_PREFIX}Auth-Diagnostic"))
            ):
                return Response(status_code=404, headers={"Cache-Control": "no-store"})
            return JSONResponse({"auth_mode": identity.auth_mode}, headers={"Cache-Control": "no-store"})
        if identity.auth_mode in {"preview", "test"} and (
            request.client is None or request.client.host not in {"127.0.0.1", "::1", "testclient"}
        ):
            return PlainTextResponse("Development authentication is loopback-only.", status_code=403)
        request.state.request_id = f"request-{uuid.uuid4().hex}"
        public = (
            request.url.path == "/health"
            or request.url.path == "/favicon.ico"
            or request.url.path.startswith("/static/")
            or request.url.path.startswith("/auth/login")
            or request.url.path == "/auth/local"
            or request.url.path.startswith("/auth/oidc/")
            or request.url.path == "/auth/signed-out"
        )
        if not public:
            context = identity.resolve(request.cookies.get(SESSION_COOKIE))
            if context is not None and identity.auth_mode == "kerberos":
                bound_context = identity.bind_kerberos_request(
                    context,
                    *kerberos_headers(request.headers),
                )
                if bound_context is None:
                    audit(
                        request,
                        "auth.session_binding",
                        "denied",
                        context=context,
                        object_type="session",
                        object_id=(
                            context.session.session_id
                            if context.session is not None
                            else None
                        ),
                        details={"auth_method": "spnego"},
                    )
                    if identity.kerberos_session_identity_matches(
                        context,
                        *kerberos_headers(request.headers),
                    ):
                        identity.logout(context)
                    context = None
                else:
                    context = bound_context
            if context is None:
                wants_json = "application/json" in request.headers.get("accept", "")
                if wants_json:
                    return JSONResponse({"message": "Your session has ended. Sign in again."}, status_code=401)
                destination = _query_url("/auth/login", next=requested_path(request))
                return RedirectResponse(destination, status_code=303)
            request.state.auth = context
        response = await call_next(request)
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if request.url.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", static_cache_control(
                request.url.path, request.query_params.get("v")))
        else:
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    # Register outside the identity middleware's response buffer so a transferred
    # lease outlives the final body send, including send errors/cancellation.
    app.add_middleware(_MatterResponseSendLeaseMiddleware, release=release_response,
                       release_clip=release_clip)

    async def require_csrf(
        request: Request,
        x_csrf_token: str | None = Header(None, alias="X-CSRF-Token"),
    ) -> None:
        context = auth_context(request)
        submitted = x_csrf_token
        if submitted is None:
            media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if media_type in {"application/x-www-form-urlencoded", "multipart/form-data"}:
                try:
                    form = await request.form()
                except Exception:
                    form = None
                if form is not None:
                    token = form.get("csrf_token")
                    if isinstance(token, str):
                        submitted = token
        if not identity.csrf_valid(context, submitted):
            audit(
                request,
                "security.csrf",
                "denied",
                context=context,
                details={"auth_method": context.auth_method},
            )
            raise HTTPException(403, "This form expired. Refresh the page and try again.")

    async def require_csrf_header(
        request: Request,
        x_csrf_token: str | None = Header(None, alias="X-CSRF-Token"),
    ) -> None:
        context = auth_context(request)
        if not identity.csrf_valid(context, x_csrf_token):
            audit(
                request,
                "security.csrf",
                "denied",
                context=context,
                details={"auth_method": context.auth_method},
            )
            raise HTTPException(403, "This page expired. Refresh it and try again.")

    def bind_matter_delivery(request, matter, context, *, override=False, closure=False):
        """Preserve the admission identity through buffered and streaming sends."""
        def allowed():
            try:
                current = refresh_context_authority(request, matter.slug, context, override,
                                                    closure=closure)
                if current.matter_id != matter.matter_id:
                    raise _MatterAuthorityDenied(context)
                return True
            except (_MatterAuthorityDenied, KeyError, WorkspaceProblem):
                audit(request, _MatterAuthorityDenied.audit_action, "denied", context=context)
                return False

        request.scope["state"].setdefault("matter_delivery_allowed", allowed)
        return matter

    def authorized_matter(
        request: Request,
        slug: str,
        *,
        allow_administrator_write: bool = False,
    ) -> MatterRecord:
        context = auth_context(request)
        try:
            matter = resolve_matter(slug, context.principal_id)
            return bind_matter_delivery(request, matter, context)
        except KeyError as exc:
            if not context.is_administrator:
                audit(request, "matter.access", "denied", context=context)
                raise HTTPException(404, "Matter not found") from exc
        try:
            matter = resolve_matter(
                slug,
                context.principal_id,
                administrator=True,
            )
        except KeyError as exc:
            audit(request, "matter.access", "denied", context=context)
            raise HTTPException(404, "Matter not found") from exc
        if request.method not in {"GET", "HEAD"} and not allow_administrator_write:
            audit(
                request,
                "matter.admin_write",
                "denied",
                context=context,
                matter=matter,
                details={"role": "administrator"},
            )
            raise HTTPException(
                403,
                "Administrator review is read-only until you join the case team.",
            )
        audit(
            request,
            "matter.admin_access",
            "success",
            context=context,
            matter=matter,
            details={"role": "administrator"},
        )
        request.state.administrator_matter_override = matter.matter_id
        return bind_matter_delivery(request, matter, context, override=True)

    def require_matter_response_lease(
        request: Request, slug: str
    ) -> Iterator[None]:
        """Admit an active source-bearing response."""

        matter = authorized_matter(request, slug)
        yield from response_lease(
            request, matter, allowed_states=frozenset({"active"})
        )

    def require_matter_bundle_response_lease(
        request: Request, slug: str
    ) -> Iterator[None]:
        """Retain the final bundle opportunity after a failed purge attempt."""

        context = auth_context(request)
        administrator_override = closure = False
        try:
            matter = resolve_matter(slug, context.principal_id)
        except KeyError:
            closure = True
            try:
                matter, lifecycle = closure_matter(
                    slug,
                    context.principal_id,
                    administrator_override=context.is_administrator,
                )
            except KeyError as exc:
                audit(request, "matter.access", "denied", context=context)
                raise HTTPException(404, "Matter not found") from exc
            if lifecycle.state not in {"active", "closing", "purge_failed"}:
                audit(request, "matter.access", "denied", context=context)
                raise HTTPException(404, "Matter not found")
            administrator_override = bool(
                context.is_administrator
                and matter.owner_id != context.principal_id
            )
            if administrator_override:
                audit(
                    request,
                    "matter.admin_access",
                    "success",
                    context=context,
                    matter=matter,
                    details={"role": "administrator"},
                )
                request.state.administrator_matter_override = matter.matter_id
        bind_matter_delivery(request, matter, context, override=administrator_override, closure=closure)
        yield from response_lease(
            request,
            matter,
            allowed_states=frozenset({"active", "closing", "purge_failed"}),
        )

    def refresh_context_authority(request, slug, original, administrator_override, *, require_administrator=False, closure=False):
        current = identity.resolve(request.cookies.get(SESSION_COOKIE), read_only=True)
        if current is not None and identity.auth_mode == "kerberos":
            current = identity.bind_kerberos_request(current,
                *kerberos_headers(request.headers))
        try:
            if (current is None or current.principal_id != original.principal_id
                    or not current.principal.active
                    or ((administrator_override or require_administrator) and not current.is_administrator)):
                raise KeyError(original.principal_id)
            if closure:
                matter, lifecycle = closure_matter(
                    slug, current.principal_id, administrator_override=administrator_override)
                if lifecycle.state not in {"active", "closing", "purge_failed"}:
                    raise KeyError(slug)
                return matter
            return resolve_matter(slug, current.principal_id, administrator=administrator_override)
        except KeyError as exc:
            raise _MatterAuthorityDenied(original) from exc

    return (
        audit, require_csrf, require_csrf_header, authorized_matter,
        require_matter_response_lease, require_matter_bundle_response_lease, refresh_context_authority,
    )
