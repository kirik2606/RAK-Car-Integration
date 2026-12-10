"""Bounded asynchronous cloud I/O. No redirects, no payload logging."""
import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json

import aiohttp

MAX_BODY = 1024 * 1024


class CloudError(Exception):
    def __init__(self, message, retry_after=0):
        super().__init__(message)
        self.retry_after = retry_after


class TokenRejected(CloudError):
    pass


class InvalidCredentials(CloudError):
    pass


class AccessDenied(CloudError):
    """Provider policy refusal, distinct from an expired token."""


def retry_delay(value):
    if not value:
        return 0
    try:
        return max(0, int(value))
    except (ValueError, TypeError):
        try:
            date = parsedate_to_datetime(value)
            return max(0, (date - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return 0


def check_status(status, headers):
    if status == 401:
        raise TokenRejected("Cloud rejected authentication")
    if status == 403:
        raise AccessDenied("Cloud refused access")
    if status == 429 or status == 503:
        delay = retry_delay(headers.get("Retry-After"))
        raise CloudError("Cloud temporarily unavailable", max(60, delay) if status == 429 else delay)
    if status != 200:
        raise CloudError("Unexpected cloud HTTP status")


class CloudHTTP:
    def __init__(self, session):
        self.session = session

    async def request(self, method, url, **kwargs):
        try:
            async with self.session.request(method, url, allow_redirects=False,
                                            timeout=aiohttp.ClientTimeout(total=15), **kwargs) as response:
                check_status(response.status, response.headers)
                body = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    body.extend(chunk)
                    if len(body) > MAX_BODY:
                        raise CloudError("Cloud response too large")
                try:
                    value = json.loads(body)
                except (ValueError, UnicodeError, RecursionError):
                    raise CloudError("Malformed cloud JSON") from None
                if not isinstance(value, dict):
                    raise CloudError("Unexpected cloud JSON shape")
                return value, response.headers
        except (aiohttp.ClientError, TimeoutError, OSError):
            raise CloudError("Cloud HTTP transport failed") from None

    async def connect(self, url, origin):
        # websockets handles the WSS protocol; disable redirects by rejecting
        # handshake redirect processing. A redirect is a protocol change, not a retry.
        from websockets.asyncio.client import connect
        from websockets.exceptions import InvalidStatus, WebSocketException

        class DirectConnect(connect):
            def process_redirect(self, exc):
                return exc

        try:
            return await DirectConnect(url, origin=origin, compression=None,
                                       open_timeout=15, close_timeout=5,
                                       max_size=MAX_BODY, ping_interval=20)
        except InvalidStatus as exc:
            check_status(exc.response.status_code, exc.response.headers)
            raise CloudError("WebSocket handshake failed") from None
        except (WebSocketException, TimeoutError, OSError):
            raise CloudError("Cloud WebSocket transport failed") from None
