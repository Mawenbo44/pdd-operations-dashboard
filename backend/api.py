"""Opt-in member API. All business and identity databases are read-only."""
from datetime import date
import os
from pathlib import Path
import re

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from backend.auth import Auth
from backend.directory import Actor, Directory, ID, Member, read


class Shop(BaseModel):
    id: str
    label: str
    status: str


class Coverage(BaseModel):
    kind: str
    status: str
    row_count: int | None
    updated_at: str


class Report(BaseModel):
    shop_id: str
    day: date
    sources: list[Coverage]


def create_app():
    root = Path(os.environ["PDD_API_ACCOUNTS"]).resolve(strict=True)
    members = Path(os.environ["PDD_API_MEMBERS"]).resolve(strict=True)
    admin = os.getenv("PDD_API_ADMIN_FILE")
    admin_file = Path(admin).resolve(strict=True) if admin else None
    if not root.is_dir() or not members.is_file() or (admin_file and not admin_file.is_file()):
        raise ValueError("Invalid API data configuration")
    directory = Directory(members, admin_file)
    auth = Auth(directory)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(auth.routes())
    registry = root / "registry.db"

    @app.middleware("http")
    async def private_responses(request: Request, call_next):
        if request.method == "POST" and request.url.path == "/api/v1/auth/login":
            size = request.headers.get("content-length", "")
            if not re.fullmatch("[0-9]{1,4}", size) or int(size) > 4096:
                return JSONResponse({"detail": "invalid_length"}, status_code=413,
                                    headers={"Cache-Control": "no-store"})
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        # FastAPI validation details can contain the original request body.
        return JSONResponse({"detail": "invalid_request"}, status_code=422)

    @app.get("/api/v1/members")
    def members_page(actor: Actor = Depends(auth.require("members:read")),
                     limit: int = Query(50, ge=1, le=100),
                     offset: int = Query(0, ge=0, le=2**31 - 1)) -> list[Member]:
        return directory.members.team(actor, limit, offset)

    @app.get("/api/v1/shops")
    def shops(actor: Actor = Depends(auth.require("shops:read"))) -> list[Shop]:
        rows = read(registry, "SELECT id,label,status FROM accounts WHERE workspace=? ORDER BY rowid",
                    (actor.workspace,))
        return [Shop(**dict(row)) for row in rows]

    def registered_mall(shop_id: str, actor: Actor) -> str:
        rows = read(registry, "SELECT mall,status FROM accounts WHERE workspace=? AND id=?",
                    (actor.workspace, shop_id))
        if not ID.fullmatch(shop_id) or len(rows) != 1:
            raise HTTPException(404, "shop_not_found")
        mall, status = rows[0]
        if status != "ready" or not isinstance(mall, str) or not re.fullmatch("[1-9][0-9]*", mall):
            raise HTTPException(409, "shop_not_ready")
        return mall

    @app.get("/api/v1/shops/{shop_id}/coverage")
    def coverage(shop_id: str, day: list[str] = Query(..., min_length=1, max_length=1),
                 actor: Actor = Depends(auth.require("coverage:read"))) -> Report:
        # A business day is an exact calendar label. Do not coerce timestamps
        # or silently pick the last of several query values.
        try:
            business_day = date.fromisoformat(day[0])
        except ValueError:
            raise HTTPException(422, "invalid_request") from None
        if business_day.isoformat() != day[0]:
            raise HTTPException(422, "invalid_request")
        mall = registered_mall(shop_id, actor)
        path = root / shop_id / "pdd.db"
        if path.resolve() != path:
            raise HTTPException(503, "data_unavailable")
        sources = read(path, """SELECT kind,status,row_count,updated_at FROM detail_coverage
                               WHERE mall_id=? AND day=? ORDER BY kind""", (mall, day[0]))
        if registered_mall(shop_id, actor) != mall:
            raise HTTPException(409, "shop_not_ready")
        return Report(shop_id=shop_id, day=business_day, sources=[Coverage(**dict(row)) for row in sources])

    return app
