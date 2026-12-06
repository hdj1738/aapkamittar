"""Read-only HTTP replay API.

There was no HTTP layer in the project before Phase 1: the dashboard reads
SQLite directly. Rather than add a web framework, this module uses the Python
standard library and exposes the same :class:`~orchestrator.replay.ReplayService`
that the CLI and the dashboard use. Every route is read-only.

Security properties:

* binds to ``127.0.0.1`` by default;
* optional bearer token (``ORCHESTRATOR_API_TOKEN`` or ``--token``);
* run identifiers are only ever used as SQL parameters;
* payloads are sanitized and redacted before they leave the process;
* there is no filesystem or shell route.
"""

from __future__ import annotations

import hmac
import json
import os
import sqlite3
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, unquote, urlparse

from .learning.evaluation import ModelRegistry
from .learning.memory import MemoryCore
from .learning.query import LearningQuery
from .learning.store import LearningStore
from .replay import (
    DEFAULT_PAGE_SIZE,
    ReplayService,
    export_filename,
)

#: The only files the static UI route will ever serve, and nothing else.
_STATIC_FILES: Dict[str, str] = {
    "/": "index.html",
    "/index.html": "index.html",
    "/app.js": "app.js",
    "/styles.css": "styles.css",
}
_STATIC_ROOT = Path(__file__).resolve().parent / "webui" / "static"
_STATIC_CONTENT_TYPES: Dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
}
_COGNITION_ROUTES = (
    "episodes",
    "episode",
    "memories",
    "models",
    "benchmarks",
    "cognition",
)

_TRUTHY = {"1", "true", "yes", "on"}


def _as_bool(value: Optional[str], default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in _TRUTHY


def _first(query: Dict[str, List[str]], key: str) -> Optional[str]:
    values = query.get(key)
    return values[0] if values else None


class ReplayRequestHandler(BaseHTTPRequestHandler):
    server_version = "AapkaMittarReplay/1.0"
    #: Set by :func:`create_server`.
    db_path: str = ""
    token: Optional[str] = None
    learning_db_path: str = ""

    # ------------------------------------------------------------------ output
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        # Keep the console quiet unless it is an error; the API is read-only.
        return

    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: Any, **kwargs: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", **kwargs)

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": message, "status": int(status)})

    # -------------------------------------------------------------------- auth
    def _authorised(self) -> bool:
        if not self.token:
            return True
        header = self.headers.get("Authorization", "")
        prefix = "Bearer "
        if not header.startswith(prefix):
            return False
        supplied = header[len(prefix) :].strip()
        return hmac.compare_digest(supplied, self.token)

    # ------------------------------------------------------------------ routes
    def do_GET(self) -> None:  # noqa: N802
        if not self._authorised():
            self._error(HTTPStatus.UNAUTHORIZED, "missing or invalid bearer token")
            return
        parsed = urlparse(self.path)
        path = unquote(parsed.path).rstrip("/") or "/"
        query = parse_qs(parsed.query)
        if path in _STATIC_FILES:
            self._serve_static(path)
            return
        parts = [part for part in path.split("/") if part]
        try:
            with ReplayService(self.db_path) as service:
                self._dispatch(service, parts, query, self.learning_db_path)
        except FileNotFoundError as exc:
            self._error(HTTPStatus.SERVICE_UNAVAILABLE, str(exc))
        except sqlite3.Error as exc:
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"state database error: {exc}")
        except BrokenPipeError:  # pragma: no cover - client disconnected
            return
        except Exception as exc:  # pragma: no cover - defensive
            print(f"api error: {type(exc).__name__}: {exc}", file=sys.stderr)
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "internal error")

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    # The API is read-only by design; every writer is refused with the same
    # answer, so a client cannot mistake a 501 "not implemented" for a retry.
    def do_POST(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_PUT(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_PATCH(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_DELETE(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def _method_not_allowed(self) -> None:
        self._error(
            HTTPStatus.METHOD_NOT_ALLOWED,
            "this API is read-only; only GET and HEAD are served",
        )

    def _serve_static(self, parsed_path: str) -> bool:
        name = _STATIC_FILES.get(parsed_path)
        if name is None:
            return False
        target = _STATIC_ROOT / name
        try:
            body = target.read_bytes()
        except OSError:
            self._error(HTTPStatus.NOT_FOUND, "static asset not found")
            return True
        self._send(
            HTTPStatus.OK,
            body,
            _STATIC_CONTENT_TYPES.get(target.suffix, "application/octet-stream"),
        )
        return True

    def _dispatch(
        self,
        service: ReplayService,
        parts: List[str],
        query: Dict[str, List[str]],
        learning_db_path: str,
    ) -> None:
        learning_query = LearningQuery(learning_db_path)

        if not parts or parts == ["health"]:
            self._json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "service": "aapkamittar-replay",
                    "read_only": True,
                    "runs": service.runs(limit=1)["total"],
                },
            )
            return
        if parts[0] != "api":
            self._error(HTTPStatus.NOT_FOUND, "unknown route")
            return
        if len(parts) == 1:
            self._json(
                HTTPStatus.OK,
                {
                    "service": "aapkamittar-replay",
                    "read_only": True,
                    "routes": [
                        "GET /health",
                        "GET / (web UI)",
                        "GET /app.js",
                        "GET /styles.css",
                        "GET /api/runs",
                        "GET /api/runs/{run_id}",
                        "GET /api/runs/{run_id}/events",
                        "GET /api/runs/{run_id}/events/{event_id}",
                        "GET /api/runs/{run_id}/timeline",
                        "GET /api/runs/{run_id}/checkpoints",
                        "GET /api/runs/{run_id}/agents",
                        "GET /api/runs/{run_id}/models",
                        "GET /api/runs/{run_id}/tools",
                        "GET /api/runs/{run_id}/errors",
                        "GET /api/lessons",
                        "GET /api/lessons/{lesson_id}",
                        "GET /api/episodes",
                        "GET /api/episode/{episode_id}",
                        "GET /api/memories",
                        "GET /api/models",
                        "GET /api/benchmarks",
                        "GET /api/cognition/stats",
                        "GET /api/runs/{run_id}/report?format=json|markdown&download=1",
                    ],
                },
            )
            return
        if parts[1] in _COGNITION_ROUTES:
            self._cognition(parts, query, self.learning_db_path)
            return
        if parts[1] == "lessons":
            if len(parts) == 2:
                status_filter = _first(query, "status")
                lessons = learning_query.lessons(status=status_filter)
                self._json(HTTPStatus.OK, lessons)
                return
            if len(parts) == 3:
                lesson = learning_query.lesson(parts[2])
                if lesson is None:
                    self._error(HTTPStatus.NOT_FOUND, f"unknown lesson '{parts[2]}'")
                    return
                self._json(HTTPStatus.OK, lesson)
                return
            self._error(HTTPStatus.NOT_FOUND, "unknown lesson route")
            return
        if parts[1] != "runs":
            self._error(HTTPStatus.NOT_FOUND, "unknown route")
            return
        if len(parts) == 2:
            self._json(
                HTTPStatus.OK,
                service.runs(
                    limit=int(_first(query, "limit") or 50),
                    offset=int(_first(query, "offset") or 0),
                    state=_first(query, "state"),
                    workspace=_first(query, "workspace"),
                ),
            )
            return

        run_id = parts[2]
        run = service.resolve_run(run_id)
        if run is None:
            self._error(HTTPStatus.NOT_FOUND, f"unknown run '{run_id}'")
            return
        run_id = run["run_id"]

        if len(parts) == 3:
            self._json(HTTPStatus.OK, service.run(run_id))
            return

        resource = parts[3]
        if resource == "events":
            if len(parts) >= 5:
                event = service.event(run_id, parts[4], detail=_first(query, "detail"))
                if event is None:
                    self._error(HTTPStatus.NOT_FOUND, "unknown event")
                    return
                self._json(HTTPStatus.OK, event)
                return
            self._json(
                HTTPStatus.OK,
                service.events(
                    run_id,
                    agent=_first(query, "agent"),
                    category=_first(query, "category"),
                    event_type=_first(query, "type") or _first(query, "event"),
                    status=_first(query, "status"),
                    errors_only=_as_bool(_first(query, "errors")),
                    limit=int(_first(query, "limit") or DEFAULT_PAGE_SIZE),
                    offset=int(_first(query, "offset") or 0),
                    include_payload=_as_bool(_first(query, "include_payloads")),
                    detail=_first(query, "detail"),
                ),
            )
            return
        if resource == "timeline":
            timeline = service.timeline(
                run_id,
                agent=_first(query, "agent"),
                category=_first(query, "category"),
                event_type=_first(query, "type") or _first(query, "event"),
                errors_only=_as_bool(_first(query, "errors")),
                limit=int(_first(query, "limit") or DEFAULT_PAGE_SIZE),
                offset=int(_first(query, "offset") or 0),
                include_payload=_as_bool(_first(query, "include_payloads")),
            )
            self._json(HTTPStatus.OK, timeline)
            return
        if resource == "checkpoints":
            self._json(
                HTTPStatus.OK, {"run_id": run_id, "checkpoints": service.checkpoints(run_id)}
            )
            return
        if resource == "agents":
            self._json(HTTPStatus.OK, {"run_id": run_id, "agents": service.agents(run_id)})
            return
        if resource == "models":
            self._json(HTTPStatus.OK, service.models(run_id))
            return
        if resource == "tools":
            self._json(HTTPStatus.OK, service.tools(run_id))
            return
        if resource == "errors":
            self._json(HTTPStatus.OK, service.errors(run_id))
            return
        if resource in ("report", "export"):
            self._report(service, run_id, query)
            return
        self._error(HTTPStatus.NOT_FOUND, "unknown run resource")

    def _cognition(
        self,
        parts: List[str],
        query: Dict[str, List[str]],
        learning_db_path: str,
    ) -> None:
        """The cognitive-core routes: episodes, memories, models, benchmarks.

        Read-only over the learning store, exactly like the run routes over
        the state store: a missing or empty learning database is an empty
        answer, never a 500.
        """
        store = LearningStore(learning_db_path)
        try:
            memory = MemoryCore(store)
            registry = ModelRegistry(store)
            if parts[1] == "episodes":
                self._json(
                    HTTPStatus.OK,
                    [
                        item.as_dict()
                        for item in memory.episodes(limit=int(_first(query, "limit") or 50))
                    ],
                )
                return
            if parts[1] == "episode":
                if len(parts) < 3:
                    self._error(HTTPStatus.NOT_FOUND, "unknown episode route")
                    return
                episode = memory.episode(parts[2])
                if episode is None:
                    self._error(HTTPStatus.NOT_FOUND, f"unknown episode '{parts[2]}'")
                    return
                self._json(
                    HTTPStatus.OK,
                    {
                        "episode": episode.as_dict(),
                        "experiences": [
                            item.as_dict() for item in memory.experiences(episode.episode_id)
                        ],
                    },
                )
                return
            if parts[1] == "memories":
                limit = int(_first(query, "limit") or 20)
                self._json(
                    HTTPStatus.OK,
                    {
                        "semantic": [
                            item.as_dict() for item in memory.semantic_memory(limit=limit)
                        ],
                        "procedural": [
                            item.as_dict() for item in memory.procedural_memory(limit=limit)
                        ],
                    },
                )
                return
            if parts[1] == "models":
                self._json(
                    HTTPStatus.OK,
                    [item.as_dict() for item in registry.history(_first(query, "name"))],
                )
                return
            if parts[1] == "benchmarks":
                requested = _first(query, "name")
                names = (
                    [requested]
                    if requested
                    else sorted({item.model_name for item in registry.history(None)})
                )
                rows = []
                for name in names:
                    rows.extend(item.as_dict() for item in store.benchmarks(name, limit=20))
                self._json(HTTPStatus.OK, rows)
                return
            # stats
            episodes = memory.episodes(limit=1000)
            experiences = sum(len(memory.experiences(item.episode_id)) for item in episodes[:200])
            signatures: Dict[str, Dict[str, int]] = {}
            for item in episodes:
                entry = signatures.setdefault(item.signature, {"successes": 0, "total": 0})
                entry["total"] += 1
                if item.outcome.value == "success":
                    entry["successes"] += 1
            versions = registry.history(None)
            self._json(
                HTTPStatus.OK,
                {
                    "episodes": len(episodes),
                    "experiences": experiences,
                    "models": len(versions),
                    "active_models": sum(1 for item in versions if item.status == "active"),
                    "preference_pairs": store.count_preference_pairs(),
                    "signatures": [
                        {
                            "signature": signature,
                            "successes": entry["successes"],
                            "total": entry["total"],
                        }
                        for signature, entry in sorted(signatures.items())
                    ],
                },
            )
        finally:
            store.close()

    def _report(
        self,
        service: ReplayService,
        run_id: str,
        query: Dict[str, List[str]],
    ) -> None:
        fmt = (_first(query, "format") or "json").lower()
        detail = _first(query, "detail") or "redacted"
        download = _as_bool(_first(query, "download"))
        if fmt in ("md", "markdown"):
            content = service.export_markdown(run_id, detail=detail)
            body = content.encode("utf-8")
            headers = {}
            if download:
                headers["Content-Disposition"] = (
                    f'attachment; filename="{export_filename(run_id, "md")}"'
                )
            self._send(
                HTTPStatus.OK,
                body,
                "text/markdown; charset=utf-8",
                extra_headers=headers,
            )
            return
        if fmt != "json":
            self._error(HTTPStatus.BAD_REQUEST, "format must be json or markdown")
            return
        bundle = service.export_bundle(run_id, detail=detail)
        body = json.dumps(bundle, ensure_ascii=False, default=str).encode("utf-8")
        headers = {}
        if download:
            headers["Content-Disposition"] = (
                f'attachment; filename="{export_filename(run_id, "json")}"'
            )
        self._send(
            HTTPStatus.OK,
            body,
            "application/json; charset=utf-8",
            extra_headers=headers,
        )


def create_server(
    db_path: str,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    token: Optional[str] = None,
    learning_db_path: Optional[str] = None,
) -> ThreadingHTTPServer:
    """Create (but do not start) the read-only replay server."""

    import os
    from pathlib import Path

    if learning_db_path is None:
        learning_db_path = os.environ.get("ORCHESTRATOR_LEARNING_DB")
        if learning_db_path is None:
            db_dir = str(Path(db_path).parent.resolve())
            learning_db_path = f"{db_dir}/learning.db"

    handler = type(
        "BoundReplayHandler",
        (ReplayRequestHandler,),
        {
            "db_path": str(db_path),
            "token": token or None,
            "learning_db_path": learning_db_path,
        },
    )
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def serve(
    db_path: str,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    token: Optional[str] = None,
) -> int:
    """Run the replay API until interrupted."""

    token = token or os.environ.get("ORCHESTRATOR_API_TOKEN") or None
    server = create_server(db_path, host=host, port=port, token=token)
    bound_host, bound_port = server.server_address[:2]
    auth = "bearer token required" if token else "no authentication (local only)"
    print(
        f"replay API listening on http://{bound_host}:{bound_port} — {auth}",
        file=sys.stderr,
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped", file=sys.stderr)
    finally:
        server.server_close()
    return 0


__all__ = ["create_server", "serve", "ReplayRequestHandler"]
