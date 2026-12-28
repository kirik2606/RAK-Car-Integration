"""RakCar monitoring client for Home Assistant."""
import asyncio
import json
from websockets.exceptions import ConnectionClosed
import urllib.parse
import logging
from typing import Optional, Dict, Any, Callable
import time
import hashlib
import base64
import random
from datetime import datetime, timezone
from dataclasses import dataclass, field
from uuid import uuid4

from .http_transport import CloudHTTP, CloudError, InvalidCredentials, TokenRejected, AccessDenied, retry_delay

from .protocol import RecordParser, ProtocolError
from .state_model import (TECEL_PHASE_AGE, TecelAutostartObservation, merge_state,
                          tecel_engine_running, tecel_exchange, tecel_stopped_for_start,
                          tecel_retained_stopped_for_start, tecel_manual_start_veto_updates,
                          TecelRetainedAttempt, TecelRetainedGroup, number_value, remote_start_whole)
from .schema_evidence import SchemaEvidence
from .capabilities import (COMMANDS, PRIMARY_COMMANDS, EXTRA_TARGETS, capability_status,
                           retained_primary_start_policy, retained_start_event_veto)
from .command_result import completion_outcome, explicit_rpc_refusal, refusal_status, rpc_failed
from .tecel_after_command import ReadWindow
from .tecel_split_telemetry import SplitTelemetry
from .event_log import EventLog

_LOGGER = logging.getLogger(__name__)
# Foreground-like subscription is only a bounded fallback, not polling.
# Tecel #12: the first WatchDevice selects the mode for the socket lifetime.
ACTIVE_REFRESH_SECONDS = 30
ACTIVE_ACK_TIMEOUT = 5
ACTIVE_SETUP_TIMEOUT = 10
ACTIVE_REFRESH_CHECK = .25
ACTIVE_RETRY_DELAY = 1
ACTIVE_REFRESH_ATTEMPTS = 3
MANUAL_WATCH_SETUP_WAIT = 10
MANUAL_WATCH_DATA_WAIT = 5


@dataclass(frozen=True)
class ActiveIntent:
    deadline: float
    permitted: Callable[[], bool]


@dataclass
class ActiveRefreshWindow:
    """One selected car, one auxiliary transport, one explicit inactivity deadline."""
    primary: object
    watched: tuple
    deadline: float
    intents: dict = field(default_factory=dict)
    task: asyncio.Task | None = None
    auxiliary: object | None = None
    acknowledged: bool = False
    attempts: int = 0
    reopen: bool = False
    watch_sent: asyncio.Event = field(default_factory=asyncio.Event)
    status_fields: set = field(default_factory=set)


class WatchSubscriptionDenied(ProtocolError):
    """A refused initial subscription cannot be used as an online session."""

def rpc_retry_after(result):
    return next((retry_delay(result[key]) for key in ("Retry-After", "retry_after", "retryAfter")
                 if isinstance(result, dict) and type(result.get(key)) in (int, str)), 0)


class RakCarClient:
    """Client for RakCar monitoring system."""

    def __init__(
        self,
        email: str,
        password: str,
        state_callback: Callable[[int, Dict[str, Any]], None],
        disconnect_callback: Callable[[], None] | None = None,
        *, session=None, auth_failed_callback=None, catalog_callback=None, allow_commands=False,
        client_data=None, availability_callback=None,
    ):
        """Initialize the client.

        Args:
            email: User email for authentication
            password: User password
            state_callback: Callback function for device state updates
        """
        self.login = email
        self.password = password
        self._state_callback = state_callback
        self._disconnect_callback = disconnect_callback or (lambda: None)
        self._parser = RecordParser()
        self._early_records = []
        self._session_discovered = False
        self._busy_devices = set()
        self.event_log = EventLog()
        self.stage = "idle"
        self.http = CloudHTTP(session, self.event_log)
        self._auth_failed_callback = auth_failed_callback or (lambda: None)
        self._catalog_callback = catalog_callback or (lambda devices: None)
        self._auth_lock = asyncio.Lock()
        self.allow_commands = allow_commands
        self.schema_evidence = SchemaEvidence()
        self.field_observed_monotonic = {}
        self.watch_invocation_id = None
        self.watch_confirmed = False
        self.field_observed_at = {}
        self._tecel_autostart = {}
        self._tecel_timer_observed = {}
        self._timer_phase_veto = set()
        self._active_timers = {}
        self._pending_timers = {}
        self._extend_veto = set()
        # Consumed retained Start is not rearmed by the watch ACK or a cached
        # replay on this or a later socket in the same running integration.
        self._retained_start_attempts = {}
        self._retained_start_baseline = {}
        self._retained_start_groups = {}
        self._retained_start_veto = {}
        # Explicit telemetry vetoes live beyond repaint/receipt expiry and
        # reconnects within this same provider account binding.
        self._manual_start_safety = {}
        self._manual_veto_clock = {}
        self._availability_callback = availability_callback
        self._availability_ticks = {}
        self._manual_start_watermark = {}
        self._manual_start_generation = {}
        self._manual_start_retry_at = {}
        self.received_events = 0
        self.command_attempts = 0
        self.command_completed = 0
        self.command_acknowledged = 0
        self.command_response_shapes = {}
        self.command_unknown = 0
        self.command_rejected = 0
        self.access_denied = False
        self.last_ack_seconds = None
        self.reconnect_count = 0

        self.base_url = "https://services.tecel.ru"
        self.passport_base = f"{self.base_url}/prod/passport"
        self.passport_url = f"{self.passport_base}/api"
        self.hub_url = f"{self.base_url}/prod/das/Control"
        self.ws_url = "wss://services.tecel.ru/prod/das/Control"
        self.client_data = {"AppName": "RAK Car Integration"}
        if client_data is not None:
            self.client_data.update(client_data)
        version = self.client_data.get("AppVersion")
        self.user_agent = "RAK-Car-Integration" + (f"/{version}" if version else "")

        self.auth_token: Optional[str] = None
        self.connection_id: Optional[str] = None
        self.websocket = None
        self.running = False
        self.reconnect_attempts = 0
        self.reconnect_delay = 5
        self.invocation_counter = 0
        self.devices = []
        self.device_states = {}
        self.last_auth_time = 0
        self.auth_validity_hours = 12
        self.last_message_time = 0
        self.last_event_time = 0
        self.message_timeout = 60

        self.ping_interval = 15

        # Event to signal when devices are ready
        self.devices_ready = asyncio.Event()

        # Track pending command invocations
        self.pending_invocations: Dict[str, asyncio.Future] = {}
        self._post = {}
        self._post_sends = set()
        self._post_guards = {}
        self._command_pending_cache = {}
        self._retired_cache = {}  # read-only refusals can arrive after command supersession
        self._cache_denied_devices = set()
        self._event_denied_commands = {}
        self._manual_watch_lock = asyncio.Lock()
        # No arbitrary vehicle IDs: at most one auxiliary session per member
        # of the authenticated catalog. Concurrent requests for A and B do
        # not change each other's subscription or deadline.
        self._active_refreshes = {}
        # A sent command with an unresolved ACK owns only its own intent.
        # Keep the invocation binding through its bounded wake deadline.
        self._command_wake_receipts = {}
        self._manual_cache_failed = False
        self._active_retry_at = 0.0
        self._cache_rate_limit_until = 0.0
        self._stopped = False
        self._active_denied = False
        self._manual_cache_device = None
        self._manual_watch_task = None
        self._manual_watch_invocation = None
        self._cache_windows = {}
        self._watch_replays = {}
        self._manual_delivery = None
        self._split = {}
        self._manual_watch_replay_until = 0.0
        self._command_watch_replay_until = 0.0
        self._initial_watch_not_before = 0.0

        # Track GetDevices invocation id to detect its response
        self.get_devices_invocation_id: Optional[str] = None

        # App version (fetched once at startup)
        self.app_version: Optional[str] = None
        # Frontend web version (from passport.js?v=X.X.XXX)
        self.frontend_version: Optional[str] = None

    def _get_fingerprint_token(self):
        # Existing protocol fields; not a claim about a public supported API.
        data = {
            "VTokenKey": "x-vtoken",
            "FingerPrint": hashlib.md5("browser_fingerprint".encode()).hexdigest(),
            "UniqId": "mit9hov5mit9hov6mit9hov7mit9hov8",
            "AppVersion": self.app_version,
            "Service": "",
        }
        return base64.b64encode(json.dumps(data).encode()).decode()

    async def authenticate(self):
        async with self._auth_lock:
            if self.check_auth_validity():
                return True
            self.event_log.add("auth_started")
            _LOGGER.info("Tecel: Passport authentication started")
            if not self.app_version:
                self.stage = "version"
                data, _ = await self.http.request("GET", self.passport_base + "/version_data")
                version = data.get("app_version")
                if not isinstance(version, str) or not version or len(version) > 64:
                    raise CloudError("Unknown application version")
                self.app_version = version
                self.event_log.add("version_ok", stage=self.stage)
                _LOGGER.info("Tecel: Passport version discovery succeeded")
            headers = {
                "content-type": "application/json",
                "user-agent": self.user_agent,
                "x-vtoken": self._get_fingerprint_token(),
            }
            def payload(method, params):
                return {"jsonrpc": "2.0", "id": int(time.time() * 1000),
                        "method": method, "params": params}
            check = payload("CheckLogin", {"login": self.login, "language_code": "EN"})
            auth = payload("Authorization", {"login": self.login, "password": self.password,
                                              "forever": True, "language_code": "EN"})
            try:
                self.stage = "check_login"
                checked, _ = await self.http.request("POST", self.passport_url, headers=headers, json=check)
                if checked.get("error"):
                    self._auth_error(checked)
                self.event_log.add("check_login_ok", stage=self.stage)
                _LOGGER.info("Tecel: CheckLogin succeeded")
                self.stage = "authorization"
                result, response_headers = await self.http.request(
                    "POST", self.passport_url, headers=headers, json=auth
                )
            except TokenRejected as exc:
                raise InvalidCredentials("Cloud authentication rejected") from exc
            if result.get("error"):
                self._auth_error(result)
            body = result.get("result")
            token = response_headers.get("x-atoken")
            if not token and isinstance(body, dict):
                token = body.get("atoken")
            # A session ID is not a proven access token; do not guess.
            if not isinstance(token, str) or not token or len(token) > 16384:
                raise CloudError("Authentication response has no usable token")
            self.auth_token = token
            self.last_auth_time = time.monotonic()
            self.event_log.add("auth_ok", stage=self.stage)
            _LOGGER.info("Tecel: authorization succeeded")
            return True

    def _auth_error(self, result):
        error = result.get("error")
        if isinstance(error, dict) and error.get("message") == "versionError":
            self.app_version = None
        # Unknown RPC error is not necessarily a bad password.
        raise CloudError("Cloud authentication RPC failed")

    def check_auth_validity(self) -> bool:
        """Check if we need to re-authenticate."""
        if not self.auth_token:
            return False

        hours_since_auth = (time.monotonic() - self.last_auth_time) / 3600
        if hours_since_auth > self.auth_validity_hours:
            _LOGGER.debug("Cloud operation detail omitted")
            return False

        return True

    def _create_auth_payload(self) -> Dict[str, Any]:
        return {
            "Type": 23752416,
            "Atoken": self.auth_token,
            "ClientData": dict(self.client_data),
            "Lang": "ru"
        }

    def _get_headers(self) -> Dict[str, str]:
        auth_payload = json.dumps(self._create_auth_payload())
        return {
            'accept': '*/*',
            'authorization': f'Bearer {auth_payload}',
            'user-agent': self.user_agent,
            'x-signalr-user-agent': self.user_agent + ' (SignalR JSON protocol/1)'
        }

    async def _negotiate_token(self):
        data, _ = await self.http.request(
            "POST", self.hub_url + "/negotiate?negotiateVersion=1", headers=self._get_headers())
        token = data.get("connectionToken")
        if not isinstance(token, str) or not token or len(token) > 16384:
            raise CloudError("Invalid connection negotiation")
        return token

    async def _open_socket(self, token):
        params = urllib.parse.urlencode({"id": token})
        return await self.http.connect(
            self.ws_url + "?" + params, self.base_url, headers=self._get_headers())

    def _cleanup_pending_invocations(self):
        """Cancel all pending invocations (called on disconnect/reconnect)."""
        if self.pending_invocations:
            _LOGGER.debug("Cloud operation detail omitted")
            for invocation_id, future in self.pending_invocations.items():
                if not future.done():
                    future.set_result({
                        "success": False,
                        "error": "Connection lost"
                    })
            self.pending_invocations.clear()

    async def connect_websocket(self):
        self._cleanup_pending_invocations()
        # The provider supplied the DAS base; Control is the actual hub.
        # Restore normal SignalR negotiation now that the route is confirmed.
        try:
            self.stage = "negotiate"
            self.connection_id = await self._negotiate_token()
            self.event_log.add("negotiate_ok", stage=self.stage)
            self.stage = "websocket"
            self.websocket = await self._open_socket(self.connection_id)
        except TokenRejected:
            self.auth_token = None
            raise
        self.event_log.add("socket_connected", stage=self.stage)
        _LOGGER.info("Tecel: WebSocket connected")
        # Do not delete a server-side connection on conflict without proving ownership.
        return True

    async def send_handshake(self):
        self.stage = "handshake"
        handshake = {"protocol": "json", "version": 1}
        await self.websocket.send(json.dumps(handshake) + '\x1e')
        _LOGGER.info("Handshake sent")

    async def receive_handshake_response(self) -> bool:
        """Read a handshake and preserve any following records."""
        self._parser = RecordParser()
        self._early_records = []
        try:
            async with asyncio.timeout(10):
                while True:
                    records = self._parser.feed(await self.websocket.recv())
                    if records:
                        if records[0] != {}:
                            return False
                        self._early_records = records[1:]
                        self.event_log.add("handshake_ok", stage=self.stage)
                        _LOGGER.info("Tecel: SignalR handshake succeeded")
                        return True
        except (TimeoutError, ProtocolError, CloudError, ConnectionClosed):
            return False

    async def send_ping(self):
        ping_msg = {"type": 6}
        await self.websocket.send(json.dumps(ping_msg) + '\x1e')
        _LOGGER.debug("Ping sent")

    async def get_devices(self):
        self.stage = "discovery"
        self.event_log.add("discovery_sent", stage=self.stage)
        self.invocation_counter += 1
        self.get_devices_invocation_id = str(self.invocation_counter)
        request = {
            "type": 1,
            "invocationId": self.get_devices_invocation_id,
            "target": "GetDevices",
            "arguments": [{"registrations": True, "custom_fields": True, "possible_commands": True}]
        }
        await self.websocket.send(json.dumps(request, ensure_ascii=False) + '\x1e')
        _LOGGER.debug("Cloud operation detail omitted")

    async def watch_devices(self, device_ids):
        self.stage = "watch"
        self.event_log.add("watch_sent", stage=self.stage, count=len(device_ids))
        self.invocation_counter += 1
        self.watch_invocation_id = str(self.invocation_counter)
        request = {
            "type": 1,
            "invocationId": self.watch_invocation_id,
            "target": "WatchDevice",
            "arguments": [{"device_ids": device_ids, "keep_offline": True}]
        }
        self._initial_watch_not_before = time.monotonic() + 10
        await asyncio.wait_for(self.websocket.send(json.dumps(request, ensure_ascii=False) + '\x1e'), 5)
        _LOGGER.debug("Cloud operation detail omitted")

    def vehicle_refresh_supported(self, device_id):
        return (not self._stopped and type(device_id) is int and self._transport_open(self.websocket)
                and self.watch_confirmed and self._session_discovered and not self.access_denied
                and any(d["device_id"] == device_id for d in self.devices))

    async def async_request_vehicle_refresh(self, device_id, authorize):
        if not self.vehicle_refresh_supported(device_id) or not callable(authorize) or authorize() is not True:
            return "unavailable"
        now = time.monotonic()
        if device_id in self._cache_denied_devices:
            return "unavailable"
        if now < self._cache_rate_limit_until:
            return "deferred"
        socket = self.websocket
        watched = tuple(d["device_id"] for d in self.devices)

        # The explicit action owns a wake window independent of the cache
        # read gate; it must not wait for a cached response or a prior post
        # command plan. Existing confirmed selected-car wakes just renew.
        wake = self._queue_active_refresh(device_id, socket, authorize)
        window = self._active_refreshes.get(device_id) if wake else None
        if (wake == "reused" and window is not None
                and window.status_fields == {"guard", "ignition_switch"}):
            # This exact Watch already delivered both headline states. A
            # renewed idle window is not a new subscription or a new snapshot.
            return wake
        if (self._manual_watch_task is not None or
                (self._manual_watch_invocation is not None and now < self._manual_watch_replay_until)):
            return wake or ("reused" if self._manual_cache_device == device_id else "deferred")
        if (now < max(self._cache_windows.get(device_id, (0,))[0], self._initial_watch_not_before)
                or device_id in self._post
                or self.watch_invocation_id is not None or self._busy_devices):
            return wake or "deferred"
        self._manual_cache_device = device_id
        delivery = asyncio.Event() if window is not None else None
        if delivery is not None:
            self._manual_delivery = (device_id, socket, delivery)
        self._manual_watch_task = asyncio.create_task(self._run_manual_watch(
            device_id, socket, watched, authorize, window=window, delivery=delivery))
        return wake or "accepted"

    async def _run_manual_watch(self, device_id, socket, watched, authorize, *, window=None, delivery=None):
        try:
            async with self._manual_watch_lock:
                # Tecel #13: WatchDevice broadcasts the cached snapshot itself.
                # Give the selected primary subscription time to receive useful
                # data; only a missed delivery needs a separate cached read.
                if window is not None and delivery is not None:
                    try:
                        async with asyncio.timeout(MANUAL_WATCH_SETUP_WAIT):
                            await window.watch_sent.wait()
                    except TimeoutError:
                        pass
                    if window.watch_sent.is_set():
                        try:
                            async with asyncio.timeout(MANUAL_WATCH_DATA_WAIT):
                                await delivery.wait()
                        except TimeoutError:
                            pass
                    if delivery.is_set():
                        self.event_log.add("manual_watch_push_received")
                        return
                if (self.websocket is not socket or device_id in self._cache_denied_devices
                        or not self.vehicle_refresh_supported(device_id)
                        or watched != tuple(d["device_id"] for d in self.devices)
                        or time.monotonic() < max(self._cache_rate_limit_until, self._cache_windows.get(device_id, (0,))[0], self._initial_watch_not_before)
                        or device_id in self._post or self.watch_invocation_id is not None
                        or self._busy_devices or authorize() is not True):
                    return
                # The fast path remains a separately bounded scoped read.
                # Preserve the replay boundary even during the active window;
                # a cache response is not evidence of a new vehicle state.
                self.invocation_counter += 1
                invocation = str(self.invocation_counter)
                self._manual_watch_invocation = invocation
                self._manual_cache_failed = False
                deadline = time.monotonic() + 10
                self._manual_watch_replay_until = deadline
                self._cache_windows[device_id] = (deadline, datetime.now(timezone.utc))
                self._pending_timers.pop(device_id, None)
                request = {"type": 1, "invocationId": invocation, "target": "RequestCachedState",
                           "arguments": [{"device_id": device_id}]}
                # Use the same bounded socket send as the original watch.
                async with asyncio.timeout(5):
                    await socket.send(json.dumps(request) + "\x1e")
        except (TimeoutError, OSError, CloudError, ConnectionClosed):
            self._manual_watch_invocation = None
        except Exception as exc:
            self._manual_watch_invocation = None
            _LOGGER.debug("Manual watch unavailable (%s)", type(exc).__name__)
        finally:
            if self._manual_delivery is not None and self._manual_delivery[2] is delivery:
                self._manual_delivery = None
            self._manual_watch_task = None

    def _read_replay(self, device_id):
        # Active WatchDevice itself can replay cached values, separately from
        # explicit read quotas. Do not extend the post-command read cooldown.
        return max(self._cache_windows.get(device_id, (0, None)),
                   self._watch_replays.get(device_id, (0, None)), key=lambda window: window[0])

    @staticmethod
    def _transport_open(socket):
        # websockets reports transport closure through state/close_code or
        # recv() raising. Test doubles additionally expose a closed boolean.
        return (socket is not None and getattr(socket, "closed", False) is not True
                and getattr(socket, "close_code", None) is None
                and getattr(getattr(socket, "state", None), "name", "OPEN") == "OPEN")

    def _discard_active_intent(self, window, key):
        window.intents.pop(key, None)
        receipt = self._command_wake_receipts.get(key)
        if (receipt is not None and receipt[1] is window
                and time.monotonic() >= receipt[2]):
            self._command_wake_receipts.pop(key, None)
        # Keep a not-yet-expired invocation even when its wake failed or was
        # closed. A late typed provider throttle still governs this account.

    def _active_intents_live(self, window):
        now = time.monotonic()
        for key, intent in tuple(window.intents.items()):
            try:
                allowed = now < intent.deadline and intent.permitted() is True
            except Exception:
                allowed = False
            if not allowed:
                self._discard_active_intent(window, key)
        if not window.intents:
            return False
        # The newest *remaining authorized* action owns the deadline. A
        # refusal or revoked intent never erases an independent valid one.
        window.deadline = max(intent.deadline for intent in window.intents.values())
        return True

    def _active_admitted(self, device_id, window):
        return (self.running and self.websocket is window.primary and not self._active_denied
                and self.watch_invocation_id is None and self.vehicle_refresh_supported(device_id)
                and device_id not in self._cache_denied_devices
                and tuple(d["device_id"] for d in self.devices) == window.watched
                and time.monotonic() >= self._cache_rate_limit_until
                and self._active_intents_live(window))

    def _settle_command_wake(self, invocation, refused):
        receipt = self._command_wake_receipts.pop(invocation, None)
        if receipt is None:
            return
        device_id, window, expires = receipt
        if (time.monotonic() >= expires or self._active_refreshes.get(device_id) is not window
                or window.primary is not self.websocket):
            return
        intent = window.intents.pop(invocation, None)
        if intent is not None and not refused:
            # Successful or ambiguous ACK does not restart the idle timer.
            # Collapse settled outcomes to the newest such original action.
            old = window.intents.get("settled_command")
            if old is None or old.deadline < intent.deadline:
                window.intents["settled_command"] = intent
        self._active_intents_live(window)

    def _record_active_intent(self, device_id, window, permitted, deadline, invocation):
        key = invocation if invocation is not None else "manual"
        window.intents[key] = ActiveIntent(deadline, permitted)
        if invocation is not None:
            self._command_wake_receipts[invocation] = device_id, window, deadline
        self._active_intents_live(window)

    def _queue_active_refresh(self, device_id, socket, permitted, *, invocation=None):
        if (not self.running or socket is not self.websocket or self._active_denied
                or not self.vehicle_refresh_supported(device_id)
                or self.watch_invocation_id is not None or device_id in self._cache_denied_devices
                or time.monotonic() < self._cache_rate_limit_until
                or not callable(permitted) or permitted() is not True):
            return None
        now = time.monotonic()
        self._command_wake_receipts = {key: receipt for key, receipt in self._command_wake_receipts.items()
                                       if receipt[2] > now and receipt[1].primary is socket}
        watched = tuple(d["device_id"] for d in self.devices)
        window = self._active_refreshes.get(device_id)
        if window is not None and window.task is not None and not window.task.done():
            # Never revive an expired, closing, differently bound socket by
            # telling ourselves it is subscribed. Its worker closes before
            # reconnecting. A genuine subscribed connection needs no new Watch.
            if window.primary is not socket:
                return None  # Fence the old primary. Its teardown owns this auxiliary socket.
            window.reopen |= (not self._active_intents_live(window) or window.watched != watched)
            if window.watched != watched:
                for key in tuple(window.intents):
                    self._discard_active_intent(window, key)
                window.watched = watched
            self._record_active_intent(device_id, window, permitted, now + ACTIVE_REFRESH_SECONDS, invocation)
            window.attempts = 0
            self.event_log.add("active_refresh_renewed")
            return ("reused" if window.acknowledged and not window.reopen
                    and self._transport_open(window.auxiliary) else "accepted")
        if self._active_retry_at >= now + ACTIVE_REFRESH_SECONDS:
            return None  # The provider's actual Retry-After outlives this explicit request.
        window = ActiveRefreshWindow(socket, watched, now + ACTIVE_REFRESH_SECONDS)
        self._active_refreshes[device_id] = window
        self._record_active_intent(device_id, window, permitted, window.deadline, invocation)
        window.task = asyncio.create_task(self._run_active_refresh(device_id, window))
        return "accepted"

    async def _run_active_refresh(self, device_id, window):
        # All retry/renewal state is local to this exact selected car and
        # original primary generation. Never process EventObject or send an actuator here.
        try:
            while self._active_admitted(device_id, window) and window.attempts < ACTIVE_REFRESH_ATTEMPTS:
                delay = self._active_retry_at - time.monotonic()
                if delay > 0:
                    # Only new connections are delayed by a temporary HTTP
                    # failure; an unrelated already subscribed car stays live.
                    await asyncio.sleep(min(delay, window.deadline-time.monotonic(), ACTIVE_REFRESH_CHECK))
                    continue
                window.reopen = False
                window.attempts += 1
                outcome = await self._active_connection(device_id, window)
                if outcome == "refused" or not self._active_admitted(device_id, window):
                    break
                if window.attempts >= ACTIVE_REFRESH_ATTEMPTS:
                    break
                # A physically closed old socket is the prerequisite to any new one.
                # This is bounded recovery of the subscription, not another user action.
                self.event_log.add("active_refresh_retry", count=window.attempts)
                remaining = window.deadline - time.monotonic()
                if remaining > 0:
                    await asyncio.sleep(min(remaining, ACTIVE_RETRY_DELAY * max(1, window.attempts)))
        finally:
            for key in tuple(window.intents):
                self._discard_active_intent(window, key)
            if self._active_refreshes.get(device_id) is window:
                self._active_refreshes.pop(device_id, None)

    async def _active_connection(self, device_id, window):
        auxiliary = None
        outcome = "retry"
        def admitted():
            return not window.reopen and self._active_admitted(device_id, window)
        def budget(limit=ACTIVE_ACK_TIMEOUT):
            return min(limit, max(0, window.deadline-time.monotonic()))
        try:
            if not admitted():
                return "ended"
            async with asyncio.timeout(budget(ACTIVE_SETUP_TIMEOUT)):
                token = await self._negotiate_token()
                if not admitted() or time.monotonic() < self._active_retry_at:
                    return "ended"
                auxiliary = await self._open_socket(token)
            window.auxiliary = auxiliary
            parser = RecordParser()
            async with asyncio.timeout(budget()):
                if not admitted():
                    return "ended"
                await auxiliary.send(json.dumps({"protocol": "json", "version": 1}) + "")
                records = []
                while not records:
                    records = parser.feed(await auxiliary.recv())
                if records[0] != {} or any(r.get("type") == 7 for r in records[1:]):
                    raise ProtocolError("Wake handshake failed")
            if not admitted() or not self._transport_open(auxiliary):
                return "ended"
            invocation = "1"  # This is a new, distinct socket.
            async with asyncio.timeout(budget()):
                self.event_log.add("active_refresh_sent")
                if "manual" in window.intents:
                    self._watch_replays[device_id] = (time.monotonic() + 10, datetime.now(timezone.utc))
                window.status_fields.clear()
                window.watch_sent.set()
                await auxiliary.send(json.dumps({"type": 1, "invocationId": invocation,
                    "target": "WatchDevice", "arguments": [
                        {"device_ids": [device_id], "keep_offline": False}]}) + "")
            ack_due = asyncio.get_running_loop().time() + ACTIVE_ACK_TIMEOUT
            next_ping = time.monotonic() + self.ping_interval
            while admitted():
                if not self._transport_open(auxiliary):
                    raise OSError("Wake socket not open")
                remaining = window.deadline - time.monotonic()
                left = ack_due - asyncio.get_running_loop().time()
                if not window.acknowledged and left <= 0:
                    raise TimeoutError
                if window.acknowledged and time.monotonic() >= next_ping:
                    # SignalR keepalive only, needed when new actions extend
                    # the connection beyond its usual 30s. Not a data request.
                    async with asyncio.timeout(budget()):
                        await auxiliary.send(json.dumps({"type": 6}) + "")
                    next_ping = time.monotonic() + self.ping_interval
                wait = min(ACTIVE_REFRESH_CHECK, remaining,
                           left if not window.acknowledged else ACTIVE_REFRESH_CHECK)
                if wait <= 0:
                    break
                try:
                    async with asyncio.timeout(wait):
                        records = parser.feed(await auxiliary.recv())
                except TimeoutError:
                    continue
                for frame in records:
                    if frame.get("type") == 7:
                        if self._reject_active_refresh(frame, False) or frame.get("allowReconnect") is False:
                            self.event_log.add("active_refresh_rejected")
                            return "refused"
                        raise ProtocolError("Wake socket closed")
                    if (not window.acknowledged and frame.get("type") == 3
                            and frame.get("invocationId") == invocation):
                        result = frame.get("result")
                        if self._reject_active_refresh(result, rpc_failed(result, frame.get("error"))):
                            self.event_log.add("active_refresh_rejected")
                            return "refused"
                        window.acknowledged = True
                        self.event_log.add("active_refresh_ack")
                # All other frames (including EventObject) are discarded.
            if time.monotonic() >= window.deadline:
                self.event_log.add("active_refresh_expired")
            outcome = "ended"
        except (TokenRejected, AccessDenied, InvalidCredentials):
            self._active_denied = True
            self.event_log.add("active_refresh_rejected")
            outcome = "refused"
        except CloudError as exc:
            if exc.status in (401, 403, 429):
                self._reject_active_refresh({"status": exc.status, "retryAfter": int(exc.retry_after)}, True)
                self.event_log.add("active_refresh_rejected")
                outcome = "refused"
            else:
                self._active_retry_at = max(self._active_retry_at, time.monotonic() + exc.retry_after)
                self.event_log.add("active_refresh_uncertain")
        except (TimeoutError, OSError, ProtocolError, ConnectionClosed):
            self.event_log.add("active_refresh_uncertain")
        except Exception as exc:
            _LOGGER.debug("Active refresh unavailable (%s)", type(exc).__name__)
            self.event_log.add("active_refresh_uncertain")
        finally:
            window.acknowledged = False
            window.watch_sent.clear()
            if auxiliary is not None:
                try:
                    await asyncio.wait_for(auxiliary.close(), 5)
                except (Exception, asyncio.CancelledError) as exc:
                    # An uncertain close fences all further auxiliary sockets.
                    self._active_denied = True
                    transport = getattr(auxiliary, "transport", None)
                    if transport is not None:
                        transport.abort()
                    self.event_log.add("active_refresh_uncertain")
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                else:
                    self.event_log.add("active_refresh_closed")
            window.auxiliary = None
        return outcome

    def _reject_active_refresh(self, result, failed, *, cache_device=None):
        """Do not escalate a cache or active subscription refusal."""
        status = refusal_status(result)
        if not failed and status is None:
            return False
        if status in {"401", "403"}:
            if cache_device is not None:
                # Scope is the exact read that was denied. Device commands or
                # siblings cannot be denied (nor granted) by this response.
                self._cache_denied_devices.add(cache_device)
            else:
                self._active_denied = True
        elif status == "429":
            supplied = rpc_retry_after(result)
            self._cache_rate_limit_until = max(self._cache_rate_limit_until, time.monotonic() + max(300, supplied))
            self._active_retry_at = max(self._active_retry_at, self._cache_rate_limit_until)
        return True

    command_session_independent = True
    tecel_autostart_phase_supported = True
    vehicle_refresh_resets_idle = True

    def command_availability_reason(self, device_id, command, *, manual=False, retained_start=False):
        if not self.allow_commands:
            return "disabled"
        if command not in COMMANDS:
            return "unsupported_command"
        if command == "AutolaunchExtend" and device_id in self._extend_veto:
            return "provider_action_denied"
        if self._stopped or self.access_denied or not self.watch_confirmed or not self._session_discovered or self.websocket is None:
            return "subscription_unavailable"
        if device_id in self._busy_devices:
            return "busy"
        # Vehicle session state is telemetry, not a command permission.
        # Both ordinary and manual calls retain all cloud and provider checks.
        device = next((d for d in self.devices if d["device_id"] == device_id), None)
        if device is None:
            return "device_not_discovered"
        permissions = device.get("permissions")
        if isinstance(permissions, dict) and permissions.get("Control") is False:
            return "control_denied"
        if command in self._event_denied_commands.get(device_id, ()):
            return "provider_action_denied"
        if retained_start and command == "AutolaunchOn" and device_id in self._retained_start_veto:
            return self._retained_start_veto[device_id]
        reason = capability_status(device.get("possible_commands"), command)
        # New actions require affirmative model/account capability evidence.
        if command in EXTRA_TARGETS and reason != "allowed":
            return "extra_capability_unconfirmed"
        if reason in {"allowed", "server_authorization_required"}:
            unavailable = self._tecel_autostart_guard(device_id, command)
            if (retained_start and command == "AutolaunchOn" and unavailable == "engine_off_unconfirmed"
                    and retained_primary_start_policy(device, reason) and self._tecel_retained_start(device_id)):
                return "allowed_retained_start"
            if unavailable is not None:
                return unavailable
        return reason

    def manual_tecel_start_reason(self, device_id):
        if not self.vehicle_refresh_supported(device_id) or not self.allow_commands:
            return "manual_start_cloud_unavailable"
        # Unlike autonomous paths, this lane consumes each explicit veto in
        # its own stamped ledger, also for delayed independent fragments.
        if device_id in self._busy_devices:
            return "busy"
        device = next(d for d in self.devices if d["device_id"] == device_id)
        permissions = device.get("permissions")
        if isinstance(permissions, dict) and "Control" in permissions and permissions["Control"] is not True:
            return "control_denied"
        if "AutolaunchOn" in self._event_denied_commands.get(device_id, ()):
            return "provider_action_denied"
        restriction = self._retained_start_veto.get(device_id)
        if restriction:
            return restriction
        if not retained_primary_start_policy(
                device, capability_status(device.get("possible_commands"), "AutolaunchOn")):
            return "retained_capability_unconfirmed"
        # A previous send suppresses double taps, not a NEW human request forever.
        # The receipt remains intact for ordinary/automated requests. No network
        # I/O or command replay happens on expiry; generation is minted on demand.
        attempt = self._retained_start_attempts.get(device_id)
        if attempt is not None and time.monotonic() < attempt.human_retry_at:
            return "manual_start_in_progress"
        if time.monotonic() < self._manual_start_retry_at.get(device_id, 0):
            return "manual_start_cooldown"
        facts = self._manual_start_safety.get(device_id, {})
        return next(iter(facts.values()), "manual_start_provider_authorized")

    def _notify_human_availability(self, device_id, deadline):
        """One local UI redraw at the existing wait deadline, never a provider request."""
        if self._availability_callback is None:
            return
        old = self._availability_ticks.pop(device_id, None)
        if old is not None:
            old.cancel()
        def finish():
            self._availability_ticks.pop(device_id, None)
            self._availability_callback()
        self._availability_ticks[device_id] = asyncio.get_running_loop().call_later(
            max(0, deadline - time.monotonic()), finish)

    def manual_tecel_start_generation(self, device_id):
        """For an explicit human action only; return a local, device-bound generation."""
        if self.manual_tecel_start_reason(device_id) != "manual_start_provider_authorized":
            self._manual_start_generation.pop(device_id, None)
            return None
        return self._manual_start_generation.setdefault(device_id, str(uuid4()))

    async def send_manual_tecel_start(self, device_id, generation, gateway_authorized=None):
        """One confirmed Start. Missing telemetry is not a permission grant or denial."""
        if not isinstance(generation, str) or not generation:
            return False
        return await self.send_command(device_id, "AutolaunchOn", manual_tecel_generation=generation,
                                       gateway_authorized=gateway_authorized)

    def retained_start_diagnostic(self, device_id):
        """Stable reason only. No raw fields, proof IDs, credentials or command dispatch."""
        reason = self.command_availability_reason(device_id, "AutolaunchOn", retained_start=True)
        if reason == "engine_off_unconfirmed":
            # 'connected' and the exchange clock also appear during ConnectFailed.
            # Neither constitutes a recovery report from the vehicle.
            if self.device_states.get(device_id, {}).get("connection_state") == "ConnectFailed":
                return "provider_connection_failed"
            device = next((d for d in self.devices if d["device_id"] == device_id), None)
            if device and not retained_primary_start_policy(
                    device, capability_status(device.get("possible_commands"), "AutolaunchOn")):
                return "retained_capability_unconfirmed"
        return reason

    def retained_manual_start_ready(self, device_id):
        """Exact Gateway opt-in; never an assertion of physical execution."""
        return (self.command_availability_reason(device_id, "AutolaunchOn", retained_start=True)
                == "allowed_retained_start")

    def retained_manual_start_proof(self, device_id):
        return self._retained_start_baseline[device_id][1] if self.retained_manual_start_ready(device_id) else None

    async def send_retained_manual_start(self, device_id, proof_generation):
        """One exact retained Start; neither command nor proof may be replaced."""
        return await self.send_command(device_id, "AutolaunchOn",
                                       retained_start=True, proof_generation=proof_generation)

    def _tecel_retained_start(self, device_id):
        if device_id in self._retained_start_attempts or device_id not in self._retained_start_baseline:
            return False
        return self._tecel_retained_off_fields(device_id)

    def _tecel_retained_off_fields(self, device_id):
        state = self.device_states.get(device_id, {})
        observed = self.field_observed_monotonic.get(device_id, {})
        phase = self._tecel_autostart.get(device_id)
        now = time.monotonic()
        # A registered, explicitly permitted command may ask the alarm to
        # start. Require a coherent retained OFF state and positive readiness.
        phase_at = observed.get("remote_start_phase", 0)
        if (phase is None or phase.phase != "off"
                or state.get("autolaunch") != "EnabledNormalStop"
                or state.get("remote_start_phase") != "off" or state.get("remote_start") is not False
                or not 0 < phase_at <= now or observed.get("remote_start") != phase_at
                or state.get("autolaunch_ready") != "On"
                or not 0 < observed.get("autolaunch_ready", 0) <= now):
            return False
        return tecel_retained_stopped_for_start(state, observed, now)

    def _tecel_autostart_guard(self, device_id, command):
        split = self._split.get(device_id)
        if split and (veto := split.contradiction(command)):
            return veto
        if command not in ("AutolaunchOn", "AutolaunchOff"):
            return None
        observation = self._tecel_autostart.get(device_id)
        now = time.monotonic()
        observed = self.field_observed_monotonic.get(device_id, {})
        phase_at = observed.get("remote_start_phase", 0)
        if command == "AutolaunchOff":
            if split and "autolaunch" in split.late:
                raw, stamp, original_at = split.late["autolaunch"]
                # This display fragment cannot itself authorize a stop. A native
                # session/timer validated for its exact exchange may. Count its
                # age from the original sample, never the later callback.
                if (raw != "EnabledStarted" or observation is None or observation.exchange != stamp
                        or self.active_timer_sample(device_id) is None):
                    return "remote_start_unconfirmed"
                phase_at = original_at
            # Never offer to stop a manually running engine or a stale session.
            return (None if observation is not None and observation.phase == "on"
                    and 0 < phase_at <= now and now-phase_at < TECEL_PHASE_AGE
                    else "remote_start_unconfirmed")
        if time.monotonic() < self._manual_start_retry_at.get(device_id, 0):
            return "manual_start_cooldown"
        attempt = self._retained_start_attempts.get(device_id)
        if attempt is not None and not 0 < attempt.fresh_off_at <= now < attempt.fresh_off_at + TECEL_PHASE_AGE:
            return "retained_start_already_attempted"
        if observation is not None and observation.phase != "off":
            return "remote_start_not_inactive"
        state = self.device_states.get(device_id, {})
        readiness = state.get("autolaunch_ready")
        if readiness is False or readiness == "Off":
            return "remote_start_not_ready"
        # On a sleeping vehicle the subscription still works. If no phase is
        # supported/reported, or its last accepted phase was explicitly off,
        # keep the independent engine-off path, not a phase-age power-on gate.
        return None if tecel_stopped_for_start(state, observed, now) else "engine_off_unconfirmed"

    def tecel_timer_current(self, device_id):
        """Keep old raw readings, never display their minutes as a new verified session."""
        observation = self._tecel_autostart.get(device_id)
        if observation is None:
            return True  # Preserve explicit per-vehicle raw minute calibration.
        sample = self._tecel_timer_observed.get(device_id, 0)
        now = time.monotonic()
        return (observation.phase == "on" and observation.active_since > 0
                and sample >= observation.active_since
                and 0 <= now-observation.received < TECEL_PHASE_AGE
                and 0 <= now-sample < TECEL_PHASE_AGE)

    def active_timer_sample(self, device_id):
        """One selected subscription/run: (whole minutes, original receipt time)."""
        phase = self._tecel_autostart.get(device_id)
        timer = self._active_timers.get(device_id)
        if not self._session_discovered or not self.watch_confirmed or not timer or not phase or phase.phase != "on" or phase.active_since != timer[0]:
            return None
        _, minutes, anchor, observed, _, _, _ = timer
        age = time.monotonic() - anchor
        return (minutes, observed) if 0 <= age < minutes * 60 else None

    def active_timer_reference(self, device_id):
        """Conservative source/receipt anchor and original monotonic receipt; not a vehicle measurement."""
        if self.active_timer_sample(device_id) is None:
            return None
        timer = self._active_timers[device_id]
        return timer[5], timer[6]

    def active_timer_minutes(self, device_id):
        sample = self.active_timer_sample(device_id)
        return sample[0] if sample else None

    def _observe_active_timer(self, device_id, patch, phase, exchange, now, received, previous):
        prior = self._active_timers.get(device_id)
        raw = remote_start_whole(patch.get("autolaunch_remaining_time"), 1440)
        until, read_at = self._read_replay(device_id)
        repeated_watch = received < until
        replay = repeated_watch or received < self._initial_watch_not_before
        stamped = exchange is not None and 0 <= (now-exchange).total_seconds() < TECEL_PHASE_AGE
        if replay and (not stamped or repeated_watch and (
                read_at is None or exchange <= read_at
                or prior and prior[4] and exchange <= prior[4])):
            self._pending_timers.pop(device_id, None)
            if ("autolaunch" in patch and phase and phase.phase in ("starting","on")
                    and previous.get("remote_start_phase") in ("off","unknown")):
                self._timer_phase_veto.add(device_id)
            if not phase or phase.phase not in ("starting", "on"):
                self._active_timers.pop(device_id, None)
            return
        if device_id in self._timer_phase_veto:
            admitted_phase = ("autolaunch" in patch and phase and phase.ordered(exchange,now)
                              and ("last_device_exchange_time" not in patch or stamped))
            if not admitted_phase:
                return
            self._timer_phase_veto.discard(device_id)
        reference = exchange or now
        anchor = received - (now-reference).total_seconds()
        if "autolaunch" in patch:
            pending = self._pending_timers.pop(device_id, None)
            if (pending and "autolaunch_remaining_time" not in patch and phase and phase.phase in ("starting", "on")
                    and phase.received == received and exchange == pending[0]):
                self._active_timers[device_id] = (phase.active_since, pending[1], pending[2], pending[3], exchange, exchange, pending[4])
                return
        elif "autolaunch_remaining_time" in patch and (phase is None or phase.phase not in ("starting","on")):
            self._pending_timers.pop(device_id,None)
            if raw and exchange is not None and 0 <= (now-exchange).total_seconds() < TECEL_PHASE_AGE and (
                    phase is None or phase.exchange is not None and exchange > phase.exchange):
                self._pending_timers[device_id]=(exchange,raw,anchor,now,received)
        if phase is None or phase.phase not in ("starting", "on"):
            self._active_timers.pop(device_id, None)
            return
        if prior and prior[0] != phase.active_since:
            if (phase.phase == "on" and previous.get("remote_start_phase") == "on"
                    and patch.get("autolaunch") == "EnabledStarted" and 0 <= received-prior[2] < prior[1]*60):
                # The same uninterrupted countdown can survive a newly stamped ON.
                prior = self._active_timers[device_id] = (phase.active_since,*prior[1:])
            else:
                self._active_timers.pop(device_id, None)
                prior = None
        if "autolaunch_remaining_time" not in patch:
            return
        if "last_device_exchange_time" in patch and (not stamped
                or not phase.ordered(exchange, now) or prior and prior[4] and exchange < prior[4]):
            return
        value = remote_start_whole(patch["autolaunch_remaining_time"], 1440)
        if not value:
            self._active_timers.pop(device_id, None)
            return
        if prior and prior[1] == value:
            return  # same value on a renewed Watch is not another receipt
        continuing = bool(prior and 0 <= received-prior[2] < prior[1]*60
                          and value != prior[1] and (not replay or stamped))
        new_evidence = (0 <= received-phase.received < TECEL_PHASE_AGE
                        and (exchange is not None or previous.get("autolaunch_remaining_time") != value))
        if not continuing and not new_evidence:
            return
        self._active_timers[device_id] = (phase.active_since, value, anchor, now, exchange or (prior[4] if prior else None), reference, received)

    async def send_gateway_extension(self, device_id, authorize):
        # The gateway rechecks the exact session, entity, ACL and client binding.
        # No await or queue between validation and send_command's own busy claim.
        if (not callable(authorize) or authorize() is not True
                or not self.additional_command_ready(device_id, "AutolaunchExtend")):
            return False
        return await self.send_command(device_id, "AutolaunchExtend")

    def supports_command(self, device_id, command):
        if command in PRIMARY_COMMANDS:
            return True
        device = next((d for d in self.devices if d["device_id"] == device_id), None)
        return bool(device is not None and command in EXTRA_TARGETS
                    and not (isinstance(device.get("permissions"), dict)
                             and device["permissions"].get("Control") is False)
                    and capability_status(device.get("possible_commands"), command) == "allowed")

    def additional_command_ready(self, device_id, command):
        return (command in EXTRA_TARGETS and self.command_available(device_id, command)
                and (command != "AutolaunchExtend" or device_id not in self._extend_veto
                     and self.active_timer_minutes(device_id) is not None))


    def command_available(self, device_id, command):
        # The original fixed command path delegates authorization to the cloud.
        # Unknown object schema is not an explicit permission grant.
        return self.command_availability_reason(device_id, command) in {
            "allowed", "server_authorization_required"
        }

    def manual_command_available(self, device_id, command):
        """Opt-in foreground adapter; does not change HA button/automation policy."""
        return self.command_availability_reason(device_id, command, manual=True) in {
            "allowed", "server_authorization_required"
        }

    async def send_manual_command(self, device_id, command):
        return await self.send_command(device_id, command, manual=True)

    def _cancel_post(self, device_id, plan=None):
        current = self._post.get(device_id)
        if current is None or (plan is not None and current is not plan):
            return
        self._post.pop(device_id, None)
        if current.handle is not None:
            current.handle.cancel()
        # A late ACK cannot affect its successor. Preserve only read-refusal
        # routing briefly: ending the command must not cancel Retry-After.
        now = time.monotonic()
        self._retired_cache = {i: pair for i, pair in self._retired_cache.items() if pair[1] > now}
        for invocation, (owner, source) in tuple(self._command_pending_cache.items()):
            if owner is current:
                self._command_pending_cache.pop(invocation, None)
                if len(self._retired_cache) >= 32:
                    self._retired_cache.pop(next(iter(self._retired_cache)))
                self._retired_cache[invocation] = source, now + 20

    def _begin_post(self, device_id, command, started):
        self._cancel_post(device_id)
        plan = ReadWindow(started)
        plan.handle = None
        plan.socket, plan.key = self.websocket, command
        plan.wall = datetime.now(timezone.utc)
        initial = self.device_states.get(device_id, {})
        plan.previous = dict(initial)
        plan.source = tecel_exchange(initial.get("last_device_exchange_time"))
        plan.accepted = False
        plan.autostart_evidence = set()
        plan.timer_expected = remote_start_whole(initial.get("autolaunch_remaining_time"), 1440) is not None
        self._post[device_id] = plan
        return plan

    def _post_live(self, device_id, plan):
        return (self._post.get(device_id) is plan and self.websocket is plan.socket
                and self.watch_invocation_id is None and self.vehicle_refresh_supported(device_id)
                and self.allow_commands and not self.access_denied)

    def _arm_post(self, device_id, plan):
        if (not self._post_live(device_id, plan) or not plan.accepted
                or device_id in self._cache_denied_devices):
            self._cancel_post(device_id, plan)
            return
        now = time.monotonic()
        due = plan.due(now, max(self._cache_rate_limit_until, self._cache_windows.get(device_id, (0,))[0]))
        if due is None:
            # Release invocation IDs at the original 20s deadline.
            remaining = plan.started + 20 - now
            if remaining <= 0:
                self._cancel_post(device_id, plan)
            else:
                plan.handle = asyncio.get_running_loop().call_later(remaining, self._cancel_post, device_id, plan)
            return
        plan.handle = asyncio.get_running_loop().call_later(
            max(0, due-now), self._queue_post, device_id, plan)

    def _queue_post(self, device_id, plan):
        if not self._post_live(device_id, plan):
            self._cancel_post(device_id, plan)
            return
        task = asyncio.create_task(self._read_post(device_id, plan))
        self._post_sends.add(task)
        task.add_done_callback(self._post_sends.discard)

    async def _read_post(self, device_id, plan):
        if (not self._post_live(device_id, plan) or not plan.accepted
                or device_id in self._cache_denied_devices):
            self._cancel_post(device_id, plan)
            return
        now = time.monotonic()
        due = plan.due(now, max(self._cache_rate_limit_until, self._cache_windows.get(device_id, (0,))[0]))
        if due is None or due > now:
            self._arm_post(device_id, plan)
            return
        if device_id in self._busy_devices or len(self._command_pending_cache) >= 4:
            # Keep the original deadline and quota; only retry read admission.
            plan.handle = asyncio.get_running_loop().call_later(
                min(1.0, plan.started + 20 - now), self._queue_post, device_id, plan)
            return
        plan.read_at(now)
        self.invocation_counter += 1
        invocation = str(self.invocation_counter)
        self._command_pending_cache[invocation] = (plan, device_id)
        self._cache_windows[device_id] = (now + 10, datetime.now(timezone.utc))
        self._pending_timers.pop(device_id, None)
        self.event_log.add("command_refresh_sent")
        try:
            # The existing +5/+15 cache reads never replay the actuator.
            async with asyncio.timeout(min(5, plan.started + 20 - now)):
                await plan.socket.send(json.dumps({"type": 1, "invocationId": invocation,
                    "target": "RequestCachedState", "arguments": [{"device_id": device_id}]}) + "\x1e")
        except (TimeoutError, OSError, CloudError, ConnectionClosed):
            self._cancel_post(device_id, plan)
            return
        if self._post_live(device_id, plan):
            self._arm_post(device_id, plan)

    def _observe_post(self, device_id, patch, exchange, now, received):
        plan = self._post.get(device_id)
        if plan is None or not self._post_live(device_id, plan):
            return
        key = plan.key
        if key in ("AutolaunchOn", "AutolaunchOff"):
            # A phase notification is not necessarily accompanied by physical status.
            # Only causally ordered, post-send fields can make the optional reads redundant.
            if (received < plan.started or exchange is None or not plan.wall < exchange <= now
                    or plan.source is not None and exchange <= plan.source):
                return
            on = key == "AutolaunchOn"
            expected = "EnabledStarted" if on else "EnabledNormalStop"
            def remember(name, match):
                if match:
                    plan.autostart_evidence.add(name)
                else:
                    plan.autostart_evidence.discard(name)
            if "autolaunch" in patch:
                remember("phase", patch["autolaunch"] == expected)
                plan.autostart_phase_stamp = exchange
            if "ignition_switch" in patch:
                remember("engine", tecel_engine_running(patch["ignition_switch"]) is on)
            elif "rpm" in patch:
                rpm = number_value(patch["rpm"], minimum=0)
                remember("engine", rpm is not None and ((rpm > 0) == on))
            if remote_start_whole(patch.get("autolaunch_remaining_time"), 1440) is not None:
                plan.timer_expected = True
            required = {"phase", "engine"}
            if on and plan.timer_expected:
                required.add("timer")
                reference = self.active_timer_reference(device_id)
                remember("timer", reference is not None and plan.wall < reference[0] <= now
                         and reference[1] >= plan.started)
            if required <= plan.autostart_evidence:
                self._post_guards[device_id] = ("autolaunch", plan.autostart_phase_stamp, plan.started + 20)
                self._cancel_post(device_id, plan)
            return
        fields = {"GuardOn": ("guard", "SafeGuardOn"), "GuardOff": ("guard", "SafeGuardOff")}
        if key in fields:
            field, wanted = fields[key]
            if patch.get(field) != wanted:
                return
            prior = plan.previous.get(field)
            opposite = {"SafeGuardOn":"SafeGuardOff", "SafeGuardOff":"SafeGuardOn"}[wanted]
            transitioned = prior == opposite
        elif key == "AutolaunchExtend":
            before = number_value(plan.previous.get("autolaunch_remaining_time"), minimum=0)
            after = number_value(patch.get("autolaunch_remaining_time"), minimum=0)
            if before is None or after is None or after <= before or (
                    patch.get("autolaunch",self.device_states.get(device_id,{}).get("autolaunch")) != "EnabledStarted"):
                return
            transitioned = True
        else:
            return  # No proven target field for a transient action such as parking search.
        replay = received < max(self._initial_watch_not_before, self._read_replay(device_id)[0])
        ordered = (exchange is not None and plan.wall < exchange <= now
                   and (plan.source is None or exchange > plan.source))
        ordinary_transition = exchange is None and not replay and transitioned and plan.count == 0
        if received >= plan.started and (ordered or ordinary_transition):
            if key in fields:
                self._post_guards[device_id] = (field, exchange, plan.started + 20)
            self._cancel_post(device_id, plan)

    async def send_command(self, device_id, command, timeout=9.0, *, manual=False, retained_start=False,
                           proof_generation=None, manual_tecel_generation=None, gateway_authorized=None):
        """One bounded attempt; completion is not physical confirmation."""
        provider_first = manual_tecel_generation is not None
        if provider_first:
            if command != "AutolaunchOn" or retained_start:
                return False
            if gateway_authorized is not None and (
                    not callable(gateway_authorized) or gateway_authorized() is not True):
                return False
            if self.manual_tecel_start_generation(device_id) != manual_tecel_generation:
                return False
            reason = "manual_start_provider_authorized"
            permitted = True
        else:
            if retained_start and (command != "AutolaunchOn" or not isinstance(proof_generation, str)
                                   or self.retained_manual_start_proof(device_id) != proof_generation):
                return False
            reason = self.command_availability_reason(device_id, command, manual=manual, retained_start=retained_start)
            permitted = (reason == "allowed_retained_start" if retained_start
                         else reason in {"allowed", "server_authorization_required"})
        if not permitted:
            self.event_log.add("command_not_sent", command=command, reason=reason)
            _LOGGER.info("Vehicle command not sent: %s (%s)", command if command in COMMANDS else "unsupported", reason)
            return False
        self._busy_devices.add(device_id)
        attempt = None
        if provider_first or reason == "allowed_retained_start":
            attempt = TecelRetainedAttempt(datetime.now(timezone.utc), provider_first=provider_first,
                                           human_retry_at=time.monotonic() + 20)
            self._notify_human_availability(device_id, attempt.human_retry_at)
            self._retained_start_attempts[device_id] = attempt
            self._manual_start_generation.pop(device_id, None)
            self._retained_start_baseline.pop(device_id, None)
            if device_id in self._retained_start_groups:
                self._retained_start_groups[device_id].cancel()
        self.command_attempts += 1
        started = time.monotonic()
        previous_plan = self._post.get(device_id)
        plan = self._begin_post(device_id, command, started)
        completed = False
        acknowledged = False
        rejected = False
        result = {}
        self.invocation_counter += 1
        invocation_id = str(self.invocation_counter)
        request = {"type": 1, "invocationId": invocation_id, "target": EXTRA_TARGETS.get(command, command),
                   "arguments": [{"device_id": device_id}]}
        future = asyncio.get_running_loop().create_future()
        self.pending_invocations[invocation_id] = future
        try:
            async with asyncio.timeout(timeout):
                await self.websocket.send(json.dumps(request) + "\x1e")
                self.event_log.add("command_sent", command=command)
                # A physically sent command can affect the car even if its
                # ACK is delayed or lost. Register exactly here, once, and
                # never restart this window at ACK or cache/telemetry arrival.
                self._queue_active_refresh(device_id, plan.socket,
                    lambda: self.allow_commands and not self.access_denied, invocation=invocation_id)
                result = await future
                # A very fast completion may have arrived during send().
                self._settle_command_wake(invocation_id, result.get("wake_refused") is True)
                completed = result.get("success") is True
                acknowledged = result.get("acknowledged") is True
                rejected = result.get("rejected") is True
                if "response_shape" in result:
                    self.last_ack_seconds = time.monotonic() - started
                    self.command_response_shapes[command] = result["response_shape"]
                # Original HA button contract, not physical confirmation.
                return acknowledged
        except (TimeoutError, OSError, CloudError, ConnectionClosed):
            return False
        finally:
            self.pending_invocations.pop(invocation_id, None)
            if not future.done():
                future.cancel()
            self._busy_devices.discard(device_id)
            if provider_first and result.get("typed_rejection") and self._retained_start_attempts.get(device_id) is attempt:
                self._retained_start_attempts.pop(device_id, None)
                self._manual_start_retry_at[device_id] = time.monotonic() + 10
                self._notify_human_availability(device_id, self._manual_start_retry_at[device_id])
            if acknowledged and not rejected and self._post_live(device_id, plan):
                plan.accepted = True
                self._arm_post(device_id, plan)
            else:
                restore = (rejected and previous_plan is not None and previous_plan.accepted
                           and self._post_live(device_id, plan) and previous_plan.socket is self.websocket
                           and time.monotonic() < previous_plan.started + 20
                           and self.command_available(device_id, previous_plan.key))
                self._cancel_post(device_id, plan)
                if restore:
                    # Only resume read-only observation after an explicit negative.
                    # Unknown delivery is never grounds to resume an opposite target.
                    self._post[device_id] = previous_plan
                    self._arm_post(device_id, previous_plan)
            if completed:
                self.command_completed += 1
            elif acknowledged:
                self.command_acknowledged += 1
            elif rejected:
                self.command_rejected += 1
            else:
                self.command_unknown += 1
            self.event_log.add(
                "command_accepted" if completed else "command_acknowledged" if acknowledged
                else "command_rejected" if rejected else "command_unknown",
                command=command, elapsed_ms=(time.monotonic() - started) * 1000,
                result_type=result.get("result_type"),
            )

    def handle_event_object(self, arguments):
        if not isinstance(arguments, list) or not arguments or not isinstance(arguments[0], dict):
            return
        event = arguments[0]
        device_id, patch = event.get("device_id"), event.get("device_state")
        if (not self._session_discovered or type(device_id) is not int
                or device_id not in {d["device_id"] for d in self.devices}):
            return
        # Provider notifications lack a proven unique attempt ID. They are
        # diagnostic, never permission, command success or physical telemetry.
        for key in ("command_completion", "command_state"):
            notice = event.get(key)
            if isinstance(notice, dict) and isinstance(notice.get("command"), str):
                target = notice["command"]
                if target in COMMANDS or target in EXTRA_TARGETS.values():
                    self.event_log.add("provider_command_completed" if key == "command_completion"
                                       and notice.get("result") == "completed" else "provider_command_event",
                                       command=target)
        for record in (event, patch):
            if not isinstance(record, dict):
                continue
            rights, caps = record.get("permissions"), record.get("possible_commands")
            if isinstance(caps, dict):
                # An event is a partial set of permissions: explicit veto only,
                # never grant from it or invalidate a missing sibling action.
                revoked = {action for action in COMMANDS if capability_status(caps, action) == "denied"}
                if revoked and not revoked.issubset(self._event_denied_commands.get(device_id, set())):
                    self._event_denied_commands.setdefault(device_id, set()).update(revoked)
                    self._catalog_callback(self.devices)
            if isinstance(rights, dict) and rights.get("Control") is False:
                # A restriction from this bound device may narrow the discovery
                # catalog; a later push cannot grant rights. Rediscovery can.
                for device in self.devices:
                    if device["device_id"] == device_id:
                        previous = device.get("permissions")
                        previous = previous if isinstance(previous, dict) else {}
                        if previous.get("Control") is not False:
                            device["permissions"] = {**previous, "Control": False}
                            self._catalog_callback(self.devices)
                        break
                self._manual_start_generation.pop(device_id, None)
                self._retained_start_baseline.pop(device_id, None)
            plan = self._post.get(device_id)
            if plan is not None and ((isinstance(rights,dict) and rights.get("Control") is False)
                    or (caps is not None and capability_status(caps,plan.key) in {"denied","not_listed"})):
                self._cancel_post(device_id, plan)
            if ((isinstance(rights,dict) and "Control" in rights and rights["Control"] is not True)
                    or capability_status(caps,"AutolaunchExtend") in {"denied","not_listed"}):
                self._extend_veto.add(device_id)
        if not isinstance(patch,dict) or not patch:
            return
        # EventObject cannot promote rights. A newer explicit restriction may
        # only revoke this retained lane until authenticated rediscovery.
        for record in (event, patch):
            veto = retained_start_event_veto(record)
            if veto and (self._retained_start_veto.get(device_id) != "control_denied"):
                self._retained_start_veto[device_id] = veto
                self._retained_start_baseline.pop(device_id, None)
                self._manual_start_generation.pop(device_id, None)
        self.last_event_time = time.monotonic()
        previous = self.device_states.get(device_id, {})
        source_at = tecel_exchange(patch.get("last_device_exchange_time"))
        previous_at = tecel_exchange(previous.get("last_device_exchange_time"))
        # A delayed packet can contain both an obsolete value and an independent
        # newer field. Preserve the master clock and never create proof from a replay.
        # Native session proof follows its own validator, not a display-only observation.
        split = self._split.setdefault(device_id, SplitTelemetry())
        now = datetime.now(timezone.utc)
        if "last_device_exchange_time" in patch and (source_at is None or source_at > now):
            # A malformed/future explicit clock is not an ordinary unstamped push.
            # ACL restrictions were already processed above.
            group = self._retained_start_groups.get(device_id)
            if group:
                group.cancel()
            return
        # A partial sensor event or ACK is not sufficient. During the bounded
        # refresh collect the two known headline states, including duplicates
        # and split frames, without treating this as proof of all telemetry.
        pending = self._manual_delivery
        active = self._active_refreshes.get(device_id)
        if (active is not None and active.primary is self.websocket and active.watch_sent.is_set()
                and (source_at is None or previous_at is None or source_at >= previous_at)):
            for k, valid in (("guard", patch.get("guard") in (
                    "SafeGuardOn", "SafeGuardOff", "SafeGuardOnWithEngine")),
                    ("ignition_switch", tecel_engine_running(patch.get("ignition_switch")) is not None)):
                if k not in patch:
                    continue
                if (valid and (k not in split.values or split.values[k] == patch[k]
                        or source_at is not None and (split.clocks.get(k) is None or source_at > split.clocks[k])
                        or source_at is None and not self._manual_start_replay_window(device_id, time.monotonic()))):
                    active.status_fields.add(k)
                else:
                    active.status_fields.discard(k)
            if (pending is not None and pending[0] == device_id and pending[1] is self.websocket
                    and active.status_fields == {"guard", "ignition_switch"}):
                pending[2].set()
        # Equal-time conflicts on the same field can add a veto, even if an
        # unrelated newer field has already advanced the device exchange.
        if source_at is not None:
            conflicts = {k: v for k, v in patch.items()
                         if split.clocks.get(k) == source_at and split.values.get(k) != v}
            self._observe_manual_start_safety(device_id, conflicts, source_at, now,
                                              time.monotonic(), veto_only=True)
        if source_at is not None and previous_at is not None and source_at < previous_at:
            before = dict(split.clocks)
            if previous_at <= now and split.recover(patch, source_at, now, time.monotonic()):
                accepted = {k: value for k, (value, stamp, _) in split.late.items()
                            if stamp == source_at and (k not in before or before[k] < stamp)
                            and k not in split.historical}
                # These observations are not command proof, but they are real,
                # independent provider data for the human-only interlock.
                self._observe_manual_start_safety(device_id, accepted, source_at,
                                                  now, time.monotonic())
                if any(split.late.get(k, (None, None))[:2] == (False, source_at)
                       for k in ("sim_2_is_plugged", "is_dual_sim")):
                    split.remove_sim2(source_at)
                    previous = self.device_states[device_id] = self._drop_sim2(device_id, previous)
                # A separately delivered OFF (or explicit zero remaining) invalidates
                # an older run; a later ON alone must never re-enable its old timer.
                if ("autolaunch" in split.late and split.late["autolaunch"][0] != "EnabledStarted"
                        or "autolaunch_remaining_time" in split.late
                        and not remote_start_whole(split.late["autolaunch_remaining_time"][0], 1440)):
                    self._active_timers.pop(device_id, None)
                    self._pending_timers.pop(device_id, None)
                    self._tecel_timer_observed.pop(device_id, None)
                else:
                    self._observe_split_timer(device_id, split, source_at, now, previous)
                self.received_events += 1
                if self.watch_confirmed:
                    self._publish_tecel_display(device_id, previous)
            return
        guard = self._post_guards.get(device_id)
        if guard and time.monotonic() >= guard[2]:
            self._post_guards.pop(device_id, None)
        elif (guard and guard[0] in patch and time.monotonic() < self._read_replay(device_id)[0]
              and (source_at is None or guard[1] is not None and source_at <= guard[1])):
            # A late cache frame cannot replace a target already observed in a later push.
            patch = {key:value for key,value in patch.items() if key != guard[0]}
            if not patch:
                return
        # Diagnostics inventory the received shape, not just accepted telemetry.
        # Never pass arbitrary raw values into the journal.
        self.schema_evidence.observe_patch(patch)
        if "connected" in patch and type(patch["connected"]) is not bool and patch["connected"] is not None:
            self.event_log.add("state_transition", field="connected", state=None)
        patch = split.live(patch, source_at, now,
                           self._manual_start_replay_window(device_id, time.monotonic()))
        observed = self.field_observed_at.setdefault(device_id, {})
        monotonic = self.field_observed_monotonic.setdefault(device_id, {})
        self.schema_evidence.inventory.observe("event", event)
        for key in ("guard", "central_lock", "ignition_switch", "connection_state", "connected"):
            if key in patch and (key not in previous or previous.get(key) != patch[key]):
                value = patch[key]
                if key == "connected":
                    value = str(value).lower() if type(value) is bool else None
                self.event_log.add("state_transition", field=key, state=value)
        # Vehicle sleep/offline is not loss of the cloud session. Retain
        # last-known fields and their original receipt times. Explicit null
        # replaces the value; transport loss still clears snapshots.
        # A reported card removal invalidates cached SIM2-specific readings.
        # When a card is reinserted, wait for new values rather than reuse an old balance.
        if patch.get("sim_2_is_plugged") is False or patch.get("is_dual_sim") is False:
            split.remove_sim2(source_at or now)
            previous = self._drop_sim2(device_id, previous)
        # The real provider trace contains EngineStarted before RPM is updated.
        # Publish this distinct evidence with its own receipt; never invent RPM.
        patch.pop("engine_running", None)  # Derived locally; never trust a wire alias.
        if "ignition_switch" in patch:
            patch["engine_running"] = tecel_engine_running(patch["ignition_switch"])
            split.provenance["engine_running"] = split.provenance["ignition_switch"]
        now = datetime.now(timezone.utc)
        received = time.monotonic()
        # Only exact owner-verified Tecel values may populate the normalized
        # wire fields. These keys are never accepted directly from an event.
        patch = {key: value for key, value in patch.items()
                 if key not in {"remote_start", "remote_start_phase", "remote_start_remaining_minutes"}}
        exchange = tecel_exchange(patch.get("last_device_exchange_time"))
        phase = self._tecel_autostart.get(device_id)
        if "autolaunch" in patch:
            phase = self._tecel_autostart.setdefault(device_id, TecelAutostartObservation())
            if phase.observe(patch["autolaunch"], exchange, now, received):
                # Matching receipt times are part of the additive HA contract.
                patch["remote_start_phase"] = phase.phase
                patch["remote_start"] = {"off": False, "on": True}.get(phase.phase)
                for key in ("remote_start_phase", "remote_start"):
                    split.provenance[key] = split.provenance["autolaunch"]
        self._observe_active_timer(device_id, patch, phase, exchange, now, received, previous)
        self._observe_post(device_id, patch, exchange, now, received)
        if "autolaunch_remaining_time" in patch:
            if phase is None or phase.ordered(exchange, now):
                if ("autolaunch_remaining_time" not in previous
                        or previous["autolaunch_remaining_time"] != patch["autolaunch_remaining_time"]
                        or device_id not in self._tecel_timer_observed):
                    self._tecel_timer_observed[device_id] = received
            else:
                # The raw value can still diagnose the source but must not be relabelled as current.
                self._tecel_timer_observed.pop(device_id, None)
        # An on-demand cache read can replay an identical snapshot. Tecel
        # does not expose a trusted per-field clock for these EventObject fields;
        # do not change last-known clocks merely because a cache replay arrived.
        cache_until, cache_requested_at = self._read_replay(device_id)
        manual_replay = received < cache_until
        def post_read_field(path):
            # split.live has already admitted a strictly newer, valid packet
            # for this exact path. Preserve the receipt only for replay;
            # unchanged values in a genuinely new exchange are observations.
            source_path = "ignition_switch" if path == "engine_running" else path
            return (source_at is not None and cache_requested_at is not None
                    and cache_requested_at.replace(microsecond=0) <= source_at <= now
                    and split.provenance.get(source_path, (None,))[0] == source_at)
        learned = False
        for key, value in patch.items():
            if isinstance(value, dict):
                observed.pop(key, None)
                monotonic.pop(key, None)
                previous_parts = previous.get(key)
                for sub in value:
                    path = f"{key}.{sub}"
                    if (manual_replay and path in observed and isinstance(previous_parts, dict)
                            and sub in previous_parts and previous_parts[sub] == value[sub]
                            and not post_read_field(path)):
                        continue
                    observed[path] = now
                    monotonic[path] = received
                    learned = True
            else:
                if (manual_replay and key not in {"remote_start", "remote_start_phase"}
                        and key in observed and key in previous and previous[key] == value
                        and not post_read_field(key)):
                    continue
                for old in list(observed):
                    if old.startswith(key + "."):
                        del observed[old]
                        monotonic.pop(old, None)
                observed[key] = now
                monotonic[key] = received
                learned = True
        snapshot = merge_state(previous, patch)
        # Use the clock actually present on this wire fragment, even if split.live()
        # removes its duplicate clock field while accepting other, independent fields.
        self._observe_manual_start_safety(device_id, patch, source_at, now, received)
        self._observe_retained_attempt(device_id, patch, snapshot, exchange, now, received)
        if snapshot.get("sim_2_is_plugged") is False or snapshot.get("is_dual_sim") is False:
            for key in ("sim_2_vendor", "balance_sim2", "gsm_level_sim2"):
                snapshot.pop(key, None)
            for path in list(observed):
                if path in {"sim_2_vendor", "balance_sim2", "gsm_level_sim2"} or path.startswith("balance_sim2."):
                    observed.pop(path, None)
                    monotonic.pop(path, None)
        self.device_states[device_id] = snapshot
        self._observe_retained_baseline(device_id, patch, exchange, now, received)
        self.received_events += 1
        if self.received_events == 1:
            self.event_log.add("first_telemetry", stage="receive")
        if "connection_state" in patch and previous.get("connection_state") != patch["connection_state"]:
            self.event_log.add("vehicle_connection_changed", stage="receive")
        if self.watch_confirmed and (not manual_replay or learned or snapshot != previous):
            self._publish_tecel_display(device_id, snapshot)

    def _drop_sim2(self, device_id, snapshot):
        fields = {"sim_2_vendor", "balance_sim2", "gsm_level_sim2"}
        for table in (self.field_observed_at, self.field_observed_monotonic):
            values = table.get(device_id, {})
            for path in list(values):
                if path in fields or path.startswith("balance_sim2."):
                    values.pop(path, None)
        return {key: value for key, value in snapshot.items() if key not in fields}

    def _observe_split_timer(self, device_id, split, stamp, now, previous):
        """Pass only one exact native exchange to the normal timer validator.

        A newer unrelated field is not a newer remote-start session. Receipt
        order, an old cache, or a guessed phase cannot establish a session.
        """
        received = time.monotonic()
        read_end, last_read = self._read_replay(device_id)
        source_clock = received - (now-stamp).total_seconds()
        fields = ("autolaunch", "autolaunch_remaining_time")
        if (self._manual_start_replay_window(device_id, received)
                or read_end and source_clock <= read_end
                or self._initial_watch_not_before and source_clock <= self._initial_watch_not_before
                or last_read is not None and stamp <= last_read
                or any(split.provenance.get(k, (None,))[0] != stamp for k in fields)
                or split.values.get("autolaunch") != "EnabledStarted"
                or not remote_start_whole(split.values.get(fields[1]), 1440)):
            return
        phase = self._tecel_autostart.setdefault(device_id, TecelAutostartObservation())
        if not phase.ordered(stamp, now):
            return
        if phase.exchange != stamp:
            if not phase.observe("EnabledStarted", stamp, now, received):
                return
        if phase.phase != "on":
            return
        prior = self._active_timers.get(device_id)
        if prior and prior[4] is not None and prior[4] >= stamp:
            return
        self._observe_active_timer(device_id, {
            "autolaunch": "EnabledStarted", "last_device_exchange_time": stamp.isoformat(),
            "autolaunch_remaining_time": split.values[fields[1]]
        }, phase, stamp, now, received, previous)
        sample = self._active_timers.get(device_id)
        if sample and sample[4] == stamp:
            original = split.provenance[fields[1]][1]
            self._active_timers[device_id] = (*sample[:3], original, *sample[4:6],
                                               received - (now-original).total_seconds())

    def packet_provenance(self, device_id):
        """Source packet UTC and true local receipt; never a physical measurement."""
        split = self._split.get(device_id)
        if split is None:
            return {}
        result = dict(split.provenance)
        for parent, aliases in (("ignition_switch", ("engine_running",)),
                                ("autolaunch", ("remote_start", "remote_start_phase"))):
            if parent in split.late:
                for alias in aliases:
                    result[alias] = split.provenance[parent]
        return result

    def _publish_tecel_display(self, device_id, snapshot):
        split = self._split.get(device_id)
        self._state_callback(device_id, split.projection(snapshot) if split else snapshot)

    def split_display_clocks(self, device_id, observed, received):
        split = self._split.get(device_id)
        if split:
            # Age ordinary, independently timestamped historical telemetry the
            # same way regardless of which sibling was delivered first. Preserve
            # the real receipt separately in packet_provenance; do not renew it.
            for key, (packet, _receipt) in split.provenance.items():
                if (packet is None or key not in observed or key not in received or key in split.late
                        or key in {"remote_start", "remote_start_phase", "engine_running"}):
                    continue
                # Use the same age axis for an ordinary and a reordered field
                # *before* it crosses the stale threshold, not just afterwards.
                age = (observed[key] - packet).total_seconds()
                if age > 0:
                    received[key] -= age
                    observed[key] = packet
            for key, _, stamp, effective in split.display_fields():
                # Conservative UI-age bound, not a claimed vehicle measurement or
                # renewed command proof. Never move a duplicate's receipt forward.
                observed[key], received[key] = stamp, effective

    def _manual_start_replay_window(self, device_id, received):
        return received < max(self._initial_watch_not_before, self._read_replay(device_id)[0])

    def _observe_manual_start_safety(self, device_id, patch, exchange, now, received, *, veto_only=False):
        if exchange is not None and exchange > now:
            return
        if exchange is not None:
            # Keep the whole-device watermark for retained command proof ONLY.
            prior = self._manual_start_watermark.get(device_id)
            self._manual_start_watermark[device_id] = max(prior, exchange) if prior else exchange
        facts = self._manual_start_safety.setdefault(device_id, {})
        clocks = self._manual_veto_clock.setdefault(device_id, {})
        replay = self._manual_start_replay_window(device_id, received)
        cache_requested_at = self._read_replay(device_id)[1]
        stamped_after_read = exchange is not None and cache_requested_at is not None and exchange >= cache_requested_at
        at = exchange or now
        # Interpret only fixed on-wire enums; never accept wire aliases for
        # derived physical state or remote-start phase.
        recognized = dict(patch)
        recognized.pop("engine_running", None)
        recognized.pop("remote_start_phase", None)
        if "ignition_switch" in patch:
            recognized["engine_running"] = tecel_engine_running(patch["ignition_switch"])
        if isinstance(patch.get("autolaunch"), str):
            recognized["remote_start_phase"] = {
                "EnabledStarted": "on", "EnabledStarting": "starting",
                "EnabledNormalStop": "off"}.get(patch["autolaunch"])
        updates = tecel_manual_start_veto_updates(recognized)
        ready_update = False
        for key, veto in updates.items():
            previous = clocks.get(key)
            if previous is not None and at < previous:
                continue
            if veto:
                facts[key] = veto
                clocks[key] = at
                self._manual_start_generation.pop(device_id, None)
                continue
            # A same-time contradiction cannot be cleared. Cache/reconnect
            # replay cannot renew data; a newer real post-request exchange can.
            if (veto_only or (key in facts and previous is not None and at <= previous)
                    or (replay and not stamped_after_read)):
                continue
            facts.pop(key, None)
            clocks[key] = at
            if key == "readiness":
                ready_update = True
        if ready_update:
            # An affirmative provider-ready observation explicitly supersedes
            # older readiness-specific reasons. This is NOT a synthesized
            # neutral telemetry value, and cannot erase a physical interlock.
            for key in ("neutral", "reason"):
                if key not in clocks or at > clocks[key]:
                    facts.pop(key, None)
                    clocks[key] = at

    def _observe_retained_baseline(self, device_id, patch, exchange, now, received):
        baseline = self._retained_start_baseline.get(device_id)
        group = self._retained_start_groups.setdefault(device_id, TecelRetainedGroup())
        regressed = group.watermark is not None and exchange is not None and exchange < group.watermark
        if baseline is not None and (regressed or not self._tecel_retained_off_fields(device_id)):
            self._retained_start_baseline.pop(device_id, None)
            baseline = None
        if group.collect(patch, exchange, now, received, replay=(
                received < self._read_replay(device_id)[0]
                or self.access_denied or self.websocket is None
                or not (self.watch_confirmed or self.watch_invocation_id is not None)
                or device_id in self._retained_start_attempts or device_id in self._retained_start_veto)):
            if self._tecel_retained_off_fields(device_id):
                self._retained_start_baseline[device_id] = (group.watermark, baseline[1] if baseline else str(uuid4()))

    def _observe_retained_attempt(self, device_id, patch, state, exchange, now, received):
        attempt = self._retained_start_attempts.get(device_id)
        if attempt is None or exchange is None or not attempt.at < exchange <= now:
            return
        if not -30 <= (now-exchange).total_seconds() < TECEL_PHASE_AGE:
            return
        if attempt.provider_first and (self._manual_start_replay_window(device_id, received)
                                       or exchange < self._manual_start_watermark.get(device_id, exchange)):
            return
        phase = patch.get("remote_start_phase")
        rpm = number_value(patch.get("rpm"), minimum=0)
        physical_on = patch.get("engine_running") is True or rpm is not None and rpm > 0
        physical_off = not physical_on and (patch.get("engine_running") is False or rpm == 0)
        if phase == "on":
            attempt.phase_on_at = max(attempt.phase_on_at or exchange, exchange)
        if physical_on:
            attempt.physical_on_at = max(attempt.physical_on_at or exchange, exchange)
        if ((phase == "off" and attempt.phase_on_at is not None and attempt.phase_on_at < exchange)
                or (physical_off and attempt.physical_on_at is not None and attempt.physical_on_at < exchange
                    and state.get("remote_start") is False)):
            self._retained_start_attempts.pop(device_id, None)
        elif phase == "off" and physical_off:
            # Positive post-attempt stamped evidence can restore the ordinary
            # recent-only lane, but identical post-attempt OFF does not rearm
            # the retained lane. ACKs and receipt-only replays don't qualify.
            attempt.fresh_off_at = received

    async def _handle_record(self, data):
        kind = data.get("type")
        if kind == 6:
            # SignalR ping is a keepalive, not a ping/pong challenge.
            return
        if kind == 7:
            raise ProtocolError("Server closed SignalR session")
        if kind == 1 and data.get("target") == "EventObject":
            self.handle_event_object(data.get("arguments"))
            return
        if kind != 3:
            return
        invocation_id = data.get("invocationId")
        if not isinstance(invocation_id, str):
            return
        result, error = data.get("result"), data.get("error")
        failed = rpc_failed(result, error)
        future = self.pending_invocations.get(invocation_id)
        waiting_command = future is not None and not future.done()
        receipt = self._command_wake_receipts.get(invocation_id)
        live_receipt = (receipt is not None and receipt[1].primary is self.websocket
                        and time.monotonic() < receipt[2])
        if receipt is not None and not live_receipt:
            self._command_wake_receipts.pop(invocation_id, None)
        if waiting_command or live_receipt:
            wake_refused = explicit_rpc_refusal(result)
            if refusal_status(result) == "429":
                # Honor an actual provider throttle even if the command's
                # own ACK wait has expired. Never infer one from a timeout.
                self._reject_active_refresh(result, True)
            self._settle_command_wake(invocation_id, wake_refused)
            if waiting_command:
                self.schema_evidence.inventory.observe("command_result", result)
                outcome = completion_outcome(result, error)
                outcome["wake_refused"] = wake_refused
                future.set_result(outcome)
        if invocation_id == self._manual_watch_invocation:
            self._manual_watch_invocation = None
            self._manual_cache_failed = self._reject_active_refresh(result, failed, cache_device=self._manual_cache_device)
            self.event_log.add("manual_watch_rejected" if self._manual_cache_failed else "manual_watch_ack")
            return  # ACK delivers no new telemetry and never alters watch state.
        if invocation_id in self._command_pending_cache:
            plan, device_id = self._command_pending_cache.pop(invocation_id)
            if failed:
                self._reject_active_refresh(result, failed, cache_device=device_id)
                self._cancel_post(device_id, plan)
            self.event_log.add("command_refresh_rejected" if failed else "command_refresh_ack")
            return  # ACK is not a new vehicle observation.
        if invocation_id in self._retired_cache:
            source, expires = self._retired_cache.pop(invocation_id)
            if time.monotonic() < expires:
                self._reject_active_refresh(result, failed, cache_device=source)
            return
        if invocation_id == self.watch_invocation_id:
            self.schema_evidence.watch_result = self.schema_evidence.shape(result)
            self.schema_evidence.inventory.observe("watch_result", result)
            self.watch_invocation_id = None
            if failed:
                self.watch_confirmed = False
                self.event_log.add("watch_rejected", stage="watch")
                if refusal_status(result) == "429":
                    raise CloudError("Cloud temporarily unavailable", max(300, rpc_retry_after(result)), status=429)
                if explicit_rpc_refusal(result):
                    raise WatchSubscriptionDenied("Watch subscription rejected")
                raise ProtocolError("Watch subscription rejected")
            self.watch_confirmed = True
            self.stage = "receive"
            self.event_log.add("watch_ok", stage="watch", result_type=self.schema_evidence.shape(result))
            _LOGGER.info("Tecel: WatchDevice subscription confirmed")
            self._catalog_callback(self.devices)
            self.devices_ready.set()
            # Republish existing observations so availability reflects subscription ACK.
            for device_id, snapshot in self.device_states.items():
                self._publish_tecel_display(device_id, snapshot)
            return
        if invocation_id != self.get_devices_invocation_id:
            return
        self.get_devices_invocation_id = None
        body = result.get("data") if isinstance(result, dict) else None
        devices = body.get("devices") if isinstance(body, dict) else None
        if (failed or not isinstance(devices, list)
                or not all(isinstance(d, dict) and type(d.get("device_id")) is int for d in devices)
                or len({d["device_id"] for d in devices}) != len(devices)):
            raise ProtocolError("Invalid device discovery response")
        # A successful empty list is distinct from a malformed response.
        if self._session_discovered:
            current_ids = {d["device_id"] for d in devices}
            removed = {d["device_id"] for d in self.devices} - current_ids
            for key in removed:
                self._cancel_post(key)
                tick = self._availability_ticks.pop(key, None)
                if tick is not None:
                    tick.cancel()
                for table in (self.device_states, self.field_observed_at, self.field_observed_monotonic,
                              self._split, self._cache_windows, self._watch_replays, self._tecel_timer_observed,
                              self._tecel_autostart, self._post_guards, self._retained_start_attempts,
                              self._retained_start_baseline, self._retained_start_groups,
                              self._retained_start_veto, self._manual_start_safety, self._manual_veto_clock, self._manual_start_watermark,
                              self._manual_start_generation, self._manual_start_retry_at, self._active_timers,
                              self._pending_timers):
                    table.pop(key, None)
                self._extend_veto.discard(key)
                self._timer_phase_veto.discard(key)
            if removed:
                # Drop revoked snapshots immediately; new identities still wait for watch ACK.
                self._catalog_callback([d for d in self.devices if d["device_id"] in current_ids])
            # Rediscovery may change rights or the subscribed catalog.
            self._retained_start_baseline.clear()
            self._retained_start_groups.clear()
            self._retained_start_veto.clear()
            self._manual_start_generation.clear()
        self._pending_timers.clear()
        self._active_timers.clear()
        self._timer_phase_veto.clear()
        self._extend_veto.clear()
        self._cache_denied_devices.clear()  # authenticated catalog; new scope
        # Catalog membership is authoritative, but a vehicle row can be
        # partial. An omitted or malformed capability isn't a positive
        # regrant after a previous explicit revocation.
        controlled_denials = {d["device_id"] for d in self.devices
                              if isinstance(d.get("permissions"), dict)
                              and d["permissions"].get("Control") is False}
        remaining = {}
        for device in devices:
            key = device["device_id"]
            caps = device.get("possible_commands")
            denied = {action for action in self._event_denied_commands.get(key, ())
                      if capability_status(caps, action, explicit=True) != "allowed"}
            if denied:
                remaining[key] = denied
            if key in controlled_denials:
                permissions = device.get("permissions")
                permissions = permissions if isinstance(permissions, dict) else {}
                if permissions.get("Control") is not True:
                    device["permissions"] = {**permissions, "Control": False}
        self._event_denied_commands = remaining
        self.devices = devices
        self.event_log.add("discovery_ok", stage="discovery", count=len(devices))
        _LOGGER.info("Tecel: device discovery succeeded (%d devices)", len(devices))
        self.schema_evidence.observe_devices(devices)
        self.schema_evidence.inventory.observe("discovery_result", result)
        if devices:
            await self.watch_devices([d["device_id"] for d in devices])
        self._session_discovered = True
        if not devices:
            self.watch_confirmed = True
            self._catalog_callback([])
            self.devices_ready.set()
        # A valid EventObject can be received before the subscription completion.

    async def receive_messages(self):
        for record in self._early_records:
            await self._handle_record(record)
        self._early_records = []
        async for message in self.websocket:
            self.last_message_time = time.monotonic()
            for record in self._parser.feed(message):
                await self._handle_record(record)

    async def send_proactive_pings(self):
        while self.running:
            await asyncio.sleep(self.ping_interval)
            await asyncio.wait_for(self.send_ping(), 5)

    async def check_connection_health(self):
        started = time.monotonic()
        while self.running:
            await asyncio.sleep(5)
            now = time.monotonic()
            if now - self.last_message_time > self.message_timeout:
                raise TimeoutError("Cloud transport silent")
            if not self.watch_confirmed and now - started > 30:
                raise TimeoutError("Discovery incomplete")
            # A quiet parked vehicle is not evidence of a broken socket.

    async def _run_session(self):
        if not await self.connect_websocket():
            return
        self.last_message_time = time.monotonic()
        self.last_event_time = 0
        await asyncio.wait_for(self.send_handshake(), 5)
        if not await self.receive_handshake_response():
            raise ProtocolError("Handshake failed")
        await asyncio.wait_for(self.send_ping(), 5)
        await asyncio.wait_for(self.get_devices(), 5)
        tasks = [asyncio.create_task(coro()) for coro in (
            self.receive_messages, self.send_proactive_pings, self.check_connection_health
        )]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _disconnect(self):
        # Revoke admission before the first await: auxiliary close can take
        # several seconds while the primary is already being torn down.
        self.watch_confirmed = self._session_discovered = False
        active = [window.task for window in self._active_refreshes.values()
                  if window.task is not None]
        for task in active:
            task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        self._active_refreshes.clear()
        self._command_wake_receipts.clear()
        manual, self._manual_watch_task = self._manual_watch_task, None
        if manual is not None:
            manual.cancel()
            await asyncio.gather(manual, return_exceptions=True)
        self._manual_watch_invocation = None
        self._cache_windows.clear()
        self._watch_replays.clear()
        self._manual_delivery = None
        self._split.clear()
        self._post_guards.clear()
        self._manual_watch_replay_until = 0.0
        self._command_watch_replay_until = 0.0
        for device_id in tuple(self._post):
            self._cancel_post(device_id)
        sends = tuple(self._post_sends)
        for task in sends:
            task.cancel()
        if sends:
            await asyncio.gather(*sends, return_exceptions=True)
        self._command_pending_cache.clear()
        self._retired_cache.clear()
        self.watch_invocation_id = None
        self.get_devices_invocation_id = None
        self.device_states = {}
        self.field_observed_at = {}
        self.field_observed_monotonic = {}
        self._tecel_autostart.clear()
        self._tecel_timer_observed.clear()
        self._active_timers.clear()
        self._timer_phase_veto.clear()
        self._pending_timers.clear()
        self._extend_veto.clear()
        self._retained_start_baseline.clear()
        self._retained_start_groups.clear()
        self._retained_start_veto.clear()
        self._manual_start_generation.clear()
        for attempt in self._retained_start_attempts.values():
            attempt.phase_on_at = attempt.physical_on_at = None
            attempt.fresh_off_at = 0
        self._cleanup_pending_invocations()
        websocket, self.websocket = self.websocket, None
        self.connection_id = None
        try:
            self._disconnect_callback()
        finally:
            if websocket is not None:
                try:
                    await asyncio.wait_for(websocket.close(), 5)
                except (ConnectionClosed, TimeoutError, OSError, CloudError):
                    pass

    async def run(self):
        """Recover from startup failures and isolate each socket generation."""
        self.running = True
        try:
            while self.running:
                started = time.monotonic()
                retry_after = 0
                try:
                    if self.check_auth_validity() or await self.authenticate():
                        await self._run_session()
                except WatchSubscriptionDenied:
                    # Do not keep resending an explicitly refused initial watch.
                    # This is not a claim that the account itself is revoked.
                    break
                except InvalidCredentials:
                    self.event_log.add("reauth_required", stage=self.stage)
                    self._auth_failed_callback()
                    break
                except AccessDenied:
                    # Do not change identity, credentials or retry to defeat
                    # a provider policy refusal. Operator action is required.
                    self.access_denied = True
                    self.event_log.add("access_denied", stage=self.stage)
                    _LOGGER.warning("Cloud access refused at stage %s; automatic reconnect stopped", self.stage)
                    break
                except CloudError as exc:
                    retry_after = exc.retry_after
                    self.event_log.add("session_error", stage=self.stage, error_kind=type(exc).__name__)
                    _LOGGER.warning("Cloud session ended at stage %s (%s): %s",
                                    self.stage, type(exc).__name__, exc.safe_detail())
                except Exception as exc:
                    self.event_log.add("session_error", stage=self.stage, error_kind=type(exc).__name__)
                    _LOGGER.warning("Cloud session ended at stage %s (%s)", self.stage, type(exc).__name__)
                finally:
                    stable = self._session_discovered and time.monotonic() - started >= 60
                    await self._disconnect()
                    self.event_log.add("session_closed", stage=self.stage)
                if not self.running:
                    break
                self.reconnect_attempts = 0 if stable else self.reconnect_attempts + 1
                delay = min(60, self.reconnect_delay * 2 ** min(self.reconnect_attempts, 4))
                self.reconnect_count += 1
                delay = max(retry_after, random.uniform(delay * 0.8, delay))
                self.event_log.add("reconnect_scheduled", delay_seconds=delay)
                _LOGGER.info("Tecel: reconnect scheduled in %.1f seconds", delay)
                await asyncio.sleep(delay)
        finally:
            self.running = False

    def stop(self):
        self._stopped = True
        self.running = False
        for tick in self._availability_ticks.values():
            tick.cancel()
        self._availability_ticks.clear()
        for device_id in tuple(self._post):
            self._cancel_post(device_id)
