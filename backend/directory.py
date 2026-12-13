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

from deploy.login.members import Members, PRIMARY, ROLES, canonical, derive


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
        # Use the Web derivation routine outside the read lock. Check the same
        # credential revision again in case a password changed during verification.
        with self.db() as db:
            row = db.execute("SELECT id,salt,derived FROM members WHERE normalized=?",
                             (canonical(name),)).fetchone()
        trial = derive(password, row["salt"] if row else bytes(16))
        if not row or not hmac.compare_digest(trial, row["derived"]):
            return None
        current = self.actor(row["id"])
        if current and current.revision == sha256(row["salt"] + trial).digest():
            return current
        return None

    def actor(self, uid) -> Identity | None:
        # Only the separate primary credential can establish the built-in admin.
        if not isinstance(uid, str) or not ID.fullmatch(uid):
            return None
        row = super().actor(uid)
        if not row or row["role"] not in ROLES:
            return None
        if row["workspace"] == "primary":
            if row["role"] == "owner":
                return None
        elif not ID.fullmatch(row["workspace"]):
            return None
        versions = read(self.path, """SELECT salt,derived FROM members
            WHERE id=? AND workspace=? AND role=? AND active=1""",
                        (uid, row["workspace"], row["role"]))
        if not versions:
            return None
        salt, derived = versions[0]
        return Identity(Actor(**row), sha256(salt + derived).digest())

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
            name, encoded = self.admin_file.read_text(encoding="utf-8").strip().split(":", 1)
            if not name or not encoded or "\n" in encoded or encoded.startswith(("!", "*")):
                raise ValueError
            return name, encoded
        except (OSError, ValueError):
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
                # Same Linux credential format and exact account check as auth.py.
                try:
                    import crypt
                    result = crypt.crypt(password, encoded)
                except (ImportError, OSError, ValueError):
                    raise HTTPException(503, "identity_unavailable") from None
                if (result and not result.startswith("*")
                        and hmac.compare_digest(result.encode(), encoded.encode())
                        and hmac.compare_digest(name.encode(), account.encode())):
                    return self._primary(account, encoded)
                return None
        return self.members.authenticate(name, password)

    def current(self, uid: str) -> Identity | None:
        if uid == PRIMARY["id"] and self.admin_file:
            return self._primary(*self._admin_record())
        return self.members.actor(uid)
