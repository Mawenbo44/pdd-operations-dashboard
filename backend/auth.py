"""Process-local API sessions. No Web cookie or external session store."""
from collections import deque
from dataclasses import dataclass
from hashlib import sha256
import secrets
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from backend.directory import Actor, Directory, Identity


TTL = 12 * 3600
MAX_SESSIONS = 4096
LOGIN_WINDOW = 60
LOGIN_LIMIT = 10
CHALLENGE = {"WWW-Authenticate": "Bearer"}
READ = ("shops:read", "coverage:read")
PERMISSIONS = {"owner": (*READ, "members:read"), "operator": READ, "viewer": READ}
bearer = HTTPBearer(auto_error=False)


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=128)
    password: SecretStr = Field(min_length=1, max_length=512)


class Profile(Actor):
    permissions: tuple[str, ...]


class Grant(BaseModel):
    access_token: str
    token_type: str = "Bearer"
    expires_in: int


@dataclass(frozen=True)
class Session:
    identity: Identity
    expires: float


def token_key(auth: HTTPAuthorizationCredentials | None = Depends(bearer)) -> bytes:
    if not auth or len(auth.credentials) != 43:
        raise HTTPException(401, "unauthorized", headers=CHALLENGE)
    return sha256(auth.credentials.encode()).digest()


class Auth:
    def __init__(self, directory: Directory):
        self.directory = directory
        self.sessions: dict[bytes, Session] = {}
        self.attempts: dict[str, deque] = {}
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(2)

    def _check_rate(self, client: str):
        now = time.monotonic()
        with self.lock:
            if len(self.attempts) >= 2048:
                self.attempts = {k: q for k, q in self.attempts.items()
                                 if q and q[-1] > now - LOGIN_WINDOW}
                if client not in self.attempts and len(self.attempts) >= 2048:
                    raise HTTPException(429, "try_later", headers={"Retry-After": str(LOGIN_WINDOW)})
            window = self.attempts.setdefault(client, deque())
            while window and window[0] <= now - LOGIN_WINDOW:
                window.popleft()
            if len(window) >= LOGIN_LIMIT:
                wait = max(1, int(window[0] + LOGIN_WINDOW - now) + 1)
                raise HTTPException(429, "try_later", headers={"Retry-After": str(wait)})
            window.append(now)

    def login(self, request: Request, body: Login) -> Grant:
        self._check_rate(request.client.host if request.client else "local")
        if not self.slots.acquire(blocking=False):
            raise HTTPException(429, "try_later", headers={"Retry-After": "1"})
        try:
            identity = self.directory.login(body.username, body.password.get_secret_value())
        finally:
            self.slots.release()
        if not identity:
            raise HTTPException(401, "invalid_credentials", headers=CHALLENGE)

        token = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self.lock:
            for key in [k for k, s in self.sessions.items() if s.expires <= now]:
                del self.sessions[key]
            if len(self.sessions) >= MAX_SESSIONS:
                raise HTTPException(503, "session_capacity")
            self.sessions[sha256(token.encode()).digest()] = Session(identity, now + TTL)
        return Grant(access_token=token, expires_in=TTL)

    def current(self, key: bytes = Depends(token_key)) -> Actor:
        with self.lock:
            session = self.sessions.get(key)
        if session and session.expires > time.monotonic():
            current = self.directory.current(session.identity.actor.id)
            # Transfers, password changes and role changes require a fresh login.
            if current == session.identity:
                return current.actor
        with self.lock:
            self.sessions.pop(key, None)
        raise HTTPException(401, "unauthorized", headers=CHALLENGE)

    def require(self, permission: str):
        def check(actor: Actor = Depends(self.current)) -> Actor:
            if permission not in PERMISSIONS.get(actor.role, ()):
                raise HTTPException(403, "forbidden")
            return actor
        return check

    def routes(self):
        router = APIRouter(prefix="/api/v1/auth")
        router.post("/login")(self.login)

        @router.get("/me")
        def me(actor: Actor = Depends(self.current)) -> Profile:
            return Profile(**actor.model_dump(), permissions=PERMISSIONS[actor.role])

        @router.post("/logout", status_code=204)
        def logout(key: bytes = Depends(token_key)) -> Response:
            # Allow logout even during a temporary member database outage.
            with self.lock:
                self.sessions.pop(key, None)
            return Response(status_code=204)

        return router
