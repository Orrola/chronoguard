"""Bound request bodies before FastAPI parses them."""

import asyncio
import json


class BoundedAPI:
    def __init__(self, app, *, maximum_bytes):
        self.app, self.maximum = app, maximum_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/v1/"):
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        started = False

        async def respond(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                message["headers"] = [*message["headers"], (b"cache-control", b"no-store"),
                                      (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer")]
            await send(message)

        async def reject(status, code, text):
            content = json.dumps({"error": {"code": code, "message": text, "fields": []}}).encode()
            await respond({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json")]})
            await respond({"type": "http.response.body", "body": content})

        async def dispatch(source):
            try:
                await self.app(scope, source, respond)
            except Exception:
                if not started:
                    await reject(500, "service_failure", "The workspace service could not complete the request.")
                else:
                    await send({"type": "http.response.body", "body": b""})

        if scope["method"] not in {"POST", "PUT", "PATCH", "DELETE"}:
            return await dispatch(receive)
        origin, host = headers.get(b"origin"), headers.get(b"host")
        if origin and origin not in {b"http://" + (host or b""), b"https://" + (host or b"")}:
            return await reject(403, "origin_rejected", "Requests must originate from this workspace.")
        if headers.get(b"sec-fetch-site") == b"cross-site":
            return await reject(403, "origin_rejected", "Requests must originate from this workspace.")
        body = bytearray()
        try:
            async with asyncio.timeout(10):
                while True:
                    part = await receive()
                    if part["type"] == "http.disconnect":
                        return
                    chunk = part.get("body", b"")
                    if len(body) + len(chunk) > self.maximum:
                        return await reject(413, "body_limit", "The request body exceeds the audit upload limit.")
                    body.extend(chunk)
                    if not part.get("more_body"):
                        break
        except TimeoutError:
            return await reject(408, "body_timeout", "The request body did not arrive in time.")
        if body and headers.get(b"content-type", b"").split(b";", 1)[0].strip().lower() != b"application/json":
            return await reject(415, "media_type", "Send a JSON request body.")
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        return await dispatch(replay)
