from __future__ import annotations

from typing import Any


class CommerceError(Exception):
    """Structured domain error matching {ok: false, reason_code, message, suggestions}."""

    def __init__(
        self,
        reason_code: str,
        message: str,
        *,
        status_code: int = 400,
        suggestions: list[str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.message = message
        self.status_code = status_code
        self.suggestions = suggestions or []
        self.extra = extra or {}

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "reason_code": self.reason_code,
            "message": self.message,
            "suggestions": self.suggestions,
        }
        if self.extra:
            payload.update(self.extra)
        return payload
