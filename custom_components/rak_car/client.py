"""RakCar monitoring client for Home Assistant."""
import asyncio
import websockets
import json
import requests
import urllib.parse
import logging
from typing import Optional, Dict, Any, Callable
import time
import hashlib
import base64
import random

from .protocol import RecordParser, ProtocolError
from .state_model import merge_state

_LOGGER = logging.getLogger(__name__)


class RakCarClient:
    """Client for RakCar monitoring system."""

    def __init__(
        self,
        email: str,
        password: str,
        state_callback: Callable[[int, Dict[str, Any]], None],
        disconnect_callback: Callable[[], None] | None = None,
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

        self.base_url = "https://monitoring.tecel.ru"
        self.passport_url = f"{self.base_url}/passport/api"
        self.ws_url = "wss://monitoring.tecel.ru"

        self.auth_token: Optional[str] = None
        self.connection_id: Optional[str] = None
        self.websocket: Optional[websockets.WebSocketClientProtocol] = None
        self.running = False
        self.reconnect_attempts = 0
        self.max_reconnect_attempts = 999999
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
        self.last_ping_time = 0

        # Event to signal when devices are ready
        self.devices_ready = asyncio.Event()

        # Track pending command invocations
        self.pending_invocations: Dict[str, asyncio.Future] = {}

        # Track GetDevices invocation id to detect its response
        self.get_devices_invocation_id: Optional[str] = None

        # App version (fetched once at startup)
        self.app_version: Optional[str] = None
        # Frontend web version (from passport.js?v=X.X.XXX)
        self.frontend_version: Optional[str] = None

    def _fetch_app_version_sync(self) -> str:
        """Fetch current app version from /passport/version_data API (synchronous)."""
        try:
            _LOGGER.info("Fetching app version from monitoring.tecel.ru...")
            response = requests.get(f"{self.base_url}/passport/version_data", timeout=10)
            if response.status_code != 200:
                raise Exception(f"Failed to fetch version_data: {response.status_code}")

            data = response.json()
            version = data.get("app_version")
            if not version:
                raise Exception("app_version not found in version_data response")

            _LOGGER.debug("Cloud operation detail omitted")
            return version

        except Exception as e:
            _LOGGER.debug("Cloud operation detail omitted")
            return "296.0.0.0"

    def _get_fingerprint_token(self) -> str:
        """Generate fingerprint token for vtoken."""
        # Fetch version on first use
        if not self.app_version:
            self.app_version = self._fetch_app_version_sync()

        data = {
            "VTokenKey": "x-vtoken",
            "FingerPrint": hashlib.md5("browser_fingerprint".encode()).hexdigest(),
            "UniqId": "mit9hov5mit9hov6mit9hov7mit9hov8",
            "AppVersion": self.app_version,
            "Service": ""
        }
        return base64.b64encode(json.dumps(data).encode()).decode()

    def _authenticate_sync(self) -> bool:
        """Synchronous authentication - internal use only."""
        try:
            _LOGGER.debug("Cloud operation detail omitted")

            headers = {
                'content-type': 'application/json',
                'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
                'x-vtoken': self._get_fingerprint_token()
            }

            # Step 1: CheckLogin
            check_payload = {
                "jsonrpc": "2.0",
                "id": int(time.time() * 1000),
                "method": "CheckLogin",
                "params": {
                    "login": self.login,
                    "language_code": "EN"
                }
            }

            response = requests.post(self.passport_url, json=check_payload, headers=headers, timeout=10)
            if response.status_code != 200:
                _LOGGER.debug("Cloud operation detail omitted")
                return False

            check_result = response.json()
            _LOGGER.debug("Cloud operation detail omitted")

            # Step 2: Authorization
            auth_payload = {
                "jsonrpc": "2.0",
                "id": int(time.time() * 1000),
                "method": "Authorization",
                "params": {
                    "login": self.login,
                    "password": self.password,
                    "forever": True,
                    "language_code": "EN"
                }
            }

            response = requests.post(self.passport_url, json=auth_payload, headers=headers, timeout=10)
            if response.status_code != 200:
                _LOGGER.debug("Cloud operation detail omitted")
                return False

            auth_result = response.json()
            _LOGGER.debug("Cloud operation detail omitted")

            # Check for x-atoken in response headers
            x_atoken = response.headers.get('x-atoken') or response.headers.get('X-AToken')

            if x_atoken:
                _LOGGER.debug("Cloud operation detail omitted")
                self.auth_token = x_atoken
                self.last_auth_time = time.monotonic()
                return True

            # Check if authorization was successful
            if 'result' in auth_result:
                result = auth_result['result']

                # Check for atoken in result
                if 'atoken' in result:
                    self.auth_token = result['atoken']
                    _LOGGER.debug("Cloud operation detail omitted")
                    self.last_auth_time = time.monotonic()
                    return True

                # Session created successfully
                if 'session_id' in result:
                    session_id = result['session_id']
                    _LOGGER.debug("Cloud operation detail omitted")
                    self.auth_token = session_id
                    self.last_auth_time = time.monotonic()
                    _LOGGER.warning("Using session_id as Atoken (may not work)")
                    return True
                else:
                    _LOGGER.debug("Cloud operation detail omitted")
                    return False
            else:
                _LOGGER.debug("Cloud operation detail omitted")
                error = auth_result.get('error', {})
                if error.get('message') == 'versionError':
                    _LOGGER.warning("Version error detected, will re-fetch app version on next attempt")
                    self.app_version = None
                return False

        except Exception as e:
            _LOGGER.debug("Cloud operation detail omitted")
            return False

    async def authenticate(self) -> bool:
        """Authenticate using login/password via passport API (async wrapper)."""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._authenticate_sync)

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
        frontend_ver = self.frontend_version or "1.0.174"
        return {
            "Type": 2154785295,
            "Atoken": self.auth_token,
            "ClientData": {
                "AppName": "Monitoring Web",
                "AppVersion": frontend_ver,
                "AppHost": "monitoring.tecel.ru",
                "UniqueId": hashlib.md5("browser_fingerprint".encode()).hexdigest(),
                "OsVersion": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
            },
            "Lang": "ru"
        }

    def _get_headers(self) -> Dict[str, str]:
        auth_payload = json.dumps(self._create_auth_payload())
        return {
            'accept': '*/*',
            'authorization': f'Bearer {auth_payload}',
            'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'x-signalr-user-agent': 'Microsoft SignalR/7.0'
        }

    def _negotiate_connection_sync(self) -> Optional[str]:
        """Synchronous connection negotiation - internal use only."""
        negotiate_url = f"{self.base_url}/api/Control/negotiate?negotiateVersion=1"
        try:
            _LOGGER.info("Negotiating SignalR connection...")
            response = requests.post(negotiate_url, headers=self._get_headers(), timeout=10)
            if response.status_code == 200:
                data = response.json()
                _LOGGER.debug("Cloud operation detail omitted")
                connection_token = data.get('connectionToken')
                _LOGGER.debug("Cloud operation detail omitted")
                return connection_token
            else:
                _LOGGER.debug("Cloud operation detail omitted")
                return None
        except Exception as e:
            _LOGGER.debug("Cloud operation detail omitted")
            return None

    async def negotiate_connection(self) -> Optional[str]:
        """Negotiate SignalR connection (async wrapper)."""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._negotiate_connection_sync)

    async def delete_connection(self, connection_id: str):
        """Delete an existing connection on the server."""
        try:
            delete_url = f"{self.base_url}/api/Control?id={connection_id}"
            _LOGGER.debug("Cloud operation detail omitted")

            loop = asyncio.get_event_loop()
            response = await loop.run_in_executor(
                None,
                lambda: requests.delete(delete_url, headers=self._get_headers(), timeout=5)
            )

            if response.status_code in [200, 204, 404]:
                _LOGGER.debug("Cloud operation detail omitted")
                return True
            else:
                _LOGGER.debug("Cloud operation detail omitted")
                return False
        except Exception as e:
            _LOGGER.debug("Cloud operation detail omitted")
            return False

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

    async def connect_websocket(self) -> bool:
        # Cleanup any pending commands from previous connection
        self._cleanup_pending_invocations()

        if not self.connection_id:
            self.connection_id = await self.negotiate_connection()
            if not self.connection_id:
                return False

        auth_payload = json.dumps(self._create_auth_payload())
        encoded_auth = urllib.parse.quote(auth_payload)
        ws_url = f"{self.ws_url}/api/Control?id={self.connection_id}&access_token={encoded_auth}"

        ws_headers = {'Origin': 'https://monitoring.tecel.ru'}

        try:
            _LOGGER.info("Connecting to WebSocket...")
            self.websocket = await websockets.connect(ws_url, additional_headers=ws_headers, compression=None)
            _LOGGER.info("WebSocket connected!")
            return True
        except Exception as e:
            # Check for status code in both old and new websockets exception formats
            status_code = None
            if hasattr(e, "status_code"):
                # Old format: InvalidStatusCode with direct status_code attribute
                status_code = e.status_code
            elif hasattr(e, "response") and hasattr(e.response, "status_code"):
                # New format: InvalidStatus with response.status_code attribute
                status_code = e.response.status_code

            if status_code:
                _LOGGER.debug("Cloud operation detail omitted")
                if status_code == 404:
                    _LOGGER.debug("Cloud operation detail omitted")
                    self.connection_id = None
                elif status_code == 401:
                    _LOGGER.debug("Cloud operation detail omitted")
                    self.auth_token = None
                elif status_code == 409:
                    _LOGGER.debug("Cloud operation detail omitted")
                    # Try to delete the existing connection
                    old_conn_id = self.connection_id
                    # Run delete in a new task to avoid blocking the reconnect loop
                    await self.delete_connection(old_conn_id)
                    # Force new negotiation immediately
                    self.connection_id = None
                elif status_code >= 500:
                    _LOGGER.debug("Cloud operation detail omitted")
                    self.connection_id = None
                else:
                    _LOGGER.debug("Cloud operation detail omitted")
                    self.connection_id = None
            else:
                # Not an HTTP status error, log as a generic WebSocket error
                _LOGGER.debug("Cloud operation detail omitted")
                # Reset connection_id for any connection error to force fresh negotiation
                self.connection_id = None

            return False

    async def send_handshake(self):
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
                        return True
        except (TimeoutError, ProtocolError, websockets.exceptions.ConnectionClosed):
            return False

    async def send_ping(self):
        ping_msg = {"type": 6}
        await self.websocket.send(json.dumps(ping_msg) + '\x1e')
        _LOGGER.debug("Ping sent")

    async def get_devices(self):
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
        self.invocation_counter += 1
        request = {
            "type": 1,
            "invocationId": str(self.invocation_counter),
            "target": "WatchDevice",
            "arguments": [{"device_ids": device_ids}]
        }
        await asyncio.wait_for(self.websocket.send(json.dumps(request, ensure_ascii=False) + '\x1e'), 5)
        _LOGGER.debug("Cloud operation detail omitted")

    def command_available(self, device_id, command):
        # Capability schema remains unverified. Keep the four-command allowlist.
        return (command in {"GuardOn", "GuardOff", "AutolaunchOn", "AutolaunchOff"}
                and self._session_discovered and self.websocket is not None
                and self.device_states.get(device_id, {}).get("connection_state") == "Connected"
                and device_id not in self._busy_devices)

    async def send_command(self, device_id, command, timeout=9.0):
        """One bounded attempt; completion is not physical confirmation."""
        if not self.command_available(device_id, command):
            return False
        self._busy_devices.add(device_id)
        self.invocation_counter += 1
        invocation_id = str(self.invocation_counter)
        request = {"type": 1, "invocationId": invocation_id, "target": command,
                   "arguments": [{"device_id": device_id}]}
        future = asyncio.get_running_loop().create_future()
        self.pending_invocations[invocation_id] = future
        try:
            async with asyncio.timeout(timeout):
                await self.websocket.send(json.dumps(request) + "\x1e")
                result = await future
                return result.get("success") is True
        except (TimeoutError, OSError, websockets.exceptions.ConnectionClosed):
            return False
        finally:
            self.pending_invocations.pop(invocation_id, None)
            if not future.done():
                future.cancel()
            self._busy_devices.discard(device_id)

    def handle_event_object(self, arguments):
        if not isinstance(arguments, list) or not arguments or not isinstance(arguments[0], dict):
            return
        event = arguments[0]
        device_id, patch = event.get("device_id"), event.get("device_state")
        if (not self._session_discovered or type(device_id) is not int
                or not isinstance(patch, dict) or not patch
                or device_id not in {d["device_id"] for d in self.devices}):
            return
        self.last_event_time = time.monotonic()
        snapshot = merge_state(self.device_states.get(device_id, {}), patch)
        self.device_states[device_id] = snapshot
        self._state_callback(device_id, snapshot)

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
        failed = (bool(error) or result is False
                  or isinstance(result, dict) and (bool(result.get("error"))
                                                    or result.get("success") is False))
        future = self.pending_invocations.get(invocation_id)
        if future is not None and not future.done():
            future.set_result({"success": not failed})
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
        self.devices = devices
        if devices:
            await self.watch_devices([d["device_id"] for d in devices])
        # Watch completion semantics need confirmation from a redacted fixture.
        self._session_discovered = True
        self.devices_ready.set()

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
            if not self._session_discovered and now - started > 30:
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
        self._session_discovered = False
        self.get_devices_invocation_id = None
        self.device_states = {}
        self._cleanup_pending_invocations()
        websocket, self.websocket = self.websocket, None
        self.connection_id = None
        try:
            self._disconnect_callback()
        finally:
            if websocket is not None:
                try:
                    await asyncio.wait_for(websocket.close(), 5)
                except (TimeoutError, OSError, websockets.exceptions.ConnectionClosed):
                    pass

    async def run(self):
        """Recover from startup failures and isolate each socket generation."""
        self.running = True
        try:
            while self.running:
                started = time.monotonic()
                try:
                    if self.check_auth_validity() or await self.authenticate():
                        await self._run_session()
                except Exception as exc:
                    _LOGGER.warning("Cloud session ended (%s)", type(exc).__name__)
                finally:
                    stable = self._session_discovered and time.monotonic() - started >= 60
                    await self._disconnect()
                if not self.running:
                    break
                self.reconnect_attempts = 0 if stable else self.reconnect_attempts + 1
                delay = min(60, self.reconnect_delay * 2 ** min(self.reconnect_attempts, 4))
                await asyncio.sleep(random.uniform(delay * 0.8, delay))
        finally:
            self.running = False

    def stop(self):
        self.running = False
