"""Structured logging, request correlation and in-process metrics (Phase 12).

* Every HTTP request gets a request id (a valid inbound ``X-Request-ID`` is kept as
  the correlation id, otherwise one is generated) returned in ``X-Request-ID``.
* One JSON access line per request: method, path, status, duration, request id,
  and - once the pipeline resolved them - organization and actor ids. Query
  strings are never logged (they may carry tokens).
* :class:`RedactingJsonFormatter` drops/obscures secrets: keys that look sensitive
  (password, token, secret, authorization, cookie, api_key, signature) and
  JWT/Bearer-looking substrings in messages are replaced by ``[REDACTED]``.
* :data:`METRICS` keeps low-cardinality counters (requests by status class,
  latency buckets) exposed to platform operators via ``/api/v1/health/metrics``;
  nothing is sent to any external provider.
"""
from __future__ import annotations

import contextvars
import json
import logging
import re
import threading
import time
import uuid
from typing import Any

_REQUEST: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("courier_request", default=None)
_VALID_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
_SENSITIVE_KEY = re.compile(r"pass(word)?|token|secret|authori[sz]ation|cookie|api[_-]?key|signature|credential",
                            re.IGNORECASE)
_SECRET_VALUE = re.compile(r"(eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})|(Bearer\s+\S+)|"
                           r"(mck_[A-Za-z0-9_-]{16,})|(whsec_[A-Za-z0-9_-]{16,})", re.IGNORECASE)
_STANDARD = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime"}


def request_context() -> dict[str, Any] | None:
    return _REQUEST.get()


def annotate(**fields: Any) -> None:
    """Attach safe identifiers (organization_id, actor_user_id, operation) to the current request log."""
    ctx = _REQUEST.get()
    if ctx is not None:
        ctx.update({k: str(v) for k, v in fields.items() if v is not None})


def redact(value: Any, key: str = "") -> Any:
    if key and _SENSITIVE_KEY.search(key):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {k: redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return _SECRET_VALUE.sub("[REDACTED]", value)
    return value


class RedactingJsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) +
                               f".{int(record.msecs):03d}Z", "level": record.levelname, "logger": record.name,
                               "msg": redact(record.getMessage())}
        ctx = _REQUEST.get()
        if ctx:
            for key in ("request_id", "correlation_id", "organization_id", "actor_user_id", "operation"):
                if ctx.get(key):
                    out.setdefault(key, ctx[key])
        for key, value in vars(record).items():
            if key not in _STANDARD and not key.startswith("_"):
                out[key] = redact(value, key)
        if record.exc_info:
            out["error_class"] = record.exc_info[0].__name__ if record.exc_info[0] else None
            out["exception"] = redact(self.formatException(record.exc_info))
        return json.dumps(out, default=str)


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    if any(isinstance(h.formatter, RedactingJsonFormatter) for h in root.handlers):
        return
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingJsonFormatter())
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    logging.getLogger("uvicorn.access").disabled = True   # replaced by the structured access line


class Metrics:
    BUCKETS_MS = (25, 100, 250, 1000, 5000)

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.requests = {"2xx": 0, "3xx": 0, "4xx": 0, "5xx": 0}
        self.latency = {f"le_{b}ms": 0 for b in self.BUCKETS_MS} | {"gt_5000ms": 0}
        self.started = time.time()

    def observe(self, status: int, duration_ms: float) -> None:
        with self._lock:
            self.requests[f"{min(max(status // 100, 2), 5)}xx"] += 1
            for bucket in self.BUCKETS_MS:
                if duration_ms <= bucket:
                    self.latency[f"le_{bucket}ms"] += 1
                    break
            else:
                self.latency["gt_5000ms"] += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"uptime_s": int(time.time() - self.started), "requests": dict(self.requests),
                    "latency": dict(self.latency)}


METRICS = Metrics()
access_log = logging.getLogger("courier.access")


class RequestContextMiddleware:
    """Pure ASGI middleware: request id, correlation, timing, structured access log, metrics."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        inbound = headers.get("x-request-id", "")
        request_id = uuid.uuid4().hex
        ctx: dict[str, Any] = {"request_id": request_id,
                               "correlation_id": inbound if _VALID_ID.match(inbound) else request_id}
        token = _REQUEST.set(ctx)
        started = time.perf_counter()
        status_holder = {"status": 500}

        async def send_wrapper(message: Any) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                message = {**message, "headers": list(message.get("headers", [])) +
                           [(b"x-request-id", request_id.encode())]}
            await send(message)

        started_response = {"sent": False}

        async def tracking_send(message: Any) -> None:
            if message["type"] == "http.response.start":
                started_response["sent"] = True
            await send_wrapper(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception as exc:   # last resort: generic body, request id, no internals
            logging.getLogger("courier").error("Unhandled error", exc_info=exc,
                                               extra={"error_class": type(exc).__name__})
            if started_response["sent"]:
                raise
            body = json.dumps({"error": {"code": "internal_error",
                                         "message": "Unexpected server error. Quote the request id to support.",
                                         "details": {"request_id": request_id}}}).encode()
            await send_wrapper({"type": "http.response.start", "status": 500,
                                "headers": [(b"content-type", b"application/json"),
                                            (b"content-length", str(len(body)).encode())]})
            await send_wrapper({"type": "http.response.body", "body": body})
        finally:
            duration = (time.perf_counter() - started) * 1000
            path = scope.get("path", "")
            if path.startswith("/api/"):
                METRICS.observe(status_holder["status"], duration)
                access_log.info("request", extra={"method": scope.get("method"), "path": path[:200],
                                                  "status": status_holder["status"],
                                                  "duration_ms": round(duration, 1),
                                                  "result": "error" if status_holder["status"] >= 500 else "ok"})
            _REQUEST.reset(token)
