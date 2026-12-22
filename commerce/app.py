from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from commerce.db import default_database_url, session_dependency
from commerce.errors import CommerceError
from commerce.routes import build_router


def create_app(database_url: str | None = None) -> FastAPI:
    db_url = database_url or default_database_url()
    app = FastAPI(title="Twiggy Genie Commerce API", version="1.0.0")

    @app.exception_handler(CommerceError)
    async def _commerce_error_handler(_request: Request, exc: CommerceError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_payload())

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
            for err in exc.errors()
        )
        return JSONResponse(
            status_code=422,
            content={
                "ok": False,
                "reason_code": "VALIDATION_ERROR",
                "message": f"Invalid request parameters: {details}",
                "suggestions": ["Check field types and allowed enum values and retry."],
            },
        )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    get_db = session_dependency(db_url)
    app.include_router(build_router(get_db))
    return app
