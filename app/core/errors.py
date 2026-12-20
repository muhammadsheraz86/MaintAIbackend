"""Canonical error codes, AppError exception, and FastAPI error handlers."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.core.logging import get_logger, get_request_id

logger = get_logger(__name__)


class ErrorCode(StrEnum):
    """Canonical API error codes shared across backend and frontend."""

    AUTH_REQUIRED = "AUTH_REQUIRED"
    ACCESS_DENIED = "ACCESS_DENIED"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    INVALID_TRANSITION = "INVALID_TRANSITION"
    DUPLICATE_ID = "DUPLICATE_ID"
    AI_UNAVAILABLE = "AI_UNAVAILABLE"
    UPLOAD_FAILED = "UPLOAD_FAILED"
    RATE_LIMITED = "RATE_LIMITED"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"


class FieldError(BaseModel):
    """Field-level validation error detail."""

    field: str
    message: str


class ErrorResponse(BaseModel):
    """Standard error envelope returned on all 4xx/5xx responses."""

    code: ErrorCode
    message: str
    request_id: str
    field_errors: list[FieldError] = Field(default_factory=list)
    details: dict[str, Any] | None = None


class AppError(Exception):
    """Typed domain/application exception rendered into the canonical error envelope."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        status_code: int | None = None,
        field_errors: list[FieldError] | None = None,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code or _DEFAULT_STATUS_CODES[code]
        self.field_errors = field_errors or []
        self.details = details
        self.headers = headers or {}


_DEFAULT_STATUS_CODES: dict[ErrorCode, int] = {
    ErrorCode.AUTH_REQUIRED: status.HTTP_401_UNAUTHORIZED,
    ErrorCode.ACCESS_DENIED: status.HTTP_403_FORBIDDEN,
    ErrorCode.VALIDATION_ERROR: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.NOT_FOUND: status.HTTP_404_NOT_FOUND,
    ErrorCode.CONFLICT: status.HTTP_409_CONFLICT,
    ErrorCode.INVALID_TRANSITION: status.HTTP_409_CONFLICT,
    ErrorCode.DUPLICATE_ID: status.HTTP_409_CONFLICT,
    ErrorCode.AI_UNAVAILABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
    ErrorCode.UPLOAD_FAILED: status.HTTP_400_BAD_REQUEST,
    ErrorCode.RATE_LIMITED: status.HTTP_429_TOO_MANY_REQUESTS,
    ErrorCode.QUOTA_EXCEEDED: status.HTTP_429_TOO_MANY_REQUESTS,
}


def _build_error_response(
    *,
    code: ErrorCode,
    message: str,
    status_code: int,
    field_errors: list[FieldError] | None = None,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    request_id = get_request_id()
    body = ErrorResponse(
        code=code,
        message=message,
        request_id=request_id,
        field_errors=field_errors or [],
        details=details,
    )
    response_headers = {"X-Request-ID": request_id}
    if headers:
        response_headers.update(headers)
    return JSONResponse(
        status_code=status_code,
        content=body.model_dump(exclude_none=True),
        headers=response_headers,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Attach canonical exception handlers to the FastAPI app."""

    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        return _build_error_response(
            code=exc.code,
            message=exc.message,
            status_code=exc.status_code,
            field_errors=exc.field_errors,
            details=exc.details,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        fields: list[FieldError] = []
        for err in exc.errors():
            loc_parts = [str(p) for p in err.get("loc", ()) if p not in ("body",)]
            field_name = ".".join(loc_parts) if loc_parts else "request"
            fields.append(
                FieldError(field=field_name, message=str(err.get("msg", "Invalid value")))
            )
        return _build_error_response(
            code=ErrorCode.VALIDATION_ERROR,
            message="Request validation failed",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            field_errors=fields,
        )

    @app.exception_handler(HTTPException)
    async def handle_http_exception(_request: Request, exc: HTTPException) -> JSONResponse:
        code = _status_to_error_code(exc.status_code)
        detail = exc.detail if isinstance(exc.detail, str) else "Request failed"
        hdrs = dict(exc.headers) if exc.headers else None
        return _build_error_response(
            code=code,
            message=detail,
            status_code=exc.status_code,
            headers=hdrs,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
        logger.exception(
            "unhandled_exception",
            path=request.url.path,
            method=request.method,
            exc_type=type(exc).__name__,
        )
        return _build_error_response(
            code=ErrorCode.CONFLICT,
            message="An unexpected internal error occurred",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


def _status_to_error_code(status_code: int) -> ErrorCode:
    if status_code == status.HTTP_401_UNAUTHORIZED:
        return ErrorCode.AUTH_REQUIRED
    if status_code == status.HTTP_403_FORBIDDEN:
        return ErrorCode.ACCESS_DENIED
    if status_code == status.HTTP_404_NOT_FOUND:
        return ErrorCode.NOT_FOUND
    if status_code == status.HTTP_429_TOO_MANY_REQUESTS:
        return ErrorCode.RATE_LIMITED
    if status_code in (status.HTTP_400_BAD_REQUEST, status.HTTP_422_UNPROCESSABLE_CONTENT):
        return ErrorCode.VALIDATION_ERROR
    return ErrorCode.CONFLICT
