"""The RAK Car Integration integration."""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from .http_transport import CloudError, InvalidCredentials

from .client import RakCarClient
from .const import DOMAIN, CONF_EMAIL, CONF_PASSWORD
from .coordinator import RakCarDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.BUTTON, Platform.DEVICE_TRACKER]


async def _setup_www_files(hass: HomeAssistant) -> None:
    """Copy visualization files (SVG, PNG) to www directory."""
    try:
        # Source: integration's www directory
        integration_path = Path(__file__).parent
        source_dir = integration_path / "www" / "rak_car"

        # Destination: HA's www directory
        www_dir = Path(hass.config.path("www"))
        dest_dir = www_dir / "rak_car"

        if not source_dir.exists():
            _LOGGER.debug("No www files found in integration directory")
            return

        # Create destination directory with proper permissions
        def setup_dest_dir():
            if dest_dir.exists():
                # Fix permissions if directory already exists
                try:
                    dest_dir.chmod(0o755)
                    _LOGGER.debug("Fixed permissions for existing www/rak_car/ directory")
                except Exception as e:
                    _LOGGER.warning(f"Could not fix permissions for www/rak_car/: {e}")
            else:
                # Create with proper permissions
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest_dir.chmod(0o755)

        await hass.async_add_executor_job(setup_dest_dir)

        # Copy all SVG and PNG files
        copied_count = 0
        for file in source_dir.glob("*"):
            if file.suffix in [".svg", ".png"]:
                dest_file = dest_dir / file.name
                try:
                    # Always overwrite to ensure latest version
                    def copy_with_perms():
                        shutil.copy2(file, dest_file)
                        dest_file.chmod(0o644)

                    await hass.async_add_executor_job(copy_with_perms)
                    copied_count += 1
                except Exception as e:
                    _LOGGER.warning(f"Failed to copy {file.name}: {e}")

        if copied_count > 0:
            _LOGGER.info(f"Installed {copied_count} files to www/rak_car/")

    except PermissionError:
        _LOGGER.error("Permission denied when copying SVG files. Check file permissions for /config/www/")
    except Exception as e:
        _LOGGER.warning(f"Failed to setup www files: {e}")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up RakCar from a config entry."""
    # Copy SVG files on first setup
    await _setup_www_files(hass)

    email = entry.data[CONF_EMAIL]
    password = entry.data[CONF_PASSWORD]

    # Create coordinator
    coordinator = RakCarDataUpdateCoordinator(hass, None)

    # Create client with coordinator callback that schedules updates in HA event loop
    def state_update_callback(device_id: int, state: dict) -> None:
        """Schedule state update in HA event loop."""
        coordinator.handle_device_update(device_id, state)

    client = RakCarClient(
        email,
        password,
        state_update_callback,
        coordinator.handle_disconnect,
        session=async_get_clientsession(hass),
        auth_failed_callback=lambda: entry.async_start_reauth(hass),
    )
    try:
        await client.authenticate()
    except InvalidCredentials:
        raise ConfigEntryAuthFailed("Cloud authentication rejected") from None
    except CloudError:
        raise ConfigEntryNotReady("Cloud authentication unavailable") from None

    # Store client in coordinator
    coordinator.client = client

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
    task = hass.async_create_task(start_client_task())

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

    # Setup platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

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
