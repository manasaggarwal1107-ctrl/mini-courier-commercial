"""Environment configuration. Secret values are never included in repr/log output."""
from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass, field
from typing import Optional

log = logging.getLogger("courier.settings")

_ENVIRONMENTS = {"development", "test", "preview", "production"}


def _optional_bool(value: Optional[str]) -> Optional[bool]:
    if value is None or not value.strip():
        return None
    if value.strip().lower() in {"1", "true", "yes"}:
        return True
    if value.strip().lower() in {"0", "false", "no"}:
        return False
    raise ValueError(f"Expected true/false, got {value!r}")


@dataclass(frozen=True)
class SmtpSettings:
    host: str
    port: int
    username: Optional[str] = field(default=None, repr=False)
    password: Optional[str] = field(default=None, repr=False)
    sender: str = "no-reply@localhost"
    use_tls: bool = True


@dataclass(frozen=True, repr=False)
class AppSettings:
    environment: str
    database_url: Optional[str]
    # HMAC key for access tokens and CSRF binding. Production/preview must set
    # COURIER_AUTH_SECRET; development/test get an ephemeral per-process key.
    auth_secret: str = field(default_factory=lambda: secrets.token_urlsafe(48))
    auth_secret_ephemeral: bool = True
    # Verification-only keys during a signing-key rotation (COURIER_AUTH_SECRET_PREVIOUS, comma-separated).
    auth_previous_secrets: tuple[str, ...] = field(default=(), repr=False)
    access_token_minutes: int = 15
    session_days: int = 14
    public_base_url: Optional[str] = None
    smtp: Optional[SmtpSettings] = None
    dev_outbox_dir: Optional[str] = None          # development only: write emails to local .eml files
    rate_limit_backend: Optional[str] = None      # memory | database (default: memory in test, else database)
    object_storage: Optional[str] = None          # local_dev | none (default: local_dev in development/test)
    object_storage_dir: Optional[str] = None
    trusted_proxy_hops: int = 0                   # X-Forwarded-For hops appended by trusted proxies

    # Invitation acceptance (staff and portal) requires a verified email address.
    # Default: required in preview/production (COURIER_REQUIRE_VERIFIED_EMAIL=true|false overrides).
    require_verified_email: Optional[bool] = None
    # Browser tests register many accounts from one IP. Honoured ONLY when environment == "test".
    test_rate_limit_multiplier: int = 1

    @property
    def invitations_require_verified_email(self) -> bool:
        if self.require_verified_email is not None:
            return self.require_verified_email
        return self.environment in {"preview", "production"}

    @property
    def secure_cookies(self) -> bool:
        return self.environment in {"production", "preview"}

    @property
    def fast_password_hashing(self) -> bool:
        """Reduced Argon2 cost is only ever allowed for the isolated test environment."""
        return self.environment == "test"

    @classmethod
    def from_env(cls) -> "AppSettings":
        # A hosted deployment must never fall back to development semantics (non-Secure cookies,
        # ephemeral keys, no fail-closed production checks) just because APP_ENV was not set.
        # Vercel exposes VERCEL_ENV=production|preview on deployments (development under `vercel dev`).
        hosted = (os.getenv("VERCEL_ENV") or "").strip().lower()
        hosted = hosted if hosted in {"production", "preview"} else ""
        environment = (os.getenv("APP_ENV") or hosted or "development").strip().lower()
        if environment not in _ENVIRONMENTS:
            raise ValueError("APP_ENV must be development, test, preview, or production")
        if hosted and environment in {"development", "test"}:
            raise ValueError(f"APP_ENV={environment} is not allowed on a hosted {hosted} deployment (VERCEL_ENV)")
        # Deliberately do not fall back to the generic DATABASE_URL: that may be a
        # platform/production credential inherited by a local process.
        database_url = os.getenv("COURIER_DATABASE_URL") or None
        secret = os.getenv("COURIER_AUTH_SECRET") or ""
        ephemeral = False
        if not secret:
            if environment in {"production", "preview"}:
                raise ValueError("COURIER_AUTH_SECRET is required in preview/production")
            secret = secrets.token_urlsafe(48)
            ephemeral = True
            if environment == "development":
                log.warning("COURIER_AUTH_SECRET is not set; using an ephemeral key (sessions end on restart)")
        elif len(secret) < 32:
            raise ValueError("COURIER_AUTH_SECRET must be at least 32 characters")
        previous = tuple(p.strip() for p in (os.getenv("COURIER_AUTH_SECRET_PREVIOUS") or "").split(",") if p.strip())
        if any(len(p) < 32 for p in previous):
            raise ValueError("Every COURIER_AUTH_SECRET_PREVIOUS key must be at least 32 characters")
        smtp = None
        if os.getenv("COURIER_SMTP_HOST"):
            smtp = SmtpSettings(host=os.environ["COURIER_SMTP_HOST"], port=int(os.getenv("COURIER_SMTP_PORT", "587")),
                                username=os.getenv("COURIER_SMTP_USERNAME") or None,
                                password=os.getenv("COURIER_SMTP_PASSWORD") or None,
                                sender=os.getenv("COURIER_SMTP_SENDER", "no-reply@localhost"),
                                use_tls=os.getenv("COURIER_SMTP_TLS", "true").lower() != "false")
        dev_outbox = os.getenv("COURIER_DEV_OUTBOX_DIR") or None
        if dev_outbox and environment != "development":
            raise ValueError("COURIER_DEV_OUTBOX_DIR is only allowed when APP_ENV=development")
        return cls(environment=environment, database_url=database_url, auth_secret=secret, dev_outbox_dir=dev_outbox,
                   auth_secret_ephemeral=ephemeral, auth_previous_secrets=previous, public_base_url=os.getenv("COURIER_PUBLIC_BASE_URL") or None,
                   smtp=smtp, rate_limit_backend=os.getenv("COURIER_RATE_LIMIT_BACKEND") or None,
                   object_storage=os.getenv("COURIER_OBJECT_STORAGE") or None,
                   object_storage_dir=os.getenv("COURIER_OBJECT_STORAGE_DIR") or None,
                   trusted_proxy_hops=int(os.getenv("COURIER_TRUSTED_PROXY_HOPS", "0")),
                   require_verified_email=_optional_bool(os.getenv("COURIER_REQUIRE_VERIFIED_EMAIL")),
                   test_rate_limit_multiplier=max(1, int(os.getenv("COURIER_TEST_RATE_LIMIT_MULTIPLIER", "1")))
                   if environment == "test" else 1)

    def production_problems(self) -> list[str]:
        """Settings that MUST be present before serving production traffic (fail closed).

        Checked at startup when APP_ENV=production (preview reports them as warnings).
        Values are never included in the messages.
        """
        problems = []
        if self.auth_secret_ephemeral:
            problems.append("COURIER_AUTH_SECRET is not set")
        if not self.public_base_url or not self.public_base_url.startswith("https://"):
            problems.append("COURIER_PUBLIC_BASE_URL must be the https origin of the app")
        if len(os.getenv("COURIER_WEBHOOK_SIGNING_KEY", "")) < 32:
            problems.append("COURIER_WEBHOOK_SIGNING_KEY (>= 32 chars) is required so webhook secrets survive restarts")
        if self.smtp is None:
            problems.append("COURIER_SMTP_HOST is required (password reset, verification, invitations)")
        if self.object_storage not in {"s3"}:
            problems.append("COURIER_OBJECT_STORAGE=s3 (with bucket credentials) is required for proof-of-delivery files")
        if (self.rate_limit_backend or "database") != "database":
            problems.append("COURIER_RATE_LIMIT_BACKEND must be 'database' (shared across instances)")
        if self.test_rate_limit_multiplier != 1:
            problems.append("test-only rate limit multiplier must not be set")
        return problems

    def __repr__(self) -> str:
        return (f"AppSettings(environment={self.environment!r}, "
                f"database_url={'configured' if self.database_url else 'missing'}, "
                f"auth_secret={'ephemeral' if self.auth_secret_ephemeral else 'configured'}, "
                f"smtp={'configured' if self.smtp else 'not_configured'})")
