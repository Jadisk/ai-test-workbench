from __future__ import annotations

import secrets
from http.cookies import SimpleCookie
from ipaddress import ip_address
from typing import Iterable
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send


def is_loopback_host(value: str) -> bool:
    if value.lower() == "localhost":
        return True
    try:
        return ip_address(value).is_loopback
    except ValueError:
        return False


def _host_port(value: str, default_port: int) -> tuple[str, int]:
    parsed = urlsplit(f"//{value}")
    if parsed.username is not None or parsed.password is not None or not parsed.hostname:
        raise ValueError("invalid host")
    return parsed.hostname.lower(), parsed.port or default_port


class AuthMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        token: str,
        allowed_hosts: Iterable[str],
        port: int,
        cookie_name: str = "workbench_session",
    ) -> None:
        self.app = app
        self.token = token
        self.allowed_hosts = {host.lower() for host in allowed_hosts}
        self.port = port
        self.cookie_name = cookie_name

    def _valid_host(self, value: str | None) -> bool:
        if not value:
            return False
        try:
            host, port = _host_port(value, self.port)
        except ValueError:
            return False
        return host in self.allowed_hosts and port == self.port

    def _valid_origin(self, value: str | None) -> bool:
        if value is None:
            return True
        if not value or value.lower() == "null":
            return False
        try:
            parsed = urlsplit(value)
            host, port = _host_port(parsed.netloc, self.port)
        except ValueError:
            return False
        return (
            parsed.scheme == "http"
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
            and host in self.allowed_hosts
            and port == self.port
        )

    @staticmethod
    def _cookie_value(headers: Headers, name: str) -> str | None:
        cookie = SimpleCookie()
        try:
            cookie.load(headers.get("cookie", ""))
        except Exception:
            return None
        morsel = cookie.get(name)
        return morsel.value if morsel is not None else None

    def _authorized(self, headers: Headers) -> bool:
        authorization = headers.get("authorization", "")
        if authorization.startswith("Bearer "):
            return secrets.compare_digest(authorization[7:], self.token)
        return secrets.compare_digest(self._cookie_value(headers, self.cookie_name) or "", self.token)

    @staticmethod
    async def _deny(send: Send, status: int, detail: str) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": detail.encode("utf-8")})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        if not self._valid_host(headers.get("host")):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await self._deny(send, 403, '{"detail":"invalid_host"}')
            return
        if not self._valid_origin(headers.get("origin")):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await self._deny(send, 403, '{"detail":"invalid_origin"}')
            return

        bootstrap = (
            scope["type"] == "http"
            and scope.get("method") == "GET"
            and scope.get("path", "/") == "/"
        )
        if not bootstrap and not self._authorized(headers):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await self._deny(send, 401, '{"detail":"unauthorized"}')
            return

        async def send_with_cookie(message: Message) -> None:
            if message["type"] == "http.response.start" and bootstrap:
                response_headers = MutableHeaders(scope=message)
                response_headers["set-cookie"] = (
                    f"{self.cookie_name}={self.token}; Path=/; HttpOnly; SameSite=Strict"
                )
                response_headers["cache-control"] = "no-store"
                response_headers["x-content-type-options"] = "nosniff"
            await send(message)

        await self.app(scope, receive, send_with_cookie if bootstrap else send)


def create_session_token() -> str:
    return secrets.token_urlsafe(32)
