"""Button platform for RAK Car Integration."""
from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN, BUTTON_TYPES
from .coordinator import RakCarDataUpdateCoordinator
from .entity_discovery import provider_supports_command, register_device_entities

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RakCar button based on a config entry."""
    coordinator: RakCarDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    def factory(device_info):
        entities = []
        device_id = device_info['device_id']

        device_name = device_info.get('name', f"RakCar {device_id}") if device_info else f"RakCar {device_id}"
        device_model = device_info.get('model', 'Unknown') if device_info else 'Unknown'

        for button_key, (name, command, icon) in BUTTON_TYPES.items():
            if not provider_supports_command(coordinator, device_id, command):
                continue
            entities.append(
                RakCarButton(
                    coordinator,
                    device_id,
                    device_name,
                    device_model,
                    button_key,
                    name,
                    command,
                    icon
                )
            )

            if callable(getattr(coordinator.client, "manual_command_available", None)):
                entities.append(RakCarManualButton(
                    coordinator, device_id, device_name, device_model,
                    "manual_" + button_key, name + " (Manual)", command, icon))
        return entities

    register_device_entities(entry, coordinator, async_add_entities, factory)


class RakCarButton(CoordinatorEntity, ButtonEntity):
    """Representation of a RakCar button."""

    def __init__(
        self,
        coordinator: RakCarDataUpdateCoordinator,
        device_id: int,
        device_name: str,
        device_model: str,
        button_key: str,
        name: str,
        command: str,
        icon: str,
    ) -> None:
        """Initialize the button."""
        super().__init__(coordinator)
        self._device_id = device_id
        self._device_name = device_name
        self._button_key = button_key
        self._command = command

        # Entity name and ID
        self._attr_name = name  # Friendly name shown in UI
        self._attr_unique_id = f"rak_car_{device_id}_{button_key}"
        self.entity_id = f"button.rak_car_{device_id}_{button_key}"  # Force entity_id
        self._attr_icon = icon

        # Device info for grouping
        self._attr_device_info = {
            "identifiers": {(DOMAIN, str(device_id))},
            "name": device_name,
            "manufacturer": getattr(coordinator.client, "manufacturer", "Vehicle telematics"),
            "model": device_model,
            "suggested_area": "Garage",
        }

    async def async_press(self) -> None:
        """A successful return only indicates a cloud completion."""
        if not self.available:
            raise HomeAssistantError("Command unavailable")
        if not await self.coordinator.client.send_command(self._device_id, self._command):
            raise HomeAssistantError("Cloud command outcome unavailable; do not retry automatically")

    @property
    def available(self) -> bool:
        return self.coordinator.client.command_available(self._device_id, self._command)


class RakCarManualButton(RakCarButton):
    """Explicit local user action, not the ordinary automation button.

    Require direct HA user context, reject background/child contexts and
    recheck provider policy. Manually started scripts can inherit user context;
    these separate buttons are not intended for scripts or automations.
    """

    @property
    def available(self) -> bool:
        return self.coordinator.client.manual_command_available(self._device_id, self._command)

    async def async_press(self) -> None:
        context = getattr(self, "_context", None)
        if context is None or not context.user_id or context.parent_id is not None:
            raise HomeAssistantError("Manual command requires a direct authenticated user")
        if not self.available:
            raise HomeAssistantError("Manual command unavailable")
        if not await self.coordinator.client.send_manual_command(self._device_id, self._command):
            raise HomeAssistantError("Cloud command outcome unavailable; do not retry automatically")
