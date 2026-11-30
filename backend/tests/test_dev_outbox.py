"""SMTP-free development email: the opt-in local outbox, honest delivery reporting,
and one-time invitation tokens never returned when a mail transport exists."""
from __future__ import annotations

import logging
import re
import uuid
from email import message_from_bytes, policy

import pytest

from api_support import ApiUser
from app.core.settings import AppSettings
from app.services.email import (CapturingMailer, DevOutboxMailer, OutboundEmail, UnconfiguredMailer, build_mailer,
                                delivery_result, email_status)

PASSWORD = "correct horse battery 9"


def _app(database_url, mailer):
    from app.main import create_app
    return create_app(settings=AppSettings(environment="test", database_url=database_url), mailer=mailer)


def _owner(app, org="Outbox Org"):
    user = ApiUser(app)
    user.register(email=f"owner-{uuid.uuid4().hex[:8]}@example.test", password=PASSWORD,
                  organization_name=f"{org} {uuid.uuid4().hex[:6]}")
    return user


def _token_from(outbox_dir, to):
    for path in sorted(outbox_dir.glob("*.eml"), reverse=True):
        msg = message_from_bytes(path.read_bytes(), policy=policy.default)
        if msg["To"] == to:
            assert msg["X-Mini-Courier"] == "development outbox - not delivered"
            return re.search(r"token=([A-Za-z0-9_\-]+)", msg.get_content()).group(1)
    raise AssertionError(f"no outbox message for {to}")


def test_outbox_mailer_writes_local_files_and_reports_dev_outbox(tmp_path):
    mailer = DevOutboxMailer(tmp_path / "outbox")
    assert mailer.deliver(OutboundEmail(to="a@example.test", subject="Hello", body="Open: x?token=abc"))
    [eml] = list((tmp_path / "outbox").glob("*.eml"))
    msg = message_from_bytes(eml.read_bytes(), policy=policy.default)
    assert (msg["To"], msg["Subject"]) == ("a@example.test", "Hello") and "token=abc" in msg.get_content() and b"token=abc" in eml.read_bytes()
    assert email_status(mailer) == "dev_outbox" and delivery_result(mailer, True) == "dev_outbox"
    assert delivery_result(mailer, False) == "failed"
    assert email_status(UnconfiguredMailer()) == "not_configured" == delivery_result(UnconfiguredMailer(), False)
    assert email_status(CapturingMailer()) == "configured" and delivery_result(CapturingMailer(), True) == "sent"


def test_build_mailer_prefers_smtp_then_outbox(tmp_path):
    from app.core.settings import SmtpSettings
    assert isinstance(build_mailer(None), UnconfiguredMailer)
    assert isinstance(build_mailer(None, dev_outbox_dir=str(tmp_path)), DevOutboxMailer)
    assert build_mailer(SmtpSettings(host="127.0.0.1", port=25), dev_outbox_dir=str(tmp_path)).delivery_label == "sent"


@pytest.mark.parametrize("environment", ["test", "preview", "production"])
def test_outbox_is_refused_outside_development(monkeypatch, tmp_path, environment):
    monkeypatch.setenv("APP_ENV", environment)
    monkeypatch.setenv("COURIER_DEV_OUTBOX_DIR", str(tmp_path))
    monkeypatch.setenv("COURIER_AUTH_SECRET", "s" * 48)
    with pytest.raises(ValueError, match="COURIER_DEV_OUTBOX_DIR is only allowed when APP_ENV=development"):
        AppSettings.from_env()


def test_outbox_is_accepted_in_development(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("COURIER_DEV_OUTBOX_DIR", str(tmp_path))
    assert AppSettings.from_env().dev_outbox_dir == str(tmp_path)


def test_outbox_invitation_and_password_reset_flows_without_smtp(database_url, tmp_path, caplog):
    outbox = tmp_path / "outbox"
    app = _app(database_url, DevOutboxMailer(outbox))
    try:
        caplog.set_level(logging.DEBUG)
        owner = _owner(app)
        assert owner.me["email_delivery"] == "dev_outbox"
        invitee = ApiUser(app)
        invitee.register(email=f"invitee-{uuid.uuid4().hex[:8]}@example.test", password=PASSWORD)
        r = owner.post(f"{owner.org}/invitations", {"email": invitee.email, "role": "viewer"})
        assert r.status_code == 201 and r.json()["email_delivery"] == "dev_outbox"
        assert "accept_path" not in r.json() and "token" not in str(r.json()).lower()
        token = _token_from(outbox, invitee.email)
        assert invitee.post("/api/v1/invitations/accept", {"token": token}).status_code == 200

        forgot = ApiUser(app).post("/api/v1/auth/password/forgot", {"email": invitee.email})
        assert forgot.status_code == 202 and forgot.json()["email_delivery"] == "dev_outbox"
        reset = _token_from(outbox, invitee.email)
        new_password = "another horse battery 10"
        done = ApiUser(app).post("/api/v1/auth/password/reset", {"token": reset, "new_password": new_password})
        assert done.status_code == 200, done.text
        assert ApiUser(app).login(invitee.email, new_password).status_code == 200
        logged = "\n".join(r.getMessage() for r in caplog.records)
        assert token not in logged and reset not in logged          # one-time tokens never reach logs
    finally:
        app.state.database_engine.dispose()


def test_unconfigured_server_returns_the_one_time_link_and_says_not_configured(database_url):
    app = _app(database_url, UnconfiguredMailer())
    try:
        owner = _owner(app, "No Mail Org")
        r = owner.post(f"{owner.org}/invitations", {"email": "someone@example.test", "role": "viewer"})
        assert r.status_code == 201 and r.json()["email_delivery"] == "not_configured"
        assert r.json()["accept_path"].startswith("/#/accept-invite?token=")
    finally:
        app.state.database_engine.dispose()


def test_failed_smtp_delivery_is_reported_and_does_not_leak_the_token(database_url):
    class FailingMailer:
        configured, delivery_label = True, "sent"

        def deliver(self, message):
            return False

    app = _app(database_url, FailingMailer())
    try:
        owner = _owner(app, "Failing Mail Org")
        r = owner.post(f"{owner.org}/invitations", {"email": "someone@example.test", "role": "viewer"})
        assert r.status_code == 201 and r.json()["email_delivery"] == "failed" and "accept_path" not in r.json()
    finally:
        app.state.database_engine.dispose()
