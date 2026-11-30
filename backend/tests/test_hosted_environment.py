"""A hosted (Vercel) deployment never silently runs with development semantics.

Regression for the 2026-11-29 finding: the Vercel project sets no APP_ENV, and APP_ENV used to
default to "development" - so adding only a database URL would have served production traffic
with non-Secure cookies, an ephemeral signing key and no fail-closed production checks.
"""
from __future__ import annotations

import pytest

from app.core.settings import AppSettings


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in ("APP_ENV", "VERCEL_ENV", "COURIER_AUTH_SECRET", "COURIER_DEV_OUTBOX_DIR"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("vercel_env", ["production", "preview"])
def test_hosted_deployment_without_app_env_uses_the_hosted_environment(monkeypatch, vercel_env):
    monkeypatch.setenv("VERCEL_ENV", vercel_env)
    monkeypatch.setenv("COURIER_AUTH_SECRET", "s" * 48)
    settings = AppSettings.from_env()
    assert settings.environment == vercel_env and settings.secure_cookies


def test_hosted_deployment_without_secrets_fails_closed(monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "production")
    with pytest.raises(ValueError, match="COURIER_AUTH_SECRET is required"):
        AppSettings.from_env()


@pytest.mark.parametrize("app_env", ["development", "test"])
@pytest.mark.parametrize("vercel_env", ["production", "preview"])
def test_development_or_test_is_refused_on_a_hosted_deployment(monkeypatch, app_env, vercel_env):
    monkeypatch.setenv("VERCEL_ENV", vercel_env)
    monkeypatch.setenv("APP_ENV", app_env)
    with pytest.raises(ValueError, match=f"APP_ENV={app_env} is not allowed on a hosted {vercel_env} deployment"):
        AppSettings.from_env()


def test_local_and_vercel_dev_keep_the_development_default(monkeypatch):
    assert AppSettings.from_env().environment == "development"
    monkeypatch.setenv("VERCEL_ENV", "development")          # `vercel dev` on a laptop
    assert AppSettings.from_env().environment == "development"


def test_explicit_app_env_still_wins_when_it_is_safe(monkeypatch):
    monkeypatch.setenv("VERCEL_ENV", "preview")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("COURIER_AUTH_SECRET", "s" * 48)
    assert AppSettings.from_env().environment == "production"
