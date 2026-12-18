"""Bounded asynchronous cloud I/O. No redirects, no payload logging."""
import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import logging
import ssl
import time
from urllib.parse import urlsplit

import aiohttp

_LOGGER = logging.getLogger(__name__)
MAX_BODY = 1024 * 1024
# Process-local cooldown per provider, shared by its config flow and all
# entries. A provider's identity and API hosts share the same limit.
_retry_not_before = {}
_STARLINE_HOSTS = frozenset({"id.starline.ru", "developer.starline.ru"})


def _provider(url):
    host = urlsplit(url).hostname
    return "starline" if host in _STARLINE_HOSTS else host


class CloudError(Exception):
    def __init__(self, message, retry_after=0, *, status=None):
        super().__init__(message)
        self.retry_after = retry_after
        self.status = status

    def safe_detail(self):
        # Never pass a response, URL, server error text or exception repr to logs.
        known = {
            "Unknown application version", "Cloud authentication RPC failed",
            "Authentication response has no usable token", "Invalid connection negotiation",
            "Cloud rejected authentication", "Cloud refused access", "Cloud temporarily unavailable",
            "Unexpected cloud HTTP status", "Cloud cooldown active", "Cloud response too large",
            "Malformed cloud JSON", "Unexpected cloud JSON shape", "Cloud HTTP transport failed",
            "WebSocket handshake failed", "Cloud WebSocket transport failed",
            "Cloud authentication rejected",
        }
        message = self.args[0] if self.args and isinstance(self.args[0], str) else None
        detail = message if message in known else "Cloud error detail omitted"
        return f"{detail}; HTTP {self.status}" if type(self.status) is int and 100 <= self.status <= 599 else detail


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


def check_status(status, headers, provider=None):
    if status == 401:
        raise TokenRejected("Cloud rejected authentication", status=status)
    if status == 403:
        raise AccessDenied("Cloud refused access", status=status)
    if status == 429 or status == 503:
        delay = retry_delay(headers.get("Retry-After"))
        delay = max(60, delay) if status == 429 else delay
        _retry_not_before[provider] = max(_retry_not_before.get(provider, 0), time.monotonic() + delay)
        raise CloudError("Cloud temporarily unavailable", delay, status=status)
    if status != 200:
        raise CloudError("Unexpected cloud HTTP status", status=status)


def require_cooldown_complete(provider=None):
    remaining = _retry_not_before.get(provider, 0) - time.monotonic()
    if remaining > 0:
        raise CloudError("Cloud cooldown active", remaining)


class CloudHTTP:
    def __init__(self, session, event_log=None):
        self.session = session
        self.event_log = event_log
        self._ssl_context = None

    def _record_status(self, status):
        _LOGGER.debug("Tecel: HTTP response status %d", status)
        if self.event_log is not None:
            self.event_log.add("http_status", status=status)

    async def request(self, method, url, **kwargs):
        provider = _provider(url)
        require_cooldown_complete(provider)
        try:
            async with self.session.request(method, url, allow_redirects=False,
                                            timeout=aiohttp.ClientTimeout(total=15), **kwargs) as response:
                self._record_status(response.status)
                check_status(response.status, response.headers, provider)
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

    async def connect(self, url, origin, *, headers=None):
        provider = _provider(url)
        require_cooldown_complete(provider)
        # websockets handles the WSS protocol; disable redirects by rejecting
        # handshake redirect processing. A redirect is a protocol change, not a retry.
        from websockets.asyncio.client import connect
        from websockets.exceptions import InvalidStatus, WebSocketException

        class DirectConnect(connect):
            def process_redirect(self, exc):
                return exc

        try:
            # Loading default trust roots performs blocking filesystem IO.
            if self._ssl_context is None:
                self._ssl_context = await asyncio.to_thread(ssl.create_default_context)
            options = {"ssl": self._ssl_context}
            if headers is not None:
                options["additional_headers"] = {key: value for key, value in headers.items()
                                                 if key.lower() != "user-agent"}
                options["user_agent_header"] = headers.get("user-agent")
            return await DirectConnect(url, origin=origin, compression=None,
                                       **options,
                                       open_timeout=15, close_timeout=5,
                                       max_size=MAX_BODY, ping_interval=20)
        except InvalidStatus as exc:
            self._record_status(exc.response.status_code)
            check_status(exc.response.status_code, exc.response.headers, provider)
            raise CloudError("WebSocket handshake failed") from None
        except (WebSocketException, TimeoutError, OSError):
            raise CloudError("Cloud WebSocket transport failed") from None
