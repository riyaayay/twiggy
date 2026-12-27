from __future__ import annotations

from typing import Any


class ToolDomainError(Exception):
    """Structured domain error conforming to Rule 4: {ok:false, reason_code, message, suggestions}."""

    def __init__(
        self,
        reason_code: str,
        message: str,
        suggestions: list[dict[str, Any]] | None = None,
        status_code: int = 400,
    ) -> None:
        super().__init__(message)
        self.ok = False
        self.reason_code = reason_code
        self.message = message
        self.suggestions = suggestions if suggestions is not None else []
        self.status_code = status_code

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "reason_code": self.reason_code,
            "message": self.message,
            "suggestions": self.suggestions,
        }
