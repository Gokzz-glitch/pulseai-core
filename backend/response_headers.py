"""Response controls adapted from the archived Paperclip hardening middleware."""
from starlette.datastructures import MutableHeaders


class PrivateResponseHeaders:
    """Set response policy without buffering uploads or touching WebSockets."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def protected_send(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                headers["X-Frame-Options"] = "DENY"
                media = headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if media == "application/json" or media.endswith("+json"):
                    headers.setdefault("Content-Security-Policy",
                                       "default-src 'none'; frame-ancestors 'none'; base-uri 'none'")
            await send(message)

        await self.app(scope, receive, protected_send)
