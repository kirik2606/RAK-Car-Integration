"""Bounded asynchronous cloud I/O. No redirects, no payload logging."""
import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import time

import aiohttp

MAX_BODY = 1024 * 1024
# Process-local provider cooldown shared by config flow and all entries.
_retry_not_before = 0.0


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
        global _retry_not_before
        delay = retry_delay(headers.get("Retry-After"))
        delay = max(60, delay) if status == 429 else delay
        _retry_not_before = max(_retry_not_before, time.monotonic() + delay)
        raise CloudError("Cloud temporarily unavailable", delay)
    if status != 200:
        raise CloudError("Unexpected cloud HTTP status")


def require_cooldown_complete():
    remaining = _retry_not_before - time.monotonic()
    if remaining > 0:
        raise CloudError("Cloud cooldown active", remaining)


class CloudHTTP:
    def __init__(self, session, event_log=None):
        self.session = session
        self.event_log = event_log

    def _record_status(self, status):
        if self.event_log is not None:
            self.event_log.add("http_status", status=status)

    async def request(self, method, url, **kwargs):
        require_cooldown_complete()
        try:
            async with self.session.request(method, url, allow_redirects=False,
                                            timeout=aiohttp.ClientTimeout(total=15), **kwargs) as response:
                self._record_status(response.status)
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
        require_cooldown_complete()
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
            self._record_status(exc.response.status_code)
            check_status(exc.response.status_code, exc.response.headers)
            raise CloudError("WebSocket handshake failed") from None
        except (WebSocketException, TimeoutError, OSError):
            raise CloudError("Cloud WebSocket transport failed") from None
