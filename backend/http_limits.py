"""Security response headers and a request-body size cap, as one pure-ASGI middleware.

Pure ASGI (not BaseHTTPMiddleware) so the body is never buffered beyond the cap and
streaming responses keep working. Limits come from the AuthConfig on ``app.state.auth``
at request time, so one source of configuration serves the whole backend.

Rejected here, before any handler runs:
* a declared ``Content-Length`` above the cap, or a malformed one;
* a body without ``Content-Length`` (chunked) that grows past the cap while being read.
Auth endpoints get a much smaller cap: they only carry a username and a password.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, MutableMapping, Optional, Tuple

AUTH_BODY_CAP = 8 * 1024
_BODY_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

Scope = MutableMapping[str, Any]


def _is_api_path(path: str) -> bool:
    return path.startswith("/api/") or path in ("/health", "/api")


def security_headers(path: str, production: bool) -> List[Tuple[bytes, bytes]]:
    headers = [
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"referrer-policy", b"no-referrer"),
    ]
    if _is_api_path(path):
        headers += [
            (b"cache-control", b"no-store"),
            (b"pragma", b"no-cache"),
            (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"),
        ]
    if production:
        headers.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
    return headers


class HttpLimitsMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        svc = getattr(getattr(scope.get("app"), "state", None), "auth", None)
        cap = svc.config.max_body_bytes if svc is not None else 2 * 1024 * 1024
        production = bool(svc is not None and svc.config.production)
        path = scope.get("path", "")
        if path.startswith("/api/auth/"):
            cap = min(cap, AUTH_BODY_CAP)
        extra = security_headers(path, production)

        async def send_with_headers(message: Dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                present = {k.lower() for k, _ in message.get("headers", [])}
                message = {**message, "headers": [*message.get("headers", []),
                                                  *[h for h in extra if h[0] not in present]]}
            await send(message)

        async def refuse(status: int, detail: str) -> None:
            body = json.dumps({"detail": detail}).encode("utf-8")
            await send_with_headers({"type": "http.response.start", "status": status, "headers": [
                (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode("ascii")),
                (b"connection", b"close")]})
            await send_with_headers({"type": "http.response.body", "body": body})

        declared: Optional[int] = None
        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = -1
                break
        if declared is not None and (declared < 0 or declared > cap):
            await refuse(400 if declared < 0 else 413,
                         "invalid Content-Length" if declared < 0 else "request body too large")
            return

        if declared is None and scope.get("method", "GET") in _BODY_METHODS:
            # No declared length (chunked upload): read at most cap+1 bytes, then replay them.
            chunks: List[bytes] = []
            total = 0
            more = True
            while more:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                part = message.get("body", b"")
                total += len(part)
                if total > cap:
                    await refuse(413, "request body too large")
                    return
                chunks.append(part)
                more = message.get("more_body", False)
            replay = [{"type": "http.request", "body": b"".join(chunks), "more_body": False}]

            async def replay_receive() -> Dict[str, Any]:
                if replay:
                    return replay.pop()
                return await receive()

            await self.app(scope, replay_receive, send_with_headers)
            return

        await self.app(scope, receive, send_with_headers)
