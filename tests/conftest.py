from __future__ import annotations

import json as _json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import APIRoute
from pydantic import ValidationError

from commerce.app import create_app
from commerce.db import create_db_engine, create_session_factory, init_db
from commerce.errors import ToolDomainError
from commerce.routes import get_current_user
from commerce.seed import seed_database


DATASET_DIR = Path(__file__).resolve().parent.parent / "twiggy_genie_v1"


@dataclass
class _Resp:
    status_code: int
    _data: Any
    _raw_text: str | None = None

    @property
    def text(self) -> str:
        if self._raw_text is not None:
            return self._raw_text
        return _json.dumps(self._data)

    def json(self) -> Any:
        return self._data


class DirectAppClient:
    """Fast synchronous FastAPI route runner (avoids anyio socketpair stalls in Windows sandbox)."""

    def __init__(self, app) -> None:
        self.app = app
        self._routes: list[tuple[str, re.Pattern[str], APIRoute]] = []
        def _collect(routes: list[Any]) -> list[Any]:
            flat: list[Any] = []
            for r in routes:
                orig = getattr(r, "original_router", None)
                sub = getattr(orig, "routes", None) if orig is not None else getattr(r, "routes", None)
                if sub is not None and not hasattr(r, "dependant"):
                    flat.extend(_collect(sub))
                else:
                    flat.append(r)
            return flat

        for route in _collect(app.routes):
            if hasattr(route, "dependant") and hasattr(route, "methods") and route.methods:
                regex = "^" + re.sub(r"\{([^}]+)\}", r"(?P<\1>[^/]+)", route.path) + "$"
                compiled = re.compile(regex)
                for method in route.methods:
                    self._routes.append((method.upper(), compiled, route))

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> _Resp:
        hdrs = {k.lower(): v for k, v in (headers or {}).items()}
        for m, pat, route in self._routes:
            if m != method.upper():
                continue
            match = pat.match(path)
            if not match:
                continue
            path_params = match.groupdict()
            session_factory = self.app.state.session_factory
            with session_factory() as session:
                try:
                    dep_names = {d.name for d in route.dependant.dependencies}
                    kwargs: dict[str, Any] = {}
                    if "session" in dep_names:
                        kwargs["session"] = session
                    kwargs.update(path_params)
                    if "user" in dep_names:
                        kwargs["user"] = get_current_user(
                            authorization=hdrs.get("authorization"),
                            session=session,
                        )
                    if route.dependant.body_params:
                        body_field = route.dependant.body_params[0]
                        if json is None:
                            kwargs[body_field.name] = None
                        else:
                            model_cls = body_field.field_info.annotation
                            # Unwrap Optional[Model]
                            args = getattr(model_cls, "__args__", ())
                            if args:
                                model_cls = next((a for a in args if a is not type(None)), model_cls)
                            kwargs[body_field.name] = model_cls.model_validate(json)
                    for hparam in getattr(route.dependant, "header_params", []):
                        alias = (hparam.field_info.alias or hparam.name).lower()
                        kwargs[hparam.name] = hdrs.get(alias, hparam.field_info.default)
                    for qparam in route.dependant.query_params:
                        if params and qparam.name in params:
                            val = params[qparam.name]
                            ann = qparam.field_info.annotation
                            args = getattr(ann, "__args__", ())
                            inner = next((a for a in args if a is not type(None)), ann) if args else ann
                            if inner is bool and isinstance(val, str):
                                val = val.lower() in ("1", "true", "yes")
                            elif inner in (int, float) and val is not None:
                                val = inner(val)
                            kwargs[qparam.name] = val
                        else:
                            kwargs[qparam.name] = qparam.field_info.default
                    result = route.endpoint(**kwargs)
                    if hasattr(result, "sync_generator"):
                        raw = "".join(
                            chunk.decode("utf-8") if isinstance(chunk, (bytes, bytearray)) else str(chunk)
                            for chunk in result.sync_generator()
                        )
                        return _Resp(status_code=result.status_code, _data=None, _raw_text=raw)
                    if hasattr(result, "body"):
                        raw = result.body.decode("utf-8") if result.body else ""
                        try:
                            parsed = _json.loads(raw) if raw else None
                        except Exception:
                            parsed = None
                        return _Resp(status_code=result.status_code, _data=parsed, _raw_text=raw)
                    payload = _json.loads(result.model_dump_json()) if hasattr(result, "model_dump_json") else result
                    return _Resp(status_code=route.status_code or 200, _data=payload)
                except ToolDomainError as exc:
                    return _Resp(status_code=exc.status_code, _data=exc.to_dict())
                except ValidationError as exc:
                    return _Resp(
                        status_code=422,
                        _data={
                            "ok": False,
                            "reason_code": "VALIDATION_ERROR",
                            "message": "Invalid request parameters.",
                            "suggestions": [{"type": "validation_errors", "errors": exc.errors()}],
                        },
                    )
        return _Resp(status_code=404, _data={"ok": False, "reason_code": "NOT_FOUND", "message": "Route not found", "suggestions": []})

    def get(self, path: str, **kw: Any) -> _Resp:
        return self.request("GET", path, **kw)

    def post(self, path: str, **kw: Any) -> _Resp:
        return self.request("POST", path, **kw)

    def patch(self, path: str, **kw: Any) -> _Resp:
        return self.request("PATCH", path, **kw)


@pytest.fixture(scope="session")
def _seeded_template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tmpl_dir = tmp_path_factory.mktemp("seed_template")
    db_path = tmpl_dir / "template.db"
    engine = create_db_engine(f"sqlite:///{db_path}")
    init_db(engine)
    session_factory = create_session_factory(engine)
    with session_factory() as session:
        seed_database(session, DATASET_DIR)
        session.commit()
    engine.dispose()
    return db_path


@pytest.fixture()
def db_session_factory(_seeded_template_db: Path, tmp_path: Path):
    db_path = tmp_path / "test_twiggy.db"
    shutil.copy2(_seeded_template_db, db_path)
    engine = create_db_engine(f"sqlite:///{db_path}")
    session_factory = create_session_factory(engine)
    yield session_factory
    engine.dispose()


@pytest.fixture()
def client(db_session_factory, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TWIGGY_SKIP_DOTENV", "1")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ALLERGEN_STRICT", "false")
    monkeypatch.setenv("ENFORCE_HOURS", "false")
    app = create_app(session_factory=db_session_factory)
    return DirectAppClient(app)


def register_and_login(
    client: DirectAppClient,
    email: str = "alice@example.com",
    password: str = "StrongPass123!",
    profile: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    payload: dict[str, Any] = {
        "email": email,
        "password": password,
        "city": "Bengaluru",
        "diet": "veg",
        "allergens": [],
        "budget_inr": 5000,
        "address_text": "100 MG Road, Bengaluru",
    }
    if profile:
        payload.update(profile)
    resp = client.post("/auth/signup", json=payload)
    assert resp.status_code in (200, 201), resp.text
    data = resp.json()
    return data["token"], data["user"]


def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
