"""HTTP API for the HITL approval queue.

The API is a thin transport over :class:`ApprovalService`.  It never executes
the approved operation.  Every endpoint requires a bearer token; decision
endpoints require the approver token and an explicit actor identity.

Endpoints
---------
GET  /api/approvals
GET  /api/approvals/pending
GET  /api/approvals/history
GET  /api/approvals/run/{run_id}
GET  /api/approvals/{approval_id}
GET  /api/approvals/{approval_id}/audit
POST /api/approvals
POST /api/approvals/{approval_id}/approve
POST /api/approvals/{approval_id}/reject
POST /api/approvals/{approval_id}/cancel
POST /api/approvals/{approval_id}/request-changes
POST /api/approvals/expire
GET  /health
"""

from __future__ import annotations

import hmac
import json
import logging
import mimetypes
import os
import re
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import parse_qs, unquote, urlparse

from .models import (
    ApprovalStatus,
    AuthenticationError,
    Conflict,
    Expired,
    HITLError,
    NotFound,
    Principal,
    Unauthorized,
    ValidationError,
)
from .service import ApprovalService

LOGGER = logging.getLogger("orchestrator.hitl.api")

MAX_BODY_BYTES = 64 * 1024
_ACTOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$")
_SAFE_PATH_RE = re.compile(r"^[A-Za-z0-9._~/-]+$")


@dataclass
class APIConfig:
    host: str = "127.0.0.1"
    port: int = 8787
    approver_token: str = ""
    requester_token: Optional[str] = None
    read_token: Optional[str] = None
    approver_allowlist: Tuple[str, ...] = ()
    cors_origin: Optional[str] = None
    static_dir: Optional[str] = None
    allow_anonymous: bool = False
    max_body_bytes: int = MAX_BODY_BYTES

    def validate(self) -> None:
        if not self.allow_anonymous and not self.approver_token:
            raise ValidationError(
                "an approver token is required; set HITL_APPROVER_TOKEN"
            )
        if self.approver_token and len(self.approver_token) < 12:
            raise ValidationError("the approver token must be at least 12 characters")
        if self.requester_token is not None and len(self.requester_token) < 12:
            raise ValidationError("the requester token must be at least 12 characters")
        if self.read_token is not None and len(self.read_token) < 12:
            raise ValidationError("the read token must be at least 12 characters")


def _json_dumps(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _page_params(query: Mapping[str, List[str]]) -> Tuple[int, int, str]:
    def one(name: str, default: str) -> str:
        values = query.get(name)
        return values[-1] if values else default

    try:
        limit = int(one("limit", "50"))
        offset = int(one("offset", "0"))
    except ValueError as exc:
        raise ValidationError("limit and offset must be integers") from exc
    if limit < 1 or limit > 200:
        raise ValidationError("limit must be between 1 and 200")
    if offset < 0:
        raise ValidationError("offset must be >= 0")
    order = one("order", "desc").lower()
    if order not in ("asc", "desc"):
        raise ValidationError("order must be 'asc' or 'desc'")
    return limit, offset, order


def _list_payload(items: Sequence[Any], total: int, limit: int, offset: int) -> Dict[str, Any]:
    return {
        "items": [item.as_dict() if hasattr(item, "as_dict") else item for item in items],
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < total,
    }


class ApprovalAPIHandler(BaseHTTPRequestHandler):
    server_version = "AapkaMittarHITL/1.0"
    protocol_version = "HTTP/1.1"

    # Set by the factory.
    service: ApprovalService
    config: APIConfig

    # ------------------------------------------------------------------ HTTP
    def do_OPTIONS(self) -> None:  # noqa: N802 - http.server API
        self._send_empty(HTTPStatus.NO_CONTENT)

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def log_message(self, fmt: str, *args: Any) -> None:  # pragma: no cover - logging
        LOGGER.info("%s - %s", self.address_string(), fmt % args)

    def _handle(self, method: str) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = parse_qs(parsed.query, keep_blank_values=True)

            if path == "/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "service": "hitl-approvals",
                        "auth_required": not self.config.allow_anonymous,
                    },
                )
                return

            if method == "GET" and path in ("/", "/index.html", "/approvals"):
                self._serve_static("index.html")
                return

            if path.startswith("/api/"):
                self._route_api(method, path, query)
                return

            if method == "GET":
                self._serve_static(path.lstrip("/"))
                return

            raise NotFound(f"no route for {method} {path}")
        except HITLError as exc:
            self._send_error(exc)
        except json.JSONDecodeError as exc:
            self._send_error(ValidationError(f"request body is not valid JSON: {exc.msg}"))
        except BrokenPipeError:  # pragma: no cover - client disconnected
            return
        except Exception:  # noqa: BLE001 - never leak internals
            LOGGER.exception("unhandled HITL API error")
            self._send_error(
                HITLError("internal server error", code="internal_error", details={})
            )

    # --------------------------------------------------------------- routing
    def _route_api(
        self, method: str, path: str, query: Mapping[str, List[str]]
    ) -> None:
        segments = [segment for segment in path.split("/") if segment]
        if segments[:2] != ["api", "approvals"]:
            raise NotFound(f"unknown API route {path}")
        rest = segments[2:]

        if method == "GET":
            principal = self._authenticate("read")
            if not rest:
                limit, offset, order = _page_params(query)
                status = query.get("status", [None])[-1]
                run_id = query.get("run_id", [None])[-1]
                agent = query.get("agent", [None])[-1]
                items, total = self.service.list(
                    principal,
                    status=status,
                    run_id=run_id,
                    agent=agent,
                    limit=limit,
                    offset=offset,
                    order=order,
                )
                self._send_json(
                    HTTPStatus.OK, _list_payload(items, total, limit, offset)
                )
                return
            if rest == ["pending"]:
                limit, offset, _ = _page_params(query)
                items, total = self.service.pending(
                    principal, limit=limit, offset=offset
                )
                self._send_json(
                    HTTPStatus.OK, _list_payload(items, total, limit, offset)
                )
                return
            if rest == ["history"]:
                limit, offset, _ = _page_params(query)
                items, total = self.service.history(
                    principal, limit=limit, offset=offset
                )
                self._send_json(
                    HTTPStatus.OK, _list_payload(items, total, limit, offset)
                )
                return
            if len(rest) == 2 and rest[0] == "run":
                limit, offset, _ = _page_params(query)
                items, total = self.service.for_run(
                    unquote(rest[1]), principal, limit=limit, offset=offset
                )
                self._send_json(
                    HTTPStatus.OK, _list_payload(items, total, limit, offset)
                )
                return
            if len(rest) == 1:
                approval = self.service.get(unquote(rest[0]), principal)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "approval": approval.as_dict(),
                        "audit": self.service.audit(approval.approval_id, principal),
                        "pauses": self.service.store.pauses_for_approval(
                            approval.approval_id
                        ),
                    },
                )
                return
            if len(rest) == 2 and rest[1] == "audit":
                approval_id = unquote(rest[0])
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "approval_id": approval_id,
                        "audit": self.service.audit(approval_id, principal),
                    },
                )
                return
            raise NotFound(f"unknown API route {path}")

        if method == "POST":
            if not rest:
                principal = self._authenticate("create")
                body = self._read_json()
                created = self.service.create_request(body, principal)
                self._send_json(
                    HTTPStatus.CREATED,
                    {
                        "approval": created.approval.as_dict(),
                        "deduplicated": created.deduplicated,
                        "policy": created.policy.as_dict() if created.policy else None,
                    },
                )
                return
            if rest == ["expire"]:
                self._authenticate("admin")
                expired = self.service.expire_due()
                self._send_json(
                    HTTPStatus.OK,
                    {"expired": [item.as_dict() for item in expired]},
                )
                return
            if len(rest) == 2:
                action = rest[1]
                approval_id = unquote(rest[0])
                if action == "approve":
                    principal = self._authenticate("decide")
                    body = self._read_json(optional=True)
                    result = self.service.approve(
                        approval_id,
                        principal,
                        reason=str(body.get("reason") or ""),
                        metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else None,
                    )
                    self._send_json(HTTPStatus.OK, result.as_dict())
                    return
                if action == "reject":
                    principal = self._authenticate("decide")
                    body = self._read_json(optional=True)
                    result = self.service.reject(
                        approval_id,
                        principal,
                        reason=str(body.get("reason") or ""),
                        metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else None,
                    )
                    self._send_json(HTTPStatus.OK, result.as_dict())
                    return
                if action == "cancel":
                    principal = self._authenticate("read")
                    body = self._read_json(optional=True)
                    result = self.service.cancel(
                        approval_id,
                        principal,
                        reason=str(body.get("reason") or ""),
                        metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else None,
                    )
                    self._send_json(HTTPStatus.OK, result.as_dict())
                    return
                if action in ("request-changes", "request_changes"):
                    principal = self._authenticate("decide")
                    body = self._read_json()
                    approval = self.service.request_changes(
                        approval_id,
                        principal,
                        message=str(body.get("message") or body.get("reason") or ""),
                        metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else None,
                    )
                    self._send_json(HTTPStatus.OK, {"approval": approval.as_dict()})
                    return
            raise NotFound(f"unknown API route {path}")

        raise NotFound(f"unsupported method {method} for {path}")

    # ----------------------------------------------------------------- auth
    def _authenticate(self, scope: str) -> Principal:
        token = self._bearer_token()
        role = self._role_for_token(token)
        if role is None:
            raise AuthenticationError("a valid bearer token is required")

        actor = (self.headers.get("X-Actor-Id") or "").strip()
        if not actor:
            raise AuthenticationError("the X-Actor-Id header is required")
        if not _ACTOR_RE.match(actor):
            raise AuthenticationError("X-Actor-Id has an invalid format")

        if scope == "decide" and role != "approver":
            raise Unauthorized("only the approver token may decide approvals")
        if scope == "admin" and role != "approver":
            raise Unauthorized("only the approver token may run maintenance")
        if scope == "create" and role not in ("approver", "agent"):
            raise Unauthorized("this token may not create approval requests")
        if scope == "read" and role not in ("approver", "agent", "viewer"):
            raise Unauthorized("this token may not read approvals")
        if (
            role == "approver"
            and self.config.approver_allowlist
            and actor not in self.config.approver_allowlist
        ):
            raise Unauthorized("the actor is not in the approver allowlist")

        return Principal(
            actor=actor,
            role=role,
            authenticated=True,
            source=f"api:{scope}",
        )

    def _bearer_token(self) -> str:
        header = self.headers.get("Authorization") or ""
        if not header.lower().startswith("bearer "):
            if self.config.allow_anonymous:
                return ""
            raise AuthenticationError("a bearer token is required")
        return header[7:].strip()

    def _role_for_token(self, token: str) -> Optional[str]:
        if self.config.allow_anonymous and not token:
            return "viewer"
        if self.config.approver_token and token and hmac.compare_digest(
            token, self.config.approver_token
        ):
            return "approver"
        if self.config.requester_token and token and hmac.compare_digest(
            token, self.config.requester_token
        ):
            return "agent"
        if self.config.read_token and token and hmac.compare_digest(
            token, self.config.read_token
        ):
            return "viewer"
        return None

    # --------------------------------------------------------------- payload
    def _read_json(self, *, optional: bool = False) -> Dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            if optional:
                return {}
            raise ValidationError("a JSON request body is required")
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise ValidationError("Content-Length must be an integer") from exc
        if length < 0 or length > self.config.max_body_bytes:
            raise ValidationError(
                f"request body exceeds the {self.config.max_body_bytes}-byte limit"
            )
        if length == 0:
            if optional:
                return {}
            raise ValidationError("a JSON request body is required")
        raw = self.rfile.read(length)
        try:
            value = json.loads(raw.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise ValidationError("request body must be UTF-8") from exc
        if not isinstance(value, dict):
            raise ValidationError("request body must be a JSON object")
        return value

    # -------------------------------------------------------------- responses
    def _cors_headers(self) -> Dict[str, str]:
        origin = self.headers.get("Origin")
        if self.config.cors_origin and origin == self.config.cors_origin:
            return {
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": "Authorization, Content-Type, X-Actor-Id",
                "Access-Control-Max-Age": "600",
                "Vary": "Origin",
            }
        return {}

    def _send_json(self, status: HTTPStatus, payload: Mapping[str, Any]) -> None:
        body = _json_dumps(payload)
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in self._cors_headers().items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, error: HITLError) -> None:
        status = HTTPStatus(error.http_status) if error.http_status in HTTPStatus._value2member_map_ else HTTPStatus.BAD_REQUEST
        self._send_json(
            status,
            {"ok": False, "error": error.to_dict()},
        )

    def _send_empty(self, status: HTTPStatus) -> None:
        self.send_response(int(status))
        for key, value in self._cors_headers().items():
            self.send_header(key, value)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---------------------------------------------------------------- static
    def _serve_static(self, relative: str) -> None:
        if not self.config.static_dir:
            raise NotFound("static dashboard is not configured")
        root = Path(self.config.static_dir).resolve()
        candidate_rel = unquote(relative or "index.html")
        if candidate_rel in ("", "approvals", "approvals/"):
            candidate_rel = "index.html"
        if not _SAFE_PATH_RE.match(candidate_rel) or ".." in candidate_rel.split("/"):
            raise NotFound("static path is not allowed")
        candidate = (root / candidate_rel).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise NotFound("static path escapes the dashboard root") from exc
        if not candidate.is_file():
            raise NotFound("static asset not found")
        body = candidate.read_bytes()
        content_type = mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
        if candidate.suffix == ".mjs":
            content_type = "text/javascript"
        elif candidate.suffix == ".js":
            content_type = "text/javascript"
        elif candidate.suffix == ".css":
            content_type = "text/css"
        elif candidate.suffix == ".html":
            content_type = "text/html"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8" if content_type.startswith("text/") else content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in self._cors_headers().items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)


def create_server(service: ApprovalService, config: APIConfig) -> ThreadingHTTPServer:
    config.validate()

    handler = type(
        "BoundApprovalAPIHandler",
        (ApprovalAPIHandler,),
        {"service": service, "config": config},
    )
    server = ThreadingHTTPServer((config.host, int(config.port)), handler)
    server.daemon_threads = True
    return server


__all__ = [
    "APIConfig",
    "ApprovalAPIHandler",
    "create_server",
]
