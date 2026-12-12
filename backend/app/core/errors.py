"""RFC 9457 Problem Details error handling for Evidence OS API."""
from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.logging import get_logger, request_id_var

logger = get_logger(__name__)


class AppError(Exception):
    def __init__(
        self,
        status_code: int,
        title: str,
        detail: str,
        *,
        error_type: str = "about:blank",
        code: str = "internal_error",
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.title = title
        self.detail = detail
        self.error_type = error_type
        self.code = code
        self.extra = extra or {}


def problem_response(
    status_code: int,
    title: str,
    detail: str,
    *,
    code: str = "error",
    instance: str | None = None,
    extra: dict[str, Any] | None = None,
) -> JSONResponse:
    payload: dict[str, Any] = {
        "type": f"https://evidence-os.local/problems/{code}",
        "title": title,
        "status": status_code,
        "detail": detail,
        "code": code,
        "request_id": request_id_var.get(),
    }
    if instance:
        payload["instance"] = instance
    if extra:
        payload.update(extra)
    return JSONResponse(status_code=status_code, content=payload, media_type="application/problem+json")


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return problem_response(
            exc.status_code,
            exc.title,
            exc.detail,
            code=exc.code,
            instance=str(request.url.path),
            extra=exc.extra,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return problem_response(
            422,
            "Validation Error",
            "One or more request parameters failed validation.",
            code="validation_error",
            instance=str(request.url.path),
            extra={"errors": exc.errors()},
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled_exception", path=str(request.url.path), error_type=type(exc).__name__)
        return problem_response(
            500,
            "Internal Server Error",
            "An unexpected internal error occurred.",
            code="internal_server_error",
            instance=str(request.url.path),
        )

