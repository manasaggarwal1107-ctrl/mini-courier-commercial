"""Password hashing, signed access tokens, opaque one-time tokens, CSRF binding and rate limiting.

Nothing in this module logs or returns secret material other than to its caller.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

ACCESS_COOKIE = "mc_access"
REFRESH_COOKIE = "mc_refresh"
CSRF_COOKIE = "mc_csrf"
CSRF_HEADER = "x-csrf-token"
REFRESH_COOKIE_PATH = "/api/v1/auth"
_JWT_ALG = "HS256"
_ISSUER = "mini-courier-commercial"


class PasswordService:
    """Argon2id hashing (argon2-cffi defaults follow the RFC 9106 low-memory profile)."""

    def __init__(self, fast: bool = False) -> None:
        # The reduced profile is only selected for APP_ENV=test (see AppSettings).
        self._hasher = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1) if fast else PasswordHasher()
        self._dummy = self._hasher.hash(secrets.token_urlsafe(16))

    def hash(self, password: str) -> str:
        return self._hasher.hash(password)

    def verify(self, password_hash: str | None, password: str) -> bool:
        """Constant-ish work whether or not the account exists (anti-enumeration)."""
        try:
            return self._hasher.verify(password_hash or self._dummy, password) and password_hash is not None
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    def needs_rehash(self, password_hash: str) -> bool:
        return self._hasher.check_needs_rehash(password_hash)


def validate_password_strength(password: str, email: str | None = None) -> str | None:
    """Return a user-facing problem description, or ``None`` when acceptable."""
    if len(password) < 12:
        return "Password must be at least 12 characters"
    if len(password) > 128:
        return "Password must be at most 128 characters"
    if not password.strip():
        return "Password cannot be blank"
    if len(set(password)) < 5:
        return "Password is too repetitive"
    if email and password.strip().lower() == email.strip().lower():
        return "Password must not be the same as the email address"
    return None


def new_opaque_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Opaque tokens are high-entropy, so a fast SHA-256 digest is sufficient for storage."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AccessClaims:
    user_id: uuid.UUID
    session_id: uuid.UUID
    expires_at: datetime


def key_id(secret: str) -> str:
    """Public, non-reversible identifier of a signing key (first 16 hex of SHA-256)."""
    return hashlib.sha256(f"kid:{secret}".encode()).hexdigest()[:16]


class TokenService:
    """HS256 access tokens and session-bound CSRF tokens with signing-key rotation.

    ``secret`` signs everything new. ``previous_secrets`` are accepted for
    verification only, so rotating ``COURIER_AUTH_SECRET`` does not sign anybody
    out: move the old value to ``COURIER_AUTH_SECRET_PREVIOUS``, deploy, and remove
    it after the overlap window (>= access-token lifetime, 15 min; CSRF tokens are
    re-issued by ``/auth/me`` and ``/auth/refresh``, so one session lifetime is the
    safe maximum). Tokens carry a ``kid`` header; tokens from before Phase 12
    (no ``kid``) are verified against all accepted keys.
    """

    def __init__(self, secret: str, access_minutes: int, previous_secrets: tuple[str, ...] = ()) -> None:
        self._secret = secret
        self._access_minutes = access_minutes
        self._keys = {key_id(secret): secret}
        for old in previous_secrets:
            self._keys.setdefault(key_id(old), old)
        self.current_kid = key_id(secret)

    def issue_access(self, user_id: uuid.UUID, session_id: uuid.UUID, now: datetime | None = None) -> str:
        now = now or datetime.now(timezone.utc)
        payload = {"sub": str(user_id), "sid": str(session_id), "typ": "access", "iss": _ISSUER,
                   "iat": int(now.timestamp()), "exp": int((now + timedelta(minutes=self._access_minutes)).timestamp())}
        return jwt.encode(payload, self._secret, algorithm=_JWT_ALG, headers={"kid": self.current_kid})

    def decode_access(self, token: str) -> AccessClaims | None:
        try:
            kid = jwt.get_unverified_header(token).get("kid")
        except jwt.PyJWTError:
            return None
        candidates = [self._keys[kid]] if kid in self._keys else ([] if kid else list(self._keys.values()))
        for secret in candidates:
            try:
                data = jwt.decode(token, secret, algorithms=[_JWT_ALG], issuer=_ISSUER,
                                  options={"require": ["exp", "sub", "sid", "typ", "iss"]})
            except jwt.InvalidSignatureError:
                continue
            except (jwt.PyJWTError, ValueError, KeyError):
                return None
            try:
                if data.get("typ") != "access":
                    return None
                return AccessClaims(uuid.UUID(data["sub"]), uuid.UUID(data["sid"]),
                                    datetime.fromtimestamp(data["exp"], timezone.utc))
            except (ValueError, KeyError):
                return None
        return None

    @property
    def access_seconds(self) -> int:
        return self._access_minutes * 60

    @staticmethod
    def _csrf(secret: str, session_id: uuid.UUID) -> str:
        return hmac.new(secret.encode(), f"csrf:{session_id}".encode(), hashlib.sha256).hexdigest()

    def csrf_for_session(self, session_id: uuid.UUID) -> str:
        """CSRF token bound to the server-side session (signed double-submit pattern)."""
        return self._csrf(self._secret, session_id)

    def csrf_valid(self, session_id: uuid.UUID, presented: str | None) -> bool:
        if not presented:
            return False
        return any(hmac.compare_digest(self._csrf(secret, session_id), presented) for secret in self._keys.values())


class RateLimiter:
    """In-process sliding-window limiter (``COURIER_RATE_LIMIT_BACKEND=memory``).

    Per process only: limits reset on restart and are not shared between instances.
    Used by the isolated test environment; other environments default to
    :class:`DatabaseRateLimiter`.
    """
    backend = "memory"

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window_seconds: float) -> bool:
        """Record an attempt; return ``False`` once the limit is exceeded in the window."""
        now = time.monotonic()
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and now - bucket[0] > window_seconds:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now)
            if len(self._hits) > 50_000:  # bound memory under key-spraying
                for stale in [k for k, v in self._hits.items() if not v][:10_000]:
                    self._hits.pop(stale, None)
            return True

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)


class DatabaseRateLimiter:
    """Fixed-window limiter shared by every instance through PostgreSQL (``rate_limit_buckets``).

    Each hit is an atomic ``INSERT ... ON CONFLICT DO UPDATE SET hits = hits + 1
    RETURNING hits`` in its OWN short transaction, so counts survive the request
    transaction rolling back (e.g. a failed login). Keys are stored as SHA-256
    digests because they can contain email addresses or IP addresses.
    Fixed windows allow up to 2x the limit across a window boundary; this is the
    documented trade-off versus a sliding log.
    """
    backend = "database"

    def __init__(self, sessions) -> None:
        self._sessions = sessions
        self._calls = 0

    def hit(self, key: str, limit: int, window_seconds: float) -> bool:
        from sqlalchemy import delete, func
        from ..db.tracking import RateLimitBucket
        window = max(1, int(window_seconds))
        now = int(time.time())
        start = now - now % window
        digest = hashlib.sha256(key.encode()).hexdigest()
        with self._sessions.begin() as db:
            dialect = db.get_bind().dialect.name
            if dialect == "postgresql":
                from sqlalchemy.dialects.postgresql import insert
            else:
                from sqlalchemy.dialects.sqlite import insert
            stmt = insert(RateLimitBucket).values(key_hash=digest, window_start=start, hits=1,
                                                  expires_at=start + window)
            stmt = stmt.on_conflict_do_update(index_elements=["key_hash", "window_start"],
                                              set_={"hits": RateLimitBucket.hits + 1}).returning(RateLimitBucket.hits)
            hits = int(db.execute(stmt).scalar_one())
            self._calls += 1
            if self._calls % 500 == 0:
                db.execute(delete(RateLimitBucket).where(RateLimitBucket.expires_at < now))
        return hits <= limit

    def reset(self, key: str) -> None:
        from sqlalchemy import delete
        from ..db.tracking import RateLimitBucket
        with self._sessions.begin() as db:
            db.execute(delete(RateLimitBucket).where(
                RateLimitBucket.key_hash == hashlib.sha256(key.encode()).hexdigest()))
