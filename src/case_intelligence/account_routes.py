"""Account routes for the local review workspace."""
from __future__ import annotations

from case_intelligence.legacy_names import CURRENT_PRODUCT
import os
from fastapi import Depends, Form, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from .compat_env import kerberos_headers, response_headers
from .appearance import CHOICES, set_preference
from .local_login_devices import DEVICE_COOKIE, set_device_cookie
from .login_errors import login_error_code, login_error_feedback, login_error_message
from .oidc_callback_feedback import OidcCallbackFailure, finish_oidc_callback
from .identity import (
    LOGIN_CHALLENGE_COOKIE,
    OIDC_STATE_COOKIE,
    SESSION_COOKIE,
    IdentityService,
    KerberosAuthenticationError,
    LocalAuthenticationError,
    OidcAuthenticationError,
)
from .local_account_admin import register_local_account_routes
from .managed_storage import format_bytes
from .malware_scan import scanner_status
from .source_admission import LOAD_FILE_SCAN_TYPES
from .model_portfolio import model_portfolio_projection
from .store_records import WorkspaceProblem


def install_account_routes(
    app, *, PACKAGE_ROOT, _AUDIT_DEVICE_REPLAY, _backup_status_projection,
    _local_login_client_key, _query_url, audit, auth_context, authorized_matter, base_context,
    bench, identity, local_gateway_peers, require_csrf, templates,
):
    @app.get("/health")
    def health() -> dict[str, object]:
        capabilities = bench.capabilities()
        storage = bench.storage_capacity_projection(include_managed_usage=False)
        maintenance = (
            bench.maintenance.status()
            if bench.maintenance is not None
            else {
                "enabled": False,
                "last_run_at": "",
                "last_error": "",
                "uploads_cleaned": 0,
                "matters_purged": 0,
                "matters_deferred": 0,
            }
        )
        return {
            "status": (
                "ok"
                if capabilities["answering"] == "ready" and storage["ready"]
                else "degraded"
            ),
            "product": CURRENT_PRODUCT,
            "data": f"private {CURRENT_PRODUCT} node",
            "capabilities": capabilities,
            "ingest_jobs": bench.workspace.ingest_counts(),
            "media_jobs": bench.workspace.media_job_counts(),
            "media_summaries": bench.workspace.media_summary_counts(),
            "answer_jobs": bench.workspace.answer_counts(),
            "research_jobs": bench.workspace.research_counts(),
            "review_runs": bench.workspace.review_counts(),
            "report_compilation_jobs": bench.report_compilation.jobs.counts(),
            "maintenance": maintenance,
            "storage": {
                "status": "ready" if storage["ready"] else "degraded",
                "reserve_satisfied": bool(storage["ready"]),
                "optimized_finalize": bool(storage["optimized_finalize"]),
            },
        }

    if os.getenv("CASE_INTELLIGENCE_ACCEPTANCE_DIAGNOSTICS") == "1":
        @app.get("/internal/acceptance")
        def acceptance_diagnostics(request: Request):
            if request.client is None or request.client.host not in {"127.0.0.1", "::1", "testclient"}:
                raise HTTPException(403, "Acceptance diagnostics are loopback-only.")
            return {
                "generation_requests_started": bench.generator.requests_started,
                "generation_requests_completed": bench.generator.requests_completed,
                "learned_retrieval": bench.learned_retrieval,
            }

    @app.get("/auth/login", response_class=HTMLResponse, include_in_schema=False)
    def login_page(
        request: Request,
        next_path: str = Query("/", alias="next", max_length=2_048),
    ):
        destination = IdentityService.safe_next(next_path)
        feedback = login_error_feedback(
            request.query_params.getlist("error"), request.query_params.getlist("retry_minutes"))
        existing = identity.resolve(request.cookies.get(SESSION_COOKIE))
        if (
            existing is not None
            and not (identity.auth_mode == "oidc" and feedback)
            and (
                identity.auth_mode != "kerberos"
                or identity.kerberos_request_valid(
                    existing,
                    *kerberos_headers(request.headers),
                )
            )
        ):
            return RedirectResponse(destination, status_code=303)
        if identity.auth_mode == "kerberos":
            try:
                context, raw_token = identity.login_kerberos(
                    *kerberos_headers(request.headers),
                )
            except KerberosAuthenticationError as exc:
                audit(
                    request,
                    "auth.login",
                    "denied",
                    details={"auth_method": "spnego"},
                )
                return templates.TemplateResponse(
                    request=request,
                    name="workbench_login.html",
                    status_code=401,
                    context={
                        "identities": (),
                        "login_challenge": "",
                        "next_path": destination,
                        "error": login_error_message([login_error_code(exc)]),
                        "auth_mode": identity.auth_mode,
                        "oidc_start_url": "",
                        "kerberos_continue_url": _query_url(
                            "/auth/login", next=destination
                        ),
                        "signed_out": False,
                    },
                )
            audit(
                request,
                "auth.login",
                "success",
                context=context,
                object_type="session",
                object_id=(
                    context.session.session_id if context.session is not None else None
                ),
                details={
                    "auth_method": "spnego",
                    **(
                        {"role": "administrator"}
                        if context.is_administrator
                        else {}
                    ),
                },
            )
            response = RedirectResponse(destination, status_code=303)
            response.set_cookie(
                SESSION_COOKIE,
                raw_token,
                **identity.session_cookie_options,
            )
            return response
        challenge = (
            identity.new_login_challenge()
            if identity.auth_mode in {"preview", "local"}
            else ""
        )
        response = templates.TemplateResponse(
            request=request,
            name="workbench_login.html",
            context={
                "identities": identity.preview_identities(),
                "login_challenge": challenge,
                "next_path": destination,
                "error": feedback,
                "signed_in_return_url": destination if existing and feedback else "",
                "auth_mode": identity.auth_mode,
                "oidc_start_url": _query_url("/auth/oidc/start", next=destination),
                "kerberos_continue_url": _query_url("/auth/login", next=destination),
                "signed_out": False,
            },
        )
        if identity.auth_mode in {"preview", "local"}:
            response.set_cookie(
                LOGIN_CHALLENGE_COOKIE,
                challenge,
                **identity.login_cookie_options,
            )
        return response

    @app.get("/auth/signed-out", response_class=HTMLResponse, include_in_schema=False)
    def signed_out_page(request: Request):
        return templates.TemplateResponse(
            request=request,
            name="workbench_login.html",
            context={
                "identities": (),
                "login_challenge": "",
                "next_path": "/",
                "error": "",
                "auth_mode": identity.auth_mode,
                "oidc_start_url": _query_url("/auth/oidc/start", next="/"),
                "kerberos_continue_url": _query_url("/auth/login", next="/"),
                "signed_out": True,
            },
        )

    @app.get("/auth/oidc/start", include_in_schema=False)
    async def start_oidc_login(
        request: Request,
        next_path: str = Query("/", alias="next", max_length=2_048),
    ):
        destination = IdentityService.safe_next(next_path)
        if identity.auth_mode != "oidc":
            raise HTTPException(404, "Organization sign-in is unavailable.")
        try:
            start = await identity.begin_oidc_login(destination)
        except OidcAuthenticationError as exc:
            audit(
                request,
                "auth.login",
                "failure",
                details={"auth_method": "oidc"},
            )
            return RedirectResponse(
                _query_url("/auth/login", next=destination, error=login_error_code(exc)),
                status_code=303,
            )
        response = RedirectResponse(start.authorization_url, status_code=302)
        response.set_cookie(
            OIDC_STATE_COOKIE,
            start.state,
            **identity.oidc_state_cookie_options,
        )
        return response

    @app.get("/auth/oidc/callback", include_in_schema=False)
    async def oidc_callback(
        request: Request,
    ):
        if identity.auth_mode != "oidc":
            raise HTTPException(404, "Organization sign-in is unavailable.")
        try:
            context, raw_token, destination = await finish_oidc_callback(identity, request)
        except OidcCallbackFailure as exc:
            audit(
                request,
                "auth.login",
                "denied",
                details={"auth_method": "oidc"},
            )
            response = RedirectResponse(
                _query_url("/auth/login", error=login_error_code(exc),
                           **({"next": exc.destination} if exc.destination != "/" else {})),
                status_code=303,
            )
            response.delete_cookie(OIDC_STATE_COOKIE, path="/auth/oidc")
            return response
        audit(
            request,
            "auth.login",
            "success",
            context=context,
            object_type="session",
            object_id=context.session.session_id if context.session is not None else None,
            details={"auth_method": "oidc"},
        )
        response = RedirectResponse(destination, status_code=303)
        response.set_cookie(SESSION_COOKIE, raw_token, **identity.session_cookie_options)
        response.delete_cookie(OIDC_STATE_COOKIE, path="/auth/oidc")
        return response

    @app.post("/auth/login", include_in_schema=False)
    def login(
        request: Request,
        identity_subject: str = Form(..., max_length=80),
        login_challenge: str = Form(..., max_length=256),
        next_path: str = Form("/", alias="next", max_length=2_048),
    ):
        destination = IdentityService.safe_next(next_path)
        if not identity.valid_login_challenge(
            request.cookies.get(LOGIN_CHALLENGE_COOKIE), login_challenge
        ):
            return RedirectResponse(
                _query_url(
                    "/auth/login",
                    next=destination,
                    error="preview_expired",
                ),
                status_code=303,
            )
        try:
            context, raw_token = identity.login_preview(identity_subject)
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url("/auth/login", next=destination, error=login_error_code(exc)),
                status_code=303,
            )
        audit(
            request,
            "auth.login",
            "success",
            context=context,
            object_type="session",
            object_id=context.session.session_id if context.session is not None else None,
            details={"auth_method": context.auth_method},
        )
        response = RedirectResponse(destination, status_code=303)
        response.set_cookie(SESSION_COOKIE, raw_token, **identity.session_cookie_options)
        response.delete_cookie(LOGIN_CHALLENGE_COOKIE, path="/auth")
        return response

    @app.post("/auth/local", include_in_schema=False)
    def local_login(
        request: Request,
        username: str = Form(..., max_length=128),
        password: str = Form(..., max_length=1_024),
        login_challenge: str = Form(..., max_length=256),
        next_path: str = Form("/", alias="next", max_length=2_048),
    ):
        destination = IdentityService.safe_next(next_path)
        if identity.auth_mode != "local":
            raise HTTPException(404, "Local account sign-in is unavailable.")
        if not identity.valid_login_challenge(
            request.cookies.get(LOGIN_CHALLENGE_COOKIE), login_challenge
        ):
            return RedirectResponse(
                _query_url(
                    "/auth/login",
                    next=destination,
                    error="login_expired",
                ),
                status_code=303,
            )
        try:
            result = identity.login_local(
                username,
                password,
                client_key=_local_login_client_key(request, local_gateway_peers),
                device_cookie=request.cookies.get(DEVICE_COOKIE),
            )
        except LocalAuthenticationError as exc:
            if exc.device_replayed:
                audit(request, _AUDIT_DEVICE_REPLAY, "denied", details={"auth_method": "local"})
            audit(
                request,
                "auth.login",
                "denied",
                details={"auth_method": "local"},
            )
            code = login_error_code(exc)
            retry = ({"retry_minutes": str(max(1, min(1440, (exc.retry_after_seconds + 59) // 60)))}
                     if code == "local_throttled" and exc.retry_after_seconds is not None else {})
            return RedirectResponse(
                _query_url("/auth/login", next=destination, error=code, **retry),
                status_code=303,
                headers=({"Retry-After": str(exc.retry_after_seconds)}
                         if exc.retry_after_seconds is not None else None),
            )
        context, raw_token = result
        if result.device_replayed:
            audit(request, _AUDIT_DEVICE_REPLAY, "denied", details={"auth_method": "local"})
        audit(
            request,
            "auth.login",
            "success",
            context=context,
            object_type="session",
            object_id=context.session.session_id if context.session is not None else None,
            details={
                "auth_method": "local",
                **({"role": "administrator"} if context.is_administrator else {}),
            },
        )
        if destination == "/" and context.is_administrator and not bench.matters(context.principal_id):
            destination = "/admin/setup"
        response = RedirectResponse(destination, status_code=303)
        response.set_cookie(SESSION_COOKIE, raw_token, **identity.session_cookie_options)
        set_device_cookie(response, result.device_cookie, secure=identity.secure_cookie)
        response.delete_cookie(LOGIN_CHALLENGE_COOKIE, path="/auth")
        return response

    @app.post(
        "/auth/logout",
        dependencies=[Depends(require_csrf)],
        include_in_schema=False,
    )
    def logout(request: Request):
        context = auth_context(request)
        audit(
            request,
            "auth.logout",
            "success",
            context=context,
            object_type="session",
            object_id=context.session.session_id if context.session is not None else None,
            details={"auth_method": context.auth_method},
        )
        identity.logout(context)
        destination = (
            "/auth/signed-out" if identity.auth_mode == "kerberos" else "/auth/login"
        )
        response = RedirectResponse(destination, status_code=303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    register_appearance_routes(app, workspace=bench.workspace, require_csrf=require_csrf,
                               auth_context=auth_context, audit=audit)

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> FileResponse:
        return FileResponse(PACKAGE_ROOT / "static/favicon.ico", media_type="image/x-icon")

    register_local_account_routes(
        app, identity=identity, bench=bench, templates=templates,
        auth_context=auth_context, base_context=base_context, audit=audit,
    )
    from .team_groups import register_team_group_routes
    register_team_group_routes(
        app, identity=identity, bench=bench, templates=templates,
        auth_context=auth_context, base_context=base_context,
        require_csrf=require_csrf, authorized_matter=authorized_matter, audit=audit,
    )
    from .onboarding import register_onboarding_routes
    register_onboarding_routes(
        app, identity=identity, bench=bench, templates=templates,
        auth_context=auth_context, base_context=base_context, audit=audit,
    )

    @app.get("/admin", response_class=HTMLResponse, include_in_schema=False)
    def administrator_console(
        request: Request,
        notice: str = Query("", max_length=240),
        error: str = Query("", max_length=240),
    ):
        context = auth_context(request)
        if not context.is_administrator:
            audit(
                request,
                "admin.console",
                "denied",
                context=context,
            )
            raise HTTPException(403, "Administrator access is required.")
        matter_rows: list[dict[str, object]] = []
        now = bench.workspace.current_time()
        for matter in bench.workspace.all_matters():
            owner = bench.workspace.get_principal(matter.owner_id)
            try:
                bench.workspace.membership(matter.matter_id, context.principal_id)
                current_is_member = True
            except KeyError:
                current_is_member = False
            activity_at = bench.workspace.matter_activity_at(matter.matter_id)
            inactive_days = max(
                0,
                int((now - bench._parse_utc(activity_at)).total_seconds() // 86_400),
            )
            retention = bench.retention_projection(matter)
            stale_reasons: list[str] = []
            if inactive_days >= 30:
                stale_reasons.append(f"No recorded activity for {inactive_days} days")
            if retention["show_warning"]:
                stale_reasons.append(str(retention["label"]))
            matter_rows.append(
                {
                    "matter": matter,
                    "owner": owner,
                    "member_count": len(bench.workspace.members(matter.matter_id)),
                    "current_is_member": current_is_member,
                    "storage": bench.matter_storage_projection(matter),
                    "retention": retention,
                    "activity_at": activity_at,
                    "inactive_days": inactive_days,
                    "stale_reasons": tuple(stale_reasons),
                }
            )
        closure_recoveries = tuple(
            {
                "matter": matter,
                "owner": bench.workspace.get_principal(matter.owner_id),
            }
            for matter in bench.workspace.closure_recovery_matters(
                context.principal_id,
                administrator_override=True,
            )
        )
        principals = identity.membership_candidates(include_disabled=True)
        storage_capacity = bench.storage_capacity_projection(include_managed_usage=True)
        abandoned_uploads = bench.workspace.abandoned_upload_sessions(
            maximum_age_hours=24
        )
        matter_lookup = {
            row["matter"].matter_id: row["matter"] for row in matter_rows
        }
        abandoned_upload_rows = tuple(
            {
                "session": session,
                "matter": matter_lookup.get(session.matter_id),
            }
            for session in abandoned_uploads
        )
        stale_matters = tuple(row for row in matter_rows if row["stale_reasons"])
        maintenance_status = (
            bench.maintenance.status()
            if bench.maintenance is not None
            else {"enabled": False, "last_run_at": "", "last_error": ""}
        )
        backup_status = _backup_status_projection()
        malware_status = scanner_status(bench.malware_scanner, force=True)
        page_context = base_context(request)
        model_portfolio = model_portfolio_projection(
            bench.generator,
            learned_retrieval=page_context["capabilities"]["search"] == "word + meaning",
            answer_workers=bench.answers.worker_count if bench.answers is not None else 0,
            research_workers=(
                bench.research.worker_count if bench.research is not None else 0
            ),
            review_workers=(
                bench.full_review.worker_count if bench.full_review is not None else 0
            ),
            review_source_concurrency=(
                bench.full_review.source_concurrency
                if bench.full_review is not None
                else 0
            ),
            media_ready=bench.media.available,
        )
        audit(
            request,
            "admin.console",
            "success",
            context=context,
            details={"role": "administrator", "count": len(matter_rows)},
        )
        return templates.TemplateResponse(
            request=request,
            name="workbench_admin.html",
            context={
                **page_context,
                "admin_matters": tuple(matter_rows),
                "closure_recoveries": closure_recoveries,
                "stale_matters": stale_matters,
                "admin_principals": principals,
                "abandoned_uploads": abandoned_uploads,
                "abandoned_upload_rows": abandoned_upload_rows,
                "maintenance_status": maintenance_status,
                "backup_status": backup_status,
                "malware_status": malware_status,
                "malware_scan_mode": bench.malware_scan_mode,
                "load_file_scan_types": LOAD_FILE_SCAN_TYPES,
                "model_portfolio": model_portfolio,
                "ingest_counts": bench.workspace.ingest_counts(),
                "media_counts": bench.workspace.media_job_counts(),
                "media_summary_counts": bench.workspace.media_summary_counts(),
                "answer_counts": bench.workspace.answer_counts(),
                "research_counts": bench.workspace.research_counts(),
                "review_counts": bench.workspace.review_counts(),
                "storage_capacity": storage_capacity,
                "storage_policy": bench.storage_policy,
                "format_bytes": format_bytes,
                "notice": notice,
                "error": error,
            },
        )

    @app.post(
        "/admin/matters/{slug}/retention",
        dependencies=[Depends(require_csrf)],
        include_in_schema=False,
    )
    def administrator_set_matter_retention(
        request: Request,
        slug: str,
        expires_on: str = Form(..., max_length=10),
    ):
        context = auth_context(request)
        if not context.is_administrator:
            raise HTTPException(403, "Administrator access is required.")
        matter = authorized_matter(
            request, slug, allow_administrator_write=True
        )
        try:
            bench.retention_for_date(
                matter,
                context.principal_id,
                expires_on,
                administrator_override=True,
            )
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url("/admin", error=str(exc)), status_code=303
            )
        audit(
            request,
            "matter.retention",
            "success",
            context=context,
            matter=matter,
            object_type="matter",
            object_id=matter.matter_id,
            details={"state": "scheduled", "role": "administrator"},
        )
        return RedirectResponse(
            _query_url(
                "/admin",
                notice=(
                    f"Review end date updated. Automatic deletion is scheduled for "
                    f"{bench.retention_projection(matter)['purge_on']}."
                ),
            ),
            status_code=303,
        )

    @app.post(
        "/admin/maintenance/uploads",
        dependencies=[Depends(require_csrf)],
        include_in_schema=False,
    )
    def administrator_cleanup_uploads(request: Request):
        context = auth_context(request)
        if not context.is_administrator:
            raise HTTPException(403, "Administrator access is required.")
        cleaned = bench.cleanup_abandoned_uploads(maximum_age_hours=24)
        audit(
            request,
            "admin.maintenance",
            "success",
            context=context,
            object_type="upload_session",
            details={"count": cleaned, "state": "completed"},
        )
        return RedirectResponse(
            _query_url(
                "/admin",
                notice=(
                    f"Cleaned {cleaned} abandoned upload "
                    f"{'session' if cleaned == 1 else 'sessions'}."
                ),
            ),
            status_code=303,
        )


def register_appearance_routes(app, *, workspace, require_csrf, auth_context, audit):
    def save(request, field, value, next_path):
        context = auth_context(request)
        if value not in CHOICES[field]:
            raise HTTPException(400, f"Choose an available appearance {field}.")
        preference = set_preference(workspace, context.principal_id, field, value)
        audit(request, f"preference.{field}", "success", context=context,
              object_type="principal", object_id=context.principal_id)
        return RedirectResponse(IdentityService.safe_next(next_path, default="/"), status_code=303,
                                headers=response_headers(field.title(), getattr(preference, field)))

    @app.post("/preferences/theme", dependencies=[Depends(require_csrf)], include_in_schema=False)
    def theme(request: Request, theme: str = Form(..., max_length=24),
              next_path: str = Form("/", alias="next", max_length=2_048)):
        return save(request, "theme", theme, next_path)

    @app.post("/preferences/accent", dependencies=[Depends(require_csrf)], include_in_schema=False)
    def accent(request: Request, accent: str = Form(..., max_length=24),
               next_path: str = Form("/", alias="next", max_length=2_048)):
        return save(request, "accent", accent, next_path)
