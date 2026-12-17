"""Domain errors and their HTTP mapping. Stack traces are never returned to clients."""

from __future__ import annotations

from typing import Any


class DataGuardError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class NotFoundError(DataGuardError):
    status_code = 404
    code = "not_found"


class ForbiddenError(DataGuardError):
    status_code = 403
    code = "forbidden"


class ConflictError(DataGuardError):
    status_code = 409
    code = "conflict"


class ValidationConfigError(DataGuardError):
    status_code = 422
    code = "invalid_configuration"


class UnsupportedFileError(DataGuardError):
    status_code = 415
    code = "unsupported_file"


class FileTooLargeError(DataGuardError):
    status_code = 413
    code = "file_too_large"


class IngestionError(DataGuardError):
    status_code = 422
    code = "ingestion_error"


class ResourceLimitError(DataGuardError):
    status_code = 422
    code = "resource_limit_exceeded"


class JobCancelledError(DataGuardError):
    status_code = 409
    code = "job_cancelled"


class ProcessingTimeoutError(DataGuardError):
    status_code = 408
    code = "processing_timeout"
