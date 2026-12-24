"""The RAK Car Integration integration."""
from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady, ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from .http_transport import CloudError, InvalidCredentials, AccessDenied

from .client import RakCarClient
from .tecel_identity import async_tecel_client_data
from .provider_clients import make_external_client
from .const import DOMAIN, CONF_EMAIL, CONF_PASSWORD
from .coordinator import RakCarDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.BUTTON, Platform.DEVICE_TRACKER]


async def _setup_www_files(hass: HomeAssistant) -> None:
    """Copy only bundled assets, using the executor and preserving user edits."""
    source = Path(__file__).parent / "www" / DOMAIN
    destination = Path(hass.config.path("www")) / DOMAIN

    def copy_assets():
        if not source.is_dir():
            return
        destination.mkdir(parents=True, exist_ok=True)
        for file in source.iterdir():
            if file.is_file() and file.suffix in {".svg", ".png"}:
                target = destination / file.name
                if not target.exists() and not target.is_symlink():
                    shutil.copyfile(file, target)

    try:
        await hass.async_add_executor_job(copy_assets)
    except OSError:
        _LOGGER.warning("Bundled dashboard assets could not be copied")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up RakCar from a config entry."""
    # Copy SVG files on first setup
    await _setup_www_files(hass)

    provider = entry.data.get("provider", "prizrak")

    # Create coordinator
    coordinator = RakCarDataUpdateCoordinator(hass, None, entry)

    # Create client with coordinator callback that schedules updates in HA event loop
    def state_update_callback(device_id: int, state: dict) -> None:
        """Schedule state update in HA event loop."""
        coordinator.handle_device_update(device_id, state)

    if provider == "prizrak":
        client = RakCarClient(
            entry.data[CONF_EMAIL],
            entry.data[CONF_PASSWORD],
            state_update_callback,
            coordinator.handle_disconnect,
            session=async_get_clientsession(hass),
            auth_failed_callback=lambda: entry.async_start_reauth(hass),
            catalog_callback=coordinator.handle_catalog,
            availability_callback=coordinator.async_update_listeners,
            allow_commands=True,
            client_data=await async_tecel_client_data(hass),
        )
    else:
        def save_provider_data(data):
            if dict(entry.data) != data:
                hass.config_entries.async_update_entry(entry, data=data)

        client = make_external_client(
            hass, entry.data, state_update_callback, coordinator.handle_disconnect,
            coordinator.handle_catalog, lambda: entry.async_start_reauth(hass),
            save_provider_data,
        )
    try:
        await client.authenticate()
    except InvalidCredentials:
        _LOGGER.warning("Cloud authentication rejected at stage %s", client.stage)
        raise ConfigEntryAuthFailed("Cloud authentication rejected") from None
    except AccessDenied:
        _LOGGER.warning("Cloud access denied at stage %s", client.stage)
        raise ConfigEntryError("Cloud access denied; review account permissions") from None
    except CloudError as exc:
        _LOGGER.warning("Cloud setup unavailable at stage %s (%s): %s",
                        client.stage, type(exc).__name__, exc.safe_detail())
        raise ConfigEntryNotReady(
            "Cloud authentication unavailable", retry_after=exc.retry_after or None
        ) from None

    except Exception as exc:
        _LOGGER.warning("Provider setup unavailable (%s)", type(exc).__name__)
        raise ConfigEntryNotReady("Provider setup unavailable") from None

    if provider != "prizrak":
        save_provider_data(client.data)

    # Store client in coordinator
    coordinator.client = client
    if provider == "zont":
        client.location_device_visible = coordinator.device_visible

    # Store coordinator
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = coordinator

    # Start client in background
    async def start_client_task():
        """Start the client in background."""
        try:
            await client.run()
        except Exception as e:
            _LOGGER.error("Cloud client stopped (%s)", type(e).__name__)

    # Create background task
    task = entry.async_create_background_task(hass, start_client_task(), "RAK Car cloud connection")

    # Store task for cleanup
    hass.data[DOMAIN][f"{entry.entry_id}_task"] = task

    # Wait for devices to be ready (with timeout)
    try:
        _LOGGER.info("Waiting for devices to be ready...")
        await asyncio.wait_for(client.devices_ready.wait(), timeout=90.0)
        _LOGGER.info("Devices are ready, setting up platforms")
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        client.stop()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        hass.data[DOMAIN].pop(entry.entry_id, None)
        hass.data[DOMAIN].pop(f"{entry.entry_id}_task", None)
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise ConfigEntryNotReady("Cloud device discovery timed out") from None

    # Setup platforms; failed forwarding must not leave the transport alive.
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        client.stop()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        hass.data[DOMAIN].pop(entry.entry_id, None)
        hass.data[DOMAIN].pop(f"{entry.entry_id}_task", None)
        raise

    # Reconnect is registered once; each loaded entry owns its client.
    if not hass.services.has_service(DOMAIN, "reconnect"):
        async def handle_reconnect(call):
            for configured in hass.config_entries.async_entries(DOMAIN):
                current = hass.data[DOMAIN].get(configured.entry_id)
                if current is not None and current.client.websocket is not None:
                    try:
                        await current.client.websocket.close()
                    except Exception:
                        _LOGGER.warning("Cloud reconnect request failed")
        hass.services.async_register(DOMAIN, "reconnect", handle_reconnect)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not unload_ok:
        return False
    coordinator: RakCarDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.client.stop()

    # Cancel the background task
    task = hass.data[DOMAIN].get(f"{entry.entry_id}_task")
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    hass.data[DOMAIN].pop(entry.entry_id)
    hass.data[DOMAIN].pop(f"{entry.entry_id}_task", None)
    if not hass.data[DOMAIN]:
        hass.services.async_remove(DOMAIN, "reconnect")
    return True


async def async_remove_config_entry_device(hass: HomeAssistant, entry: ConfigEntry, device_entry) -> bool:
    """Remove a local vehicle device through HA, never from the provider account.

    Removing the account itself uses HA's ordinary config-entry removal/unload.
    Persist hidden identifiers so an active cloud catalog cannot recreate them.
    """
    if getattr(device_entry, "config_entry_id", None) != entry.entry_id:
        return False
    identifiers = {str(identifier) for domain, identifier in device_entry.identifiers if domain == DOMAIN}
    if not identifiers:
        return False
    hidden = set(entry.options.get("hidden_devices", [])) | identifiers
    hass.config_entries.async_update_entry(entry, options={**entry.options, "hidden_devices": sorted(hidden)})
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is not None:
        for identifier in identifiers:
            coordinator.hide_device(identifier)
    return True
