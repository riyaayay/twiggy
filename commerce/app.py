from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, sessionmaker

from commerce.db import create_db_engine, create_session_factory, init_db
from commerce.errors import ToolDomainError
from commerce.routes import router as commerce_router
from commerce.seed import seed_database
from genie.chat_routes import chat_router
from mcp_server.server import mcp_router


def _load_dotenv_if_present(env_path: Path | None = None) -> None:
    target = env_path or (Path(__file__).resolve().parent.parent / ".env")
    if not target.exists():
        return
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip("'\"")
        if key and key not in os.environ and val != "":
            os.environ[key] = val


def create_app(
    session_factory: sessionmaker[Session] | None = None,
    database_url: str | None = None,
    dataset_dir: Path | None = None,
) -> FastAPI:
    _load_dotenv_if_present()
    app = FastAPI(title="Twiggy Genie Commerce API", version="1.0.0")

    if session_factory is None:
        engine = create_db_engine(database_url)
        init_db(engine)
        session_factory = create_session_factory(engine)
        ds_dir = dataset_dir or (Path(__file__).resolve().parent.parent / "twiggy_genie_v1")
        if ds_dir.exists():
            with session_factory() as session:
                seed_database(session, ds_dir)
                session.commit()

    app.state.session_factory = session_factory

    @app.exception_handler(ToolDomainError)
    async def domain_error_handler(_: Request, exc: ToolDomainError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "ok": False,
                "reason_code": "VALIDATION_ERROR",
                "message": "Invalid request parameters.",
                "suggestions": [{"type": "validation_errors", "errors": exc.errors()}],
            },
        )

    app.include_router(commerce_router)
    app.include_router(mcp_router)
    app.include_router(chat_router)
    return app
