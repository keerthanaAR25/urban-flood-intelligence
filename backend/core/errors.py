"""Domain errors carrying remediation guidance."""
from __future__ import annotations


class UFIError(Exception):
    status_code = 500

    def __init__(self, message: str, remediation: str | None = None, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.remediation = remediation
        self.details = details or {}

    def to_dict(self) -> dict:
        return {"error": type(self).__name__, "message": self.message,
                "remediation": self.remediation, "details": self.details}


class DatabaseUnavailable(UFIError):
    status_code = 503


class DatasetNotReady(UFIError):
    status_code = 409


class InvalidRequest(UFIError):
    status_code = 422


class NotFound(UFIError):
    status_code = 404
