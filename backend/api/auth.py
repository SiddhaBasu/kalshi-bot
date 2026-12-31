"""Password gate for a hosted deploy (HTTP Basic: any username, one password).

The password is DASHBOARD_PASSWORD if set; on Railway it otherwise falls back to KALSHI_API_KEY_ID.
A local run with neither stays open. /api/health stays open for the platform health check.
"""
import base64
import binascii
import os
import secrets

from backend.config import settings

OPEN_PATHS = {"/api/health"}


def _password_matches(header: bytes, password: str) -> bool:
    scheme, _, token = header.partition(b" ")
    if scheme.lower() != b"basic":
        return False
    try:
        decoded = base64.b64decode(token.strip(), validate=True)
    except (binascii.Error, ValueError):
        return False
    _, sep, given = decoded.partition(b":")
    return bool(sep) and secrets.compare_digest(given, password.encode())


class PasswordMiddleware:
    """Plain ASGI middleware, so it covers WebSockets as well as HTTP."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or scope["path"] in OPEN_PATHS:
            return await self.app(scope, receive, send)

        hosted = bool(os.environ.get("RAILWAY_ENVIRONMENT"))
        password = settings.DASHBOARD_PASSWORD or (settings.KALSHI_API_KEY_ID if hosted else None)
        if not password and not hosted:
            return await self.app(scope, receive, send)

        header = dict(scope["headers"]).get(b"authorization", b"")
        if password and _password_matches(header, password):
            return await self.app(scope, receive, send)

        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"www-authenticate", b'Basic realm="kalshi-bot"'), (b"content-length", b"0")]})
        await send({"type": "http.response.body", "body": b""})
