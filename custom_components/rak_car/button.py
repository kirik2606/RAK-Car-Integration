"""Button platform for RAK Car Integration."""
from __future__ import annotations

import logging
import re
from homeassistant.helpers import entity_registry as er

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN, BUTTON_TYPES
from .coordinator import RakCarDataUpdateCoordinator
from .entity_discovery import bind_catalog_names, provider_supports_command, register_device_entities

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RakCar button based on a config entry."""
    coordinator: RakCarDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities = bind_catalog_names(entry, coordinator, async_add_entities)

    # Remove only the duplicate identities introduced in RC7/RC8.
    registry = er.async_get(hass)
    suffixes = "|".join(re.escape(key) for key in ("guard_on", "guard_off", "autolaunch_on", "autolaunch_off"))
    for item in er.async_entries_for_config_entry(registry, entry.entry_id):
        if (item.platform == DOMAIN and item.domain == "button"
                and re.fullmatch(r"rak_car_[0-9]+_manual_(?:" + suffixes + r")", item.unique_id)):
            registry.async_remove(item.entity_id)

    def factory(device_info):
        entities = []
        device_id = device_info['device_id']

        device_name = device_info.get('name', f"RakCar {device_id}") if device_info else f"RakCar {device_id}"
        device_model = device_info.get('model', 'Unknown') if device_info else 'Unknown'

        entities.append(RakCarRefreshButton(coordinator, device_id, device_name, device_model))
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

        return entities

    register_device_entities(entry, coordinator, async_add_entities, factory)


class RakCarRefreshButton(CoordinatorEntity, ButtonEntity):
    """Request a read on this exact car without issuing vehicle commands."""

    _attr_has_entity_name = True
    _attr_translation_key = "refresh_data"
    _attr_icon = "mdi:refresh"

    def __init__(self, coordinator, device_id, device_name, device_model):
        super().__init__(coordinator)
        self._device_id = device_id
        self._attr_unique_id = f"rak_car_{device_id}_refresh_data"
        self.entity_id = f"button.rak_car_{device_id}_refresh_data"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, str(device_id))},
            "name": device_name,
            "manufacturer": getattr(coordinator.client, "manufacturer", "Vehicle telematics"),
            "model": device_model,
            "suggested_area": "Garage",
        }

    @property
    def available(self):
        return self.coordinator.vehicle_refresh_supported(self._device_id)

    async def async_press(self):
        status = await self.coordinator.async_request_vehicle_refresh(self._device_id, lambda: True)
        if status not in {"accepted", "reused"}:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=(
                "vehicle_refresh_deferred" if status == "deferred" else "vehicle_refresh_unavailable"))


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
        client = self.coordinator.client
        context = getattr(self, "_context", None)
        user_id = getattr(context, "user_id", None)
        explicit_user = isinstance(user_id, str) and bool(user_id) and context.parent_id is None
        prepare_start = getattr(client, "manual_tecel_start_generation", None)
        send_start = getattr(client, "send_manual_tecel_start", None)
        if self._command == "AutolaunchOn" and explicit_user and callable(prepare_start) and callable(send_start):
            generation = prepare_start(self._device_id)
            if not isinstance(generation, str) or not generation:
                raise HomeAssistantError("Command unavailable")
            sent = await send_start(self._device_id, generation)
        elif client.command_available(self._device_id, self._command):
            sent = await client.send_command(self._device_id, self._command)
        else:
            send_retained = getattr(client, "send_retained_manual_start", None)
            retained = getattr(client, "retained_manual_start_proof", None)
            if (self._command != "AutolaunchOn" or not explicit_user or not callable(retained)
                    or not callable(send_retained)):
                raise HomeAssistantError("Command unavailable")
            proof_generation = retained(self._device_id)
            if not isinstance(proof_generation, str) or not proof_generation:
                raise HomeAssistantError("Command unavailable")
            sent = await send_retained(self._device_id, proof_generation)
        if not sent:
            raise HomeAssistantError("Cloud command outcome unavailable; do not retry automatically")

    @property
    def available(self) -> bool:
        client = self.coordinator.client
        prepare_start = getattr(client, "manual_tecel_start_generation", None)
        if self._command == "AutolaunchOn" and callable(prepare_start):
            return prepare_start(self._device_id) is not None
        retained = getattr(client, "retained_manual_start_ready", None)
        return (client.command_available(self._device_id, self._command)
                or self._command == "AutolaunchOn" and callable(retained) and retained(self._device_id) is True)
