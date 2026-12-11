"""Config flow for RAK Car Integration integration."""
from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.exceptions import HomeAssistantError, TemplateError
from homeassistant.helpers import selector
from homeassistant.helpers.template import Template

from .const import DOMAIN, CONF_EMAIL, CONF_PASSWORD
from .client import RakCarClient
from .custom_sensor import CONF_CUSTOM_SENSORS
from .http_transport import CloudError, InvalidCredentials
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): str,
        vol.Required(CONF_PASSWORD): str,
    }
)


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, Any]:
    """Validate the user input allows us to connect.

    Data has the keys from STEP_USER_DATA_SCHEMA with values provided by the user.
    """
    # Test authentication
    client = RakCarClient(
        data[CONF_EMAIL],
        data[CONF_PASSWORD],
        lambda device_id, state: None,
        session=async_get_clientsession(hass),
    )
    try:
        await client.authenticate()
    except InvalidCredentials:
        raise InvalidAuth from None
    except CloudError:
        raise CannotConnect from None

    # Return info that you want to store in the config entry.
    return {"title": data[CONF_EMAIL]}


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for RAK Car Integration."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return CustomSensorOptionsFlow()

    async def async_step_reauth(self, entry_data):
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        entry = self._get_reauth_entry()
        errors = {}
        if user_input is not None:
            data = {**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
            try:
                await validate_input(self.hass, data)
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(entry, data_updates=data)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            errors=errors,
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                info = await validate_input(self.hass, user_input)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.warning("Unexpected cloud validation error")
                errors["base"] = "unknown"
            else:
                # Check if already configured
                await self.async_set_unique_id(user_input[CONF_EMAIL])
                self._abort_if_unique_id_configured()

                return self.async_create_entry(title=info["title"], data=user_input)

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )


class CustomSensorOptionsFlow(config_entries.OptionsFlowWithReload):
    """Manage custom sensors in the integration's configuration menu."""

    def _definitions(self):
        return dict(self.config_entry.options.get(CONF_CUSTOM_SENSORS, {}))

    def _save(self, definitions):
        return self.async_create_entry(
            title="",
            data={**self.config_entry.options, CONF_CUSTOM_SENSORS: definitions},
        )

    async def async_step_init(self, user_input=None):
        menu = ["add_custom_sensor"]
        if self._definitions():
            menu.extend(["edit_custom_sensor", "delete_custom_sensor"])
        return self.async_show_menu(step_id="init", menu_options=menu)

    def _vehicles(self):
        coordinator = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        if coordinator is None:
            return {}
        return {
            str(info["device_id"]): str(info.get("name") or f"RakCar {info['device_id']}")
            for info in coordinator.catalog
        }

    @staticmethod
    def _select(choices):
        return selector.SelectSelector(selector.SelectSelectorConfig(
            options=[{"value": key, "label": label} for key, label in choices.items()],
            mode=selector.SelectSelectorMode.DROPDOWN,
        ))

    async def async_step_add_custom_sensor(self, user_input=None):
        self._editing_id = None
        return await self._sensor_form("add_custom_sensor", user_input)

    async def async_step_edit_custom_sensor(self, user_input=None):
        definitions = self._definitions()
        if not definitions:
            return await self.async_step_init()
        if user_input is not None and user_input["sensor_id"] in definitions:
            self._editing_id = user_input["sensor_id"]
            return await self.async_step_edit_custom_sensor_details()
        return self.async_show_form(
            step_id="edit_custom_sensor",
            data_schema=vol.Schema({
                vol.Required("sensor_id"): self._select(self._sensor_choices(definitions))
            }),
        )

    async def async_step_edit_custom_sensor_details(self, user_input=None):
        return await self._sensor_form("edit_custom_sensor_details", user_input)

    async def _sensor_form(self, step_id, user_input):
        definitions = self._definitions()
        editing_id = self._editing_id
        if editing_id is not None and editing_id not in definitions:
            return await self.async_step_init()
        previous = definitions.get(editing_id, {})
        vehicles = self._vehicles()
        if previous:
            vehicles.setdefault(previous["device_id"], previous["device_id"])
        if not vehicles:
            return self.async_abort(reason="no_vehicles")

        errors = {}
        if user_input is not None:
            name = user_input["name"].strip()
            source = user_input["template"].strip()
            if not name or len(name) > 100:
                errors["name"] = "invalid_name"
            if user_input["device_id"] not in vehicles:
                errors["device_id"] = "invalid_vehicle"
            try:
                if not source or len(source) > 16000:
                    raise TemplateError("Invalid template length")
                Template(source, self.hass).ensure_valid()
            except TemplateError:
                errors["template"] = "invalid_template"
            if not errors:
                definitions[editing_id or uuid4().hex] = {
                    "name": name,
                    "device_id": user_input["device_id"],
                    "template": source,
                    "unit": user_input.get("unit", "").strip(),
                    "icon": user_input.get("icon", "").strip(),
                }
                return self._save(definitions)

        schema = vol.Schema({
            vol.Required("device_id"): self._select(vehicles),
            vol.Required("name"): selector.TextSelector(),
            vol.Required("template"): selector.TextSelector(
                selector.TextSelectorConfig(multiline=True)
            ),
            vol.Optional("unit"): selector.TextSelector(),
            vol.Optional("icon"): selector.IconSelector(),
        })
        suggested = dict(user_input if user_input is not None else previous)
        if len(vehicles) == 1:
            suggested.setdefault("device_id", next(iter(vehicles)))
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )

    def _sensor_choices(self, definitions):
        vehicles = self._vehicles()
        return {
            sensor_id: f"{definition['name']} — {vehicles.get(definition['device_id'], definition['device_id'])} ({sensor_id[:8]})"
            for sensor_id, definition in definitions.items()
        }

    async def async_step_delete_custom_sensor(self, user_input=None):
        definitions = self._definitions()
        if not definitions:
            return await self.async_step_init()
        if user_input is not None and user_input["sensor_id"] in definitions:
            del definitions[user_input["sensor_id"]]
            return self._save(definitions)
        return self.async_show_form(
            step_id="delete_custom_sensor",
            data_schema=vol.Schema({
                vol.Required("sensor_id"): self._select(self._sensor_choices(definitions))
            }),
        )


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""


class InvalidAuth(HomeAssistantError):
    """Error to indicate there is invalid auth."""
