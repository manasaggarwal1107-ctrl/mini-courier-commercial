"""Starlette application: JSON API plus the pre-built React frontend.

Run with:  uvicorn app.main:app --port 8000     (from the ``backend`` folder)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import statistics
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional, Type, TypeVar

from pydantic import BaseModel, ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import config
from .api.framework import MAX_BODY_BYTES, Ctx, Services, _check_origin, authenticate, resolve_tenant
from .core.observability import RequestContextMiddleware, configure_logging
from .api.routes import build_routes
from .core.permissions import Permission
from .core.security import DatabaseRateLimiter, PasswordService, RateLimiter, TokenService
from .core.storage import build_storage
from .core.settings import AppSettings
from .db.engine import build_engine, build_session_factory, verify_database
from .db.tenancy import runtime_role_report
from .algorithms.errors import AlgorithmError
from .algorithms.graph import dijkstra
from .errors import (ApiError, algorithm_handler, api_error_handler, unexpected_handler,
                     validation_handler)
from .models import (BenchmarkRequest, DatasetRequest, ImportRequest, LearnGraphRequest,
                     LearnKnapsackRequest, LearnSortRequest, Location, OptimiseRequest, Parcel, ParcelPageQuery,
                     ParcelDraft, PathRequest, Road, RoadRef, SettingsPatch)
from .services import benchmark, datasets, exports, learning, pipeline, report
from .services.email import build_mailer
from .services.store import Store
from .repositories.planning import PlanningRepository
from .services.planner import PlannerService

M = TypeVar("M", bound=BaseModel)
log = logging.getLogger("courier")
ORG_HEADER = "x-organization-id"

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(self), payment=(), usb=(), interest-cohort=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Permitted-Cross-Domain-Policies": "none",
    "Content-Security-Policy": ("default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
                                "script-src 'self'; connect-src 'self'; worker-src 'self'; manifest-src 'self'; "
                                "object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"),
}


async def safe_json(request: Request) -> Any:
    """Decode a JSON body; malformed or hostile (deeply nested) input is a 400, never a 500."""
    try:
        return await request.json()
    except (ValueError, RecursionError):
        raise ApiError(400, "invalid_json", "Request body must be valid JSON") from None


async def body(request: Request, model: Type[M]) -> M:
    """Parse and validate a JSON body (invalid JSON -> 400, bad fields -> 422)."""
    return model.model_validate(await safe_json(request))


def ok(data: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status)


def download(content: str | bytes, filename: str, media: str) -> Response:
    return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


class BodyLimitMiddleware:
    """Uniform request-body cap for every /api route, including the legacy planner handlers.

    Rejects by Content-Length up front and, for chunked bodies, while streaming.
    """

    def __init__(self, app: Any, limit: int = MAX_BODY_BYTES) -> None:
        self.app, self.limit = app, limit

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or not scope.get("path", "").startswith("/api/"):
            await self.app(scope, receive, send)
            return
        for key, value in scope.get("headers", []):
            if key.lower() == b"content-length":
                try:
                    too_big = int(value) > self.limit
                except ValueError:
                    too_big = True
                if too_big:
                    await _send_error(send, 413, "payload_too_large", "Request body is too large")
                    return
        seen = 0

        async def limited_receive() -> Any:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.limit:
                    raise ApiError(413, "payload_too_large", "Request body is too large")
            return message

        await self.app(scope, limited_receive, send)


async def _send_error(send: Any, status: int, code: str, message: str) -> None:
    payload = json.dumps({"error": {"code": code, "message": message, "details": None}}).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode())]})
    await send({"type": "http.response.body", "body": payload})


class SecurityHeadersMiddleware:
    """Pure ASGI middleware adding browser security headers to every HTTP response."""

    def __init__(self, app: Any, hsts: bool = False) -> None:
        self.app, self.hsts = app, hsts

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        is_api = path.startswith("/api/")

        async def send_wrapper(message: Any) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                extra = dict(SECURITY_HEADERS)
                if self.hsts:
                    extra["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
                if is_api:
                    extra["Cache-Control"] = "no-store"
                elif path.startswith("/assets/chunks/"):
                    extra["Cache-Control"] = "public, max-age=31536000, immutable"   # content-hashed names
                elif path in {"/sw.js", "/", "/index.html"}:
                    extra["Cache-Control"] = "no-cache"
                for key, value in extra.items():
                    if key.lower().encode() not in present:
                        headers.append((key.lower().encode(), value.encode()))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)


def create_app(data_dir: Optional[Path] = None, frontend_dist: Optional[Path] = None,
               settings: Optional[AppSettings] = None, mailer: Any = None) -> Starlette:
    """Build an app without connecting or mutating storage during module import.

    ``data_dir`` is a temporary compatibility adapter retained for the legacy
    algorithm/API regression suite: a single unauthenticated JSON workspace that
    is never reachable from the normal (PostgreSQL) application. Normal
    development/preview/production apps require PostgreSQL, authentication and
    an organization membership for every planner request.
    """
    app_settings = settings or AppSettings.from_env()
    engine = None
    config_error = None
    legacy_store: Optional[Store] = None
    services: Optional[Services] = None
    if data_dir is not None:
        legacy_store = Store(Path(data_dir) / "state.json")
    elif app_settings.database_url:
        try:
            engine = build_engine(app_settings.database_url, app_settings.environment)
            sessions = build_session_factory(engine)
            backend = app_settings.rate_limit_backend or ("memory" if app_settings.environment == "test" else "database")
            if backend not in {"memory", "database"}:
                raise ValueError("COURIER_RATE_LIMIT_BACKEND must be memory or database")
            services = Services(settings=app_settings, sessions=sessions,
                                passwords=PasswordService(fast=app_settings.fast_password_hashing),
                                tokens=TokenService(app_settings.auth_secret, app_settings.access_token_minutes,
                                                    app_settings.auth_previous_secrets),
                                limiter=DatabaseRateLimiter(sessions) if backend == "database" else RateLimiter(),
                                mailer=mailer or build_mailer(app_settings.smtp, dev_outbox_dir=app_settings.dev_outbox_dir),
                                storage=build_storage(app_settings.environment, app_settings.object_storage,
                                                      app_settings.object_storage_dir))
        except ValueError as exc:
            config_error = str(exc)

    def services_ref() -> Services:
        if services is None:
            raise ApiError(503, "database_not_configured", "The database is not configured")
        return services

    @asynccontextmanager
    async def lifespan(application: Starlette):
        try:
            if app_settings.environment in {"production", "preview"}:
                problems = app_settings.production_problems()
                if problems and app_settings.environment == "production":
                    raise RuntimeError("Production configuration incomplete: " + "; ".join(problems))
                for problem in problems:
                    log.warning("Preview configuration gap: %s", problem)
            if data_dir is None:
                if config_error:
                    raise RuntimeError(f"Invalid database configuration: {config_error}")
                if engine is None:
                    raise RuntimeError("COURIER_DATABASE_URL is required; configure the local PostgreSQL database")
                try:
                    await run_in_threadpool(verify_database, engine)
                except Exception as exc:
                    raise RuntimeError("Database connectivity/schema check failed; verify COURIER_DATABASE_URL and that migrations were applied") from exc
                report = await run_in_threadpool(runtime_role_report, engine)
                application.state.rls_report = report
                if report is not None and not report.enforced:
                    message = ("Row-level security is NOT enforced for the runtime database role (superuser, "
                               "BYPASSRLS or table owner). Connect the app as the least-privilege role "
                               "provisioned by scripts/db_roles.py.")
                    if app_settings.environment in {"preview", "production"}:
                        raise RuntimeError(message)
                    log.warning(message)
            yield
        finally:
            if engine is not None:
                await run_in_threadpool(engine.dispose)

    # ------------------------------------------------------- tenant planner
    def _resolve_planner(request: Request, manage: bool, raw_headers: dict[str, str],
                         cookies: dict[str, str]) -> PlannerService:
        svc = services_ref()
        with svc.sessions.begin() as db:
            ctx = Ctx(services=svc, db=db, method=request.method, path_params={}, query={}, raw_body=None,
                      headers=raw_headers, cookies=cookies,
                      ip=request.client.host if request.client else "unknown", user_agent=None)
            authenticate(ctx, required=True)
            org_ref = raw_headers.get(ORG_HEADER)
            if not org_ref:
                raise ApiError(400, "organization_required", "Select an organization (X-Organization-Id header)")
            resolve_tenant(ctx, org_ref)
            ctx.require(Permission.PLANNING_MANAGE if manage else Permission.PLANNING_VIEW)
            org_id = ctx.org_id
        return PlannerService(PlanningRepository(svc.sessions, org_id))

    async def planner(request: Request, manage: Optional[bool] = None) -> Any:
        """Return the caller's organization-scoped planner (or the legacy test store)."""
        if legacy_store is not None:
            return legacy_store
        manage = request.method != "GET" if manage is None else manage
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            _check_origin(request, services_ref().settings)
        headers = {k.lower(): v for k, v in request.headers.items()}
        return await run_in_threadpool(_resolve_planner, request, manage, headers, dict(request.cookies))

    def signature_for(parcels: list[dict], graph: dict, settings_data: dict) -> str:
        blob = json.dumps([parcels, graph, settings_data], sort_keys=True)
        return hashlib.sha1(blob.encode()).hexdigest()

    def signature(store: Any) -> str:
        state = store.state
        return signature_for(state["parcels"], state["graph"], state["settings"])

    def optimise(store: Any, capacity: Optional[int] = None, depot: Optional[str] = None, sorter: str = "merge",
                 persist: bool = True) -> dict:
        try:
            if isinstance(store, PlannerService):
                parcels, graph_data, settings_data = store.planning_snapshot()
            else:
                parcels, graph_data, settings_data = store.parcels(), store.graph_data(), store.settings()
            result = pipeline.run_pipeline(parcels, graph_data, settings_data,
                                           capacity=capacity, depot=depot, sorter=sorter)
        except ValueError as exc:
            if isinstance(exc, AlgorithmError):
                raise
            raise ApiError(422, "invalid_input", str(exc)) from None
        if persist:
            result["signature"] = signature_for(parcels, graph_data, settings_data)
            store.set_result("last_result", result)
        return result

    def latest_result(store: Any) -> dict:
        res = store.get_result("last_result")
        return res if res else optimise(store)

    # ------------------------------------------------------------- state
    async def get_state(request: Request) -> Response:
        store = await planner(request)
        return ok({"parcels": store.parcels(), "graph": store.graph_data(), "settings": store.settings()})

    async def get_result(request: Request) -> Response:
        store = await planner(request)
        res = store.get_result("last_result")
        if res:
            res["stale"] = res.get("signature") != signature(store)
        return ok({"result": res})

    async def reset(request: Request) -> Response:
        store = await planner(request)
        store.reset_to_sample()
        return ok({"ok": True})

    async def dashboard(request: Request) -> Response:
        store = await planner(request)
        parcels, res, bench = store.parcels(), store.get_result("last_result"), store.get_result("last_benchmark")
        prio = {str(k): 0 for k in range(1, 6)}
        for p in parcels:
            prio[str(p["priority"])] += 1
        edges = [0, 5, 10, 15, 20, 25, 30]
        weight_bins = [{"label": f"{lo + 1}-{hi}", "count": sum(1 for p in parcels if lo < p["weight"] <= hi)}
                       for lo, hi in zip(edges, edges[1:])]
        weight_bins.append({"label": f">{edges[-1]}", "count": sum(1 for p in parcels if p["weight"] > edges[-1])})
        graph_state = store.state["graph"]
        return ok({
            "total_parcels": len(parcels),
            "pending_parcels": sum(1 for p in parcels if p["status"] == "pending"),
            "locations": len(graph_state["locations"]),
            "roads": len(graph_state["roads"]),
            "priority_distribution": [{"priority": k, "count": v} for k, v in prio.items()],
            "weight_distribution": weight_bins,
            "result": None if not res else {
                "status": res["status"], "ran_at": res["ran_at"], "stale": res.get("signature") != signature(store),
                "selected": len(res["selected"]), "utilisation": res["utilisation"], "capacity": res["capacity"],
                "used_weight": res["used_weight"], "total_value": res["total_value"],
                "route_distance": res["route"]["total_distance"], "timings_ms": res["timings_ms"],
                "deliveries": res["route"]["deliveries"], "on_time": res["route"]["on_time"],
                "late": res["route"]["late"], "warnings": res["warnings"]},
            "benchmark": None if not bench else {"generated_at": bench["generated_at"], "rows": bench["rows"]},
        })

    # ----------------------------------------------------------- parcels
    async def list_parcels(request: Request) -> Response:
        store = await planner(request)
        return ok({"parcels": store.parcels()})

    async def list_parcels_page(request: Request) -> Response:
        store = await planner(request)
        query = ParcelPageQuery.model_validate(dict(request.query_params))
        if isinstance(store, PlannerService):
            parcels, total = store.list_parcels_page(limit=query.limit, offset=query.offset, status=query.status)
        else:
            all_parcels = store.parcels()
            filtered = [p for p in all_parcels if query.status is None or p["status"] == query.status]
            total = len(filtered)
            parcels = filtered[query.offset:query.offset + query.limit]
        return ok({"parcels": parcels, "pagination": {"limit": query.limit, "offset": query.offset, "total": total}})

    async def create_parcel(request: Request) -> Response:
        store = await planner(request)
        return ok(store.add_parcel(await body(request, ParcelDraft)), 201)

    async def edit_parcel(request: Request) -> Response:
        store = await planner(request)
        raw = await safe_json(request)
        if isinstance(raw, dict):
            raw = {**raw, "id": request.path_params["pid"]}      # the ID in the URL is authoritative
        return ok(store.update_parcel(request.path_params["pid"], Parcel.model_validate(raw)))

    async def remove_parcel(request: Request) -> Response:
        store = await planner(request)
        store.delete_parcel(request.path_params["pid"])
        return ok({"ok": True})

    async def import_parcels(request: Request) -> Response:
        store = await planner(request)
        req = await body(request, ImportRequest)
        replace = req.mode == "replace"
        valid, errors = exports.parse_import(req.format, req.content, store.parcels(),
                                             store.location_names(), replace)
        if valid or replace:
            store.replace_parcels(valid if replace else store.parcels() + valid)
        return ok({"added": len(valid), "errors": errors, "total": len(store.parcels())})

    async def load_dataset(request: Request) -> Response:
        store = await planner(request)
        req = await body(request, DatasetRequest)
        dests = [l["name"] for l in store.graph_data()["locations"] if l["name"] != store.settings()["depot"]]
        store.replace_parcels(datasets.generate_parcels(req.size, dests, req.seed))
        return ok({"generated": req.size, "seed": req.seed})

    # ---------------------------------------------------------- settings
    async def get_settings(request: Request) -> Response:
        store = await planner(request)
        return ok(store.settings())

    async def put_settings(request: Request) -> Response:
        store = await planner(request)
        patch = await body(request, SettingsPatch)
        data = patch.model_dump()
        if data.get("dispatch_time"):
            from .models import normalise_deadline
            try:
                data["dispatch_time"] = normalise_deadline(data["dispatch_time"])
            except ValueError as exc:
                raise ApiError(422, "validation_error", str(exc), [{"field": "dispatch_time", "message": str(exc)}])
        return ok(store.update_settings(data))

    # ------------------------------------------------------------- graph
    async def get_graph(request: Request) -> Response:
        store = await planner(request)
        g = store.graph()
        return ok({**store.graph_data(), "adjacency": {n: [{"to": d, "weight": w} for d, w in g.neighbours(n)]
                                                       for n in g.nodes()}})

    async def add_location(request: Request) -> Response:
        store = await planner(request)
        store.add_location(await body(request, Location))
        return ok({"ok": True}, 201)

    async def del_location(request: Request) -> Response:
        store = await planner(request)
        return ok({"ok": True, "affected_parcels": store.remove_location(request.path_params["name"])})

    async def add_road(request: Request) -> Response:
        store = await planner(request)
        store.add_road(await body(request, Road))
        return ok({"ok": True}, 201)

    async def del_road(request: Request) -> Response:
        store = await planner(request)
        ref = await body(request, RoadRef)
        store.remove_road(ref.a, ref.b)
        return ok({"ok": True})

    async def path(request: Request) -> Response:
        store = await planner(request, manage=False)
        req = await body(request, PathRequest)
        g = store.graph()
        res = dijkstra(g, req.source, target=req.target)
        nodes = res.path_to(req.target)
        if nodes is None:
            return ok({"reachable": False, "path": [], "distance": None,
                       "message": f"No road path exists from '{req.source}' to '{req.target}'."})
        hops = [{"from": a, "to": b, "distance": next(w for d, w in g.neighbours(a) if d == b)}
                for a, b in zip(nodes, nodes[1:])]
        return ok({"reachable": True, "path": nodes, "distance": round(res.dist[req.target], 3), "hops": hops})

    # -------------------------------------------------------- algorithms
    async def sort_endpoint(request: Request) -> Response:
        store = await planner(request, manage=False)
        raw = await safe_json(request) if (await request.body()) else {}
        sorter = raw.get("sorter", "merge") if isinstance(raw, dict) else "merge"
        active = [p for p in store.parcels() if p["status"] == "pending"]
        stats: dict = {}
        samples = []
        for _ in range(5):                       # repeated measurement; the median is reported
            t0 = time.perf_counter()
            ordered = pipeline.sort_parcels(active, sorter, stats={"comparisons": 0})
            samples.append((time.perf_counter() - t0) * 1000)
        pipeline.sort_parcels(active, sorter, stats=stats)
        trace: list = []
        pipeline.sort_parcels(active[:8], sorter, trace=trace)
        return ok({"sorter": sorter, "original": active, "sorted": ordered, "n": len(active),
                   "time_ms": round(statistics.median(samples), 4), "repeats": 5,
                   "comparisons": stats["comparisons"],
                   "trace": trace, "trace_parcels": [p["id"] for p in active[:8]],
                   "complexity": {"time": "O(n log n) best / average / worst", "space": "O(n)"}})

    async def knapsack_endpoint(request: Request) -> Response:
        store = await planner(request, manage=False)
        raw = await safe_json(request) if (await request.body()) else {}
        req = OptimiseRequest.model_validate(raw)
        return ok(await run_in_threadpool(optimise, store, req.capacity, req.depot, req.sorter, False))

    async def optimise_endpoint(request: Request) -> Response:
        store = await planner(request)
        raw = await safe_json(request) if (await request.body()) else {}
        req = OptimiseRequest.model_validate(raw)
        if req.capacity is not None:
            store.update_settings({"capacity": req.capacity})
        if req.depot is not None:
            store.update_settings({"depot": req.depot})
        return ok(await run_in_threadpool(optimise, store, None, None, req.sorter, True))

    # --------------------------------------------------------- benchmark
    async def run_bench(request: Request) -> Response:
        store = await planner(request)
        req = await body(request, BenchmarkRequest)
        result = await run_in_threadpool(benchmark.run_benchmark, req.sizes, req.repeats, req.seed)
        store.set_result("last_benchmark", result)
        return ok(result)

    async def latest_bench(request: Request) -> Response:
        store = await planner(request)
        return ok({"benchmark": store.get_result("last_benchmark")})

    # ---------------------------------------------------------- learning
    # Stateless teaching demos: no tenant data is read or written.
    async def learn_content(_: Request) -> Response:
        return ok({"algorithms": learning.content()})

    async def learn_sort(request: Request) -> Response:
        return ok(learning.demo_merge_sort((await body(request, LearnSortRequest)).values))

    async def learn_knapsack(request: Request) -> Response:
        r = await body(request, LearnKnapsackRequest)
        return ok(learning.demo_knapsack(r.weights, r.values, r.capacity))

    async def learn_dijkstra(request: Request) -> Response:
        r = await body(request, LearnGraphRequest)
        return ok(learning.demo_dijkstra(r.source, r.target))

    async def learn_nn(request: Request) -> Response:
        r = await body(request, LearnGraphRequest)
        return ok(learning.demo_nn(r.source, r.stops))

    # ----------------------------------------------------------- exports
    async def export(request: Request) -> Response:
        store = await planner(request)
        kind = request.path_params["kind"]
        csv_t, json_t = "text/csv; charset=utf-8", "application/json"
        if kind == "parcels.csv":
            return download(exports.parcels_csv(store.parcels()), kind, csv_t)
        if kind == "parcels.json":
            return download(exports.parcels_json(store.parcels()), kind, json_t)
        if kind in ("packing-plan.csv", "route.csv", "summary.csv", "report.pdf"):
            res = await run_in_threadpool(latest_result, store)
            if kind == "packing-plan.csv":
                return download(exports.packing_plan_csv(res), kind, csv_t)
            if kind == "route.csv":
                return download(exports.route_csv(res), kind, csv_t)
            if kind == "summary.csv":
                return download(exports.summary_csv(res), kind, csv_t)
            pdf = await run_in_threadpool(report.build_report, res, store.graph_data(), store.get_result("last_benchmark"))
            return download(pdf, "mini-courier-report.pdf", "application/pdf")
        if kind == "benchmark.csv":
            bench = store.get_result("last_benchmark")
            if not bench:
                raise ApiError(404, "no_benchmark", "Run the benchmark first; there are no measurements to export yet.")
            return download(exports.benchmark_csv(bench), kind, csv_t)
        raise ApiError(404, "unknown_export", f"Unknown export '{kind}'")

    async def api_not_found(request: Request) -> Response:
        raise ApiError(404, "not_found", f"No API endpoint at {request.url.path}")

    async def live(_: Request) -> Response:
        return ok({"status": "live"})

    async def ready(_: Request) -> Response:
        if engine is None:
            return ok({"status": "not_ready", "database": "not_configured"}, 503)
        try:
            await run_in_threadpool(verify_database, engine)
        except Exception:
            return ok({"status": "not_ready", "database": "unavailable"}, 503)
        return ok({"status": "ready", "database": "available"})

    routes = [
        Route("/api/state", get_state), Route("/api/result", get_result), Route("/api/dashboard", dashboard),
        Route("/api/reset", reset, methods=["POST"]),
        Route("/api/parcels", list_parcels, methods=["GET"]), Route("/api/parcels", create_parcel, methods=["POST"]),
        Route("/api/parcels/import", import_parcels, methods=["POST"]),
        Route("/api/parcels/{pid}", edit_parcel, methods=["PUT"]),
        Route("/api/parcels/{pid}", remove_parcel, methods=["DELETE"]),
        Route("/api/datasets/load", load_dataset, methods=["POST"]),
        Route("/api/settings", get_settings, methods=["GET"]), Route("/api/settings", put_settings, methods=["PUT"]),
        Route("/api/graph", get_graph, methods=["GET"]),
        Route("/api/graph/locations", add_location, methods=["POST"]),
        Route("/api/graph/locations/{name}", del_location, methods=["DELETE"]),
        Route("/api/graph/roads", add_road, methods=["POST"]),
        Route("/api/graph/roads", del_road, methods=["DELETE"]),
        Route("/api/graph/shortest-path", path, methods=["POST"]),
        Route("/api/sort", sort_endpoint, methods=["POST"]),
        Route("/api/knapsack", knapsack_endpoint, methods=["POST"]),
        Route("/api/optimise", optimise_endpoint, methods=["POST"]),
        Route("/api/benchmark/run", run_bench, methods=["POST"]),
        Route("/api/benchmark/latest", latest_bench, methods=["GET"]),
        Route("/api/learn/content", learn_content), Route("/api/learn/merge-sort", learn_sort, methods=["POST"]),
        Route("/api/learn/knapsack", learn_knapsack, methods=["POST"]),
        Route("/api/learn/dijkstra", learn_dijkstra, methods=["POST"]),
        Route("/api/learn/nearest-neighbour", learn_nn, methods=["POST"]),
        Route("/api/export/{kind}", export),
        Route("/api/{rest:path}", api_not_found, methods=["GET", "POST", "PUT", "PATCH", "DELETE"]),
    ]
    # Keep every existing route working while exposing an equivalent /api/v1
    # contract. Both prefixes share handlers; in database mode both require
    # authentication plus the X-Organization-Id of an active membership.
    api_routes = routes[:-1]
    versioned_routes = [Route("/api/v1/health/live", live), Route("/api/v1/health/ready", ready),
                        Route("/api/v1/parcels/page", list_parcels_page)]
    if legacy_store is None:
        versioned_routes += build_routes(services_ref)
    for route in api_routes:
        path_v1 = route.path.replace("/api/", "/api/v1/", 1)
        versioned_routes.append(Route(path_v1, route.endpoint, methods=route.methods))
    versioned_routes.append(Route("/api/v1/{rest:path}", api_not_found, methods=["GET", "POST", "PUT", "PATCH", "DELETE"]))
    routes = versioned_routes + routes
    dist = Path(frontend_dist) if frontend_dist else config.FRONTEND_DIST
    if (dist / "index.html").exists():
        routes.append(Mount("/", StaticFiles(directory=dist, html=True), name="ui"))
    else:
        async def no_ui(_: Request) -> Response:
            return PlainTextResponse("Frontend build not found. Run scripts\\build-frontend.ps1 (needs Node.js) "
                                     "or use the API under /api.", status_code=200)
        routes.append(Route("/", no_ui))

    app = Starlette(routes=routes, exception_handlers={
        ApiError: api_error_handler, ValidationError: validation_handler,
        AlgorithmError: algorithm_handler, Exception: unexpected_handler}, lifespan=lifespan)
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    app.add_middleware(SecurityHeadersMiddleware, hsts=app_settings.secure_cookies)
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(RequestContextMiddleware)     # outermost: every response carries X-Request-ID
    if app_settings.environment != "test" and os.getenv("COURIER_LOG_FORMAT", "json") == "json":
        configure_logging(os.getenv("COURIER_LOG_LEVEL", "INFO"))

    app.state.store = legacy_store
    app.state.services = services
    app.state.database_engine = engine
    app.state.settings = app_settings
    return app


app = create_app()
