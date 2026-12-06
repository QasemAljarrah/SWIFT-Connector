"""Replaceable server-side session store. Tokens never leave this module."""
from dataclasses import dataclass
import secrets
import threading
import time
import hashlib
import hmac
from typing import Protocol


@dataclass
class UserSession:
    username: str
    access_token: str
    expires_at: float
    auth_url: str | None = None
    # Application user context (populated when the session comes from the
    # PostgreSQL-backed user store rather than an upstream AML token).
    user_id: int | None = None
    role: str = "analyst"
    display_name: str = ""
    # Time of the user's last request or activity ping (epoch seconds).
    last_activity: float = 0.0
    created_at: float = 0.0
    ip_address: str | None = None


class SessionStore(Protocol):
    def create(self, username: str, access_token: str, expires_at: float, auth_url: str | None = None,
               *, user_id: int | None = None, role: str = "analyst", display_name: str = "",
               ip_address: str | None = None, user_agent: str | None = None) -> str: ...
    def get(self, session_id: str) -> UserSession | None: ...
    def delete(self, session_id: str) -> None: ...
    def refresh_token(self, session_id: str, access_token: str, expires_at: float,
                      auth_url: str | None = None) -> None: ...
    def delete_for_user(self, user_id: int) -> None: ...
    def touch(self, session_id: str) -> None: ...


class InMemorySessionStore:
    def __init__(self, secret_key: str = "") -> None:
        self._sessions: dict[str, UserSession] = {}
        self._lock = threading.RLock()
        self._secret_key = secret_key.encode("utf-8")

    def _key(self, session_id: str) -> str:
        return hmac.new(self._secret_key, session_id.encode("utf-8"), hashlib.sha256).hexdigest() if self._secret_key else session_id

    def create(self, username: str, access_token: str, expires_at: float, auth_url: str | None = None,
               *, user_id: int | None = None, role: str = "analyst", display_name: str = "",
               ip_address: str | None = None, user_agent: str | None = None) -> str:
        session_id = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions[self._key(session_id)] = UserSession(username, access_token, expires_at, auth_url,
                                                                user_id=user_id, role=role,
                                                                display_name=display_name,
                                                                last_activity=time.time(), created_at=time.time(),
                                                                ip_address=(ip_address or "")[:64] or None)
        return session_id

    def key_for(self, session_id: str) -> str:
        return self._key(session_id)

    def end_other_sessions(self, user_id: int, keep_session_id: str | None = None) -> list[str]:
        """Sign a user out of every other session; returns the keys of the sessions ended."""
        keep = self._key(keep_session_id) if keep_session_id else None
        with self._lock:
            ended = [key for key, session in self._sessions.items() if session.user_id == user_id and key != keep]
            for key in ended:
                self._sessions.pop(key, None)
        return ended

    def active_sessions(self) -> list[dict]:
        now = time.time()
        with self._lock:
            return [{"user_id": s.user_id, "ip_address": s.ip_address, "created_at": s.created_at,
                     "last_activity": s.last_activity} for s in self._sessions.values()
                    if s.user_id is not None and s.expires_at > now]

    def touch(self, session_id: str) -> None:
        with self._lock:
            session = self._sessions.get(self._key(session_id))
            if session:
                session.last_activity = time.time()

    def refresh_token(self, session_id: str, access_token: str, expires_at: float,
                      auth_url: str | None = None) -> None:
        key = self._key(session_id)
        with self._lock:
            session = self._sessions.get(key)
            if session:
                session.access_token = access_token
                session.expires_at = expires_at
                if auth_url:
                    session.auth_url = auth_url

    def delete_for_user(self, user_id: int) -> None:
        with self._lock:
            for key, session in list(self._sessions.items()):
                if session.user_id == user_id:
                    self._sessions.pop(key, None)

    def get(self, session_id: str) -> UserSession | None:
        with self._lock:
            key = self._key(session_id)
            session = self._sessions.get(key)
            if session and session.expires_at <= time.time():
                del self._sessions[key]
                return None
            return session

    def delete(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(self._key(session_id), None)

