"""Error type shared by the SONiC configuration APIs (RESTCONF, gNMI, CLI)."""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse


class RestconfError(Exception):
    def __init__(self, status: int, tag: str, message: str, path: str | None = None):
        super().__init__(message)
        self.status, self.tag, self.message, self.path = status, tag, message, path

    def response(self) -> JSONResponse:
        err: dict[str, Any] = {"error-type": "application", "error-tag": self.tag, "error-message": self.message}
        if self.path:
            err["error-path"] = self.path
        return JSONResponse({"ietf-restconf:errors": {"error": [err]}}, status_code=self.status)
