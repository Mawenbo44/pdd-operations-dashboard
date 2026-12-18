"""Read-only access to the existing Web member and shop data."""
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
import hmac
from pathlib import Path
import re
import sqlite3
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict

from deploy.login.members import Members, PRIMARY, canonical, derive
from deploy.login.admin_password import read_admin, verify_admin


ID = re.compile("[a-f0-9]{32}")
Role = Literal["owner", "operator", "viewer"]


class Actor(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: str
    username: str
    workspace: str
    role: Role


@dataclass(frozen=True)
class Identity:
    actor: Actor
    # Session comparison only. Never put password material or this value in API models.
    revision: bytes = field(repr=False)


class Member(BaseModel):
    id: str
    username: str
    role: Role
    active: bool


@contextmanager
def readonly(path: Path):
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            yield db
    except sqlite3.Error:
        raise HTTPException(503, "data_unavailable") from None


def read(path: Path, query: str, params: tuple):
    with readonly(path) as db:
        return db.execute(query, params).fetchall()


class MemberReader(Members):
    """Reuse Web password verification and active-owner checks, without schema setup."""

    def __init__(self, path: Path):
        # Members.__init__ creates tables, even for a read-only caller.
        self.path = path

    def db(self, write=False):
        if write:
            raise PermissionError("Read-only directory")
        return readonly(self.path)

    def authenticate(self, name: str, password: str) -> Identity | None:
        verified = self.verify(name, password, derive_password=derive)
        return Identity(Actor(**verified[0]), verified[1]) if verified else None

    def actor(self, uid) -> Identity | None:
        entry = self.identity(uid)
        return Identity(Actor(**entry[0]), entry[1]) if entry else None

    def team(self, actor: Actor, limit: int, offset: int) -> list[Member]:
        # The Web admin roster also includes independent merchants. The API
        # deliberately returns only colleagues from the current workspace.
        rows = read(self.path, """SELECT id,username,role,active FROM members
            WHERE workspace=? AND id<>? ORDER BY created DESC,id LIMIT ? OFFSET ?""",
                    (actor.workspace, actor.id, limit, offset))
        return [Member(**dict(row)) for row in rows]


class Directory:
    def __init__(self, members: Path, admin_file: Path | None):
        self.members = MemberReader(members)
        self.admin_file = admin_file

    def _admin_record(self):
        try:
            return read_admin(self.admin_file)
        except OSError:
            raise HTTPException(503, "identity_unavailable") from None

    @staticmethod
    def _primary(name: str, encoded: str) -> Identity:
        return Identity(Actor(**PRIMARY), sha256(f"{name}:{encoded}".encode()).digest())

    def login(self, name: str, password: str) -> Identity | None:
        if "\x00" in name or "\x00" in password:
            return None
        if self.admin_file:
            account, encoded = self._admin_record()
            if canonical(name) == canonical(account):
                try:
                    valid = verify_admin(password, encoded)
                except OSError:
                    raise HTTPException(503, "identity_unavailable") from None
                if (valid and hmac.compare_digest(name.encode(), account.encode())
                        and self._admin_record() == (account, encoded)):
                    return self._primary(account, encoded)
                return None
        return self.members.authenticate(name, password)

    def current(self, uid: str) -> Identity | None:
        if uid == PRIMARY["id"] and self.admin_file:
            return self._primary(*self._admin_record())
        return self.members.actor(uid)
