"""Transport guards in front of every route (task T45): request size and response headers.

* **Request size.** A body larger than ``Settings.max_request_bytes`` is refused with 413
  ``request_too_large`` *before* anything parses it: by ``Content-Length`` when declared, and
  by counting streamed bytes when it is not (chunked uploads cannot dodge the limit). A
  route family that legitimately needs more (a later upload route) is raised through
  ``app.state.body_limit_overrides`` (path prefix to bytes), never by raising the default.
* **Response headers.** ``X-Content-Type-Options: nosniff`` everywhere, and ``Cache-Control:
  no-store`` on every API response, so a browser or proxy never keeps a token or a user list.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from cyberrange.api.errors import PROBLEM_MEDIA_TYPE, problem

Limits = Callable[[str], int]


def _response(status: int, body: dict[str, Any], extra: list[tuple[bytes, bytes]]) -> Message:
    raw = json.dumps(body).encode("utf-8")
    headers = [
        (b"content-type", PROBLEM_MEDIA_TYPE.encode()),
        (b"content-length", str(len(raw)).encode()),
        (b"connection", b"close"),
        *extra,
    ]
    return {"type": "http.response.start", "status": status, "headers": headers}


class RequestSizeLimit:
    """Pure ASGI middleware (no buffering of the body)."""

    def __init__(self, app: ASGIApp, *, limit: Limits) -> None:
        self.app = app
        self._limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self._limit(scope["path"])
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None:
            try:
                too_big = int(declared) > limit
            except ValueError:
                too_big = True  # a malformed length is refused, never guessed
            if too_big:
                await self._refuse(scope, send, limit)
                return
        seen = 0
        started = False
        refused = False

        async def counting_receive() -> Message:
            nonlocal seen, refused
            message = await receive()
            if refused:
                return {"type": "http.disconnect"}
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit and not started:
                    # Answer now and tell the app the client is gone: the framework turns an
                    # exception raised while reading the body into a 400, so raising is not
                    # an option. Whatever the app then tries to send is dropped.
                    refused = True
                    await self._refuse(scope, send, limit)
                    return {"type": "http.disconnect"}
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if refused:
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        await self.app(scope, counting_receive, tracking_send)

    async def _refuse(self, scope: Scope, send: Send, limit: int) -> None:
        body = problem(
            413,
            "request_too_large",
            f"the request body may be at most {limit} bytes",
            details={"max_bytes": limit},
            instance=scope["path"],
        )
        await send(_response(413, body, []))
        await send({"type": "http.response.body", "body": json.dumps(body).encode("utf-8")})


class ResponseHeaders:
    """Adds the fixed security headers to every response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        api = scope["path"].startswith("/api/")

        async def wrapped(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message["headers"])  # keep repeated headers (Set-Cookie)
                present = {name.lower() for name, _ in headers}
                if b"x-content-type-options" not in present:
                    headers.append((b"x-content-type-options", b"nosniff"))
                if api and b"cache-control" not in present:
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, wrapped)
