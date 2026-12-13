"""Local, opt-in read API for one explicitly configured workspace."""
from contextlib import closing
from datetime import date
import os
from pathlib import Path
import re
import secrets
import sqlite3

from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

ID = re.compile("[a-f0-9]{32}")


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


def read(path: Path, query: str, params: tuple):
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            return db.execute(query, params).fetchall()
    except sqlite3.Error:
        raise HTTPException(503, "data_unavailable") from None


def create_app():
    root = Path(os.environ["PDD_API_ACCOUNTS"]).resolve(strict=True)
    workspace = os.environ["PDD_API_WORKSPACE"]
    token = os.environ["PDD_API_TOKEN"]
    if not root.is_dir() or (workspace != "primary" and not ID.fullmatch(workspace)):
        raise ValueError("Invalid account directory or workspace")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,}", token):
        raise ValueError("Use a random URL-safe API token of at least 32 characters")

    def authorize(auth: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False))):
        if not auth or not secrets.compare_digest(auth.credentials.encode(), token.encode()):
            raise HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})

    app = FastAPI(dependencies=[Depends(authorize)], docs_url=None, redoc_url=None, openapi_url=None)
    registry = root / "registry.db"

    @app.get("/api/v1/shops")
    def shops() -> list[Shop]:
        rows = read(registry, "SELECT id,label,status FROM accounts WHERE workspace=? ORDER BY rowid",
                    (workspace,))
        return [Shop(**dict(row)) for row in rows]

    @app.get("/api/v1/shops/{shop_id}/coverage")
    def coverage(shop_id: str, day: date) -> Report:
        rows = read(registry, "SELECT mall,status FROM accounts WHERE workspace=? AND id=?",
                    (workspace, shop_id))
        if not ID.fullmatch(shop_id) or not rows:
            raise HTTPException(404, "shop_not_found")
        mall, status = rows[0]
        if status != "ready" or not re.fullmatch("[1-9][0-9]*", mall or ""):
            raise HTTPException(409, "shop_not_ready")
        path = root / shop_id / "pdd.db"
        if path.resolve() != path:
            raise HTTPException(503, "data_unavailable")
        sources = read(path, """SELECT kind,status,row_count,updated_at FROM detail_coverage
                               WHERE mall_id=? AND day=? ORDER BY kind""", (mall, day.isoformat()))
        return Report(shop_id=shop_id, day=day, sources=[Coverage(**dict(row)) for row in sources])

    return app
