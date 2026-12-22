"""Installation-scoped metadata for the assigned Tecel HA client."""
from __future__ import annotations

import asyncio
import platform
from uuid import UUID, uuid4

from homeassistant.helpers.storage import Store
from homeassistant.loader import async_get_integration

from .const import DOMAIN

_STORAGE_KEY = f"{DOMAIN}.tecel_identity"
_LOCK_KEY = f"{_STORAGE_KEY}.lock"


async def async_tecel_client_data(hass):
    """Reuse one random identity across config flows, entries and restarts."""
    lock = hass.data.setdefault(_LOCK_KEY, asyncio.Lock())
    async with lock:
        store = Store(hass, 1, _STORAGE_KEY, private=True)
        data = await store.async_load()
        if data is None:
            data = {"installation_id": uuid4().hex}
            await store.async_save(data)
        # Do not silently rotate malformed persisted identities.
        installation_id = data["installation_id"]
        if not isinstance(installation_id, str) or UUID(installation_id).hex != installation_id:
            raise ValueError("Invalid persisted Tecel installation identity")
    integration = await async_get_integration(hass, DOMAIN)
    result = {
        "AppName": "RAK Car Integration",
        "UniqueId": installation_id,
    }
    if integration.version is not None:
        result["AppVersion"] = str(integration.version)
    system = await hass.async_add_executor_job(platform.system)
    release = await hass.async_add_executor_job(platform.release)
    os_version = " ".join(part for part in (system, release) if part)
    if os_version:
        result["OsVersion"] = os_version
    return result
