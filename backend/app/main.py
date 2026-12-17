"""FastAPI application factory."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, text
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import demo
from app.api.v1 import datasets as datasets_routes
from app.api.v1 import jobs as jobs_routes
from app.core.config import get_settings
from app.core.errors import DataGuardError
from app.core.logging import configure_logging, get_logger
from app.core.visitor import current_visitor
from app.db.models import ValidationRule
from app.db.session import get_engine, session_scope
from app.observability.metrics import HTTP_REQUESTS
from app.validation.registry import catalogue

log = get_logger("app")
API_PREFIX = "/api/v1"


def sync_rule_catalogue() -> None:
    """Mirror the in-code registry into validation_rules (upsert by rule_code)."""
    with session_scope() as db:
        existing = {r.rule_code: r for r in db.execute(select(ValidationRule)).scalars()}
        for meta in catalogue():
            row = existing.get(meta["rule_code"]) or ValidationRule(rule_code=meta["rule_code"])
            row.name, row.category, row.dimension = meta["name"], meta["category"], meta["dimension"]
            row.scope, row.description = meta["scope"], meta["description"]
            row.default_severity, row.configuration_schema = meta["default_severity"], meta["configuration_schema"]
            db.add(row)


def _error(status: int, code: str, message: str, request: Request, details: Any = None) -> JSONResponse:
    rid = getattr(request.state, "request_id", None)
    return JSONResponse(
        status_code=status, content={"error": {"code": code, "message": message, "details": details, "request_id": rid}}
    )


def _serve_frontend(app: FastAPI, directory: Path) -> None:
    app.mount("/assets", StaticFiles(directory=directory / "assets"))
    headers = {
        "Cache-Control": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "same-origin",
    }

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def spa(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise StarletteHTTPException(404, "Not Found")
        return FileResponse(directory / "index.html", headers=headers)  # client-side routing


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        settings.ensure_dirs()
        try:
            if not settings.stateless_instances:  # otherwise done once by app.demo_seed
                sync_rule_catalogue()
        except Exception:  # noqa: BLE001 - the API still starts; /health reports the database state
            log.exception("rule catalogue sync failed")
        yield

    app = FastAPI(
        title="DATAGUARD API",
        version="1.0.0",
        lifespan=lifespan,
        description="Enterprise Data Quality and Validation Platform",
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=f"{API_PREFIX}/docs",
        redoc_url=None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "X-Request-ID"],
        expose_headers=["X-Request-ID", "Content-Disposition"],
    )

    @app.middleware("http")
    async def demo_guard(request: Request, call_next):  # noqa: ANN001, ANN202
        if not settings.public_demo:
            return await call_next(request)
        try:
            await run_in_threadpool(demo.check_write, request, settings)
        except DataGuardError as exc:
            return _error(exc.status_code, exc.code, exc.message, request)
        visitor, is_new = demo.visitor_from(request)
        token = current_visitor.set(visitor)
        try:
            response = await call_next(request)
        finally:
            current_visitor.reset(token)
        if is_new:
            secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
            response.set_cookie(demo.COOKIE, visitor, max_age=30 * 86400, httponly=True, samesite="lax", secure=secure)
        return response

    @app.middleware("http")
    async def request_context(request: Request, call_next):  # noqa: ANN001, ANN202
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex
        request.state.request_id = rid[:64]
        start = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        HTTP_REQUESTS.labels(request.method, getattr(route, "path", "unmatched"), str(response.status_code)).observe(
            time.perf_counter() - start
        )
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    @app.exception_handler(DataGuardError)
    async def domain_error(request: Request, exc: DataGuardError) -> JSONResponse:
        return _error(exc.status_code, exc.code, exc.message, request, exc.details)

    @app.exception_handler(RequestValidationError)
    async def request_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        return _error(422, "request_validation_error", "Request validation failed", request, details)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _error(exc.status_code, "http_error", str(exc.detail), request)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error", extra={"request_id": getattr(request.state, "request_id", None)})
        return _error(500, "internal_error", "Internal server error", request)

    @app.get(f"{API_PREFIX}/health", tags=["health"])
    def health() -> JSONResponse:
        checks: dict[str, str] = {}
        try:
            with get_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
            checks["database"] = "ok"
        except Exception:  # noqa: BLE001
            checks["database"] = "unavailable"
        if settings.task_execution_mode == "celery":
            try:
                import redis

                redis.Redis.from_url(settings.redis_url, socket_connect_timeout=1).ping()
                checks["redis"] = "ok"
            except Exception:  # noqa: BLE001
                checks["redis"] = "unavailable"
        healthy = all(v == "ok" for v in checks.values())
        return JSONResponse(
            status_code=200 if healthy else 503,
            content={
                "status": "ok" if healthy else "degraded",
                "checks": checks,
                "execution_mode": settings.task_execution_mode,
                "version": app.version,
                "public_demo": settings.public_demo,
            },
        )

    app.include_router(datasets_routes.router, prefix=API_PREFIX)
    app.include_router(jobs_routes.router, prefix=API_PREFIX)
    if settings.frontend_dir is not None:
        _serve_frontend(app, settings.frontend_dir)
    return app


app = create_app()
