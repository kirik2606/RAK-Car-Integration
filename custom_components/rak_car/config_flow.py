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
from .http_transport import AccessDenied, CloudError, InvalidCredentials, TokenRejected
from .provider_auth import StarlineAuth, zont_token
from .provider_clients import make_external_client
from .provider_model import PROVIDERS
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
    except AccessDenied:
        raise
    except CloudError:
        raise CannotConnect from None

    # Return info that you want to store in the config entry.
    return {"title": data[CONF_EMAIL]}


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Select a cloud provider and follow its native auth flow."""

    VERSION = 1

    def __init__(self):
        self._reauth_entry = None
        self._star_auth = self._star_app_token = None
        self._star_username = self._star_password = None
        self._star_sms = self._star_captcha_sid = self._star_captcha_code = None
        self._star_captcha_url = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return CustomSensorOptionsFlow()

    @staticmethod
    def _secret():
        return selector.TextSelector(selector.TextSelectorConfig(
            type=selector.TextSelectorType.PASSWORD
        ))

    def _credentials(self):
        return vol.Schema({vol.Required(CONF_EMAIL): str,
                           vol.Required(CONF_PASSWORD): self._secret()})

    def _error(self, exc):
        if isinstance(exc, (InvalidAuth, InvalidCredentials, TokenRejected)):
            return "invalid_auth"
        if isinstance(exc, AccessDenied):
            return "access_denied"
        if isinstance(exc, (CannotConnect, CloudError, TimeoutError, OSError)):
            return "cannot_connect"
        _LOGGER.warning("Provider validation failed (%s)", type(exc).__name__)
        return "unknown"

    async def async_step_user(self, user_input=None):
        if user_input is not None:
            provider = user_input["provider"]
            if provider not in PROVIDERS:
                return self.async_abort(reason="unknown")
            return await getattr(self, "async_step_" + provider)()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required("provider"): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[{"value": key, "label": f"{name} · Experimental"}
                                 for key, name in PROVIDERS.items()],
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
            }),
        )

    async def async_step_reauth(self, entry_data):
        self._reauth_entry = self._get_reauth_entry()
        provider = self._reauth_entry.data.get("provider", "prizrak")
        return await getattr(self, "async_step_" + provider)()

    async def _finish(self, data, account_id, title):
        provider = data["provider"]
        unique = provider + ":" + str(account_id)
        if self._reauth_entry is not None:
            previous = self._reauth_entry.unique_id
            if previous not in (unique, str(account_id)) and not (
                provider == "prizrak" and previous and previous.casefold() == str(account_id)
            ):
                return self.async_abort(reason="wrong_account")
            return self.async_update_reload_and_abort(self._reauth_entry, data_updates=data)
        await self.async_set_unique_id(unique)
        self._abort_if_unique_id_configured()
        label = data.get(CONF_EMAIL)
        return self.async_create_entry(title=f"{title} · {label}" if label else title, data=data)

    async def _validate_external(self, data):
        client = make_external_client(self.hass, data, lambda device, state: None)
        await client.authenticate()
        if not client.initial_records:
            raise NoVehicles
        return client.data, client.account_id

    async def _password_provider(self, provider, user_input):
        errors = {}
        if user_input is not None:
            data = {**user_input, "provider": provider}
            try:
                if provider == "prizrak":
                    await validate_input(self.hass, data)
                    account_id = data[CONF_EMAIL].strip().casefold()
                else:
                    data, account_id = await self._validate_external(data)
            except NoVehicles:
                errors["base"] = "no_vehicles"
            except Exception as exc:
                errors["base"] = self._error(exc)
            else:
                return await self._finish(data, account_id, PROVIDERS[provider])
        schema = self._credentials()
        if self._reauth_entry is not None and self._reauth_entry.data.get(CONF_EMAIL):
            schema = self.add_suggested_values_to_schema(
                schema, {CONF_EMAIL: self._reauth_entry.data[CONF_EMAIL]}
            )
        return self.async_show_form(step_id=provider, data_schema=schema, errors=errors)

    async def async_step_prizrak(self, user_input=None):
        return await self._password_provider("prizrak", user_input)

    async def async_step_pandora(self, user_input=None):
        return await self._password_provider("pandora", user_input)

    async def async_step_zont(self, user_input=None):
        return self.async_show_menu(step_id="zont", menu_options=["zont_token", "zont_password"])

    async def _zont_credentials(self, step, user_input):
        errors = {}
        if user_input is not None:
            data = {**user_input, "provider": "zont"}
            try:
                if step == "zont_password":
                    data["token"] = await zont_token(
                        async_get_clientsession(self.hass), data[CONF_EMAIL],
                        data.pop(CONF_PASSWORD), data["client_email"]
                    )
                data, account_id = await self._validate_external(data)
            except NoVehicles:
                errors["base"] = "no_vehicles"
            except Exception as exc:
                errors["base"] = self._error(exc)
            else:
                return await self._finish(data, account_id, PROVIDERS["zont"])
        fields = {vol.Required(CONF_EMAIL): str, vol.Required("client_email"): str}
        fields[vol.Required("token" if step == "zont_token" else CONF_PASSWORD)] = self._secret()
        schema = vol.Schema(fields)
        if self._reauth_entry is not None:
            schema = self.add_suggested_values_to_schema(schema, {
                key: self._reauth_entry.data[key] for key in (CONF_EMAIL, "client_email")
                if key in self._reauth_entry.data
            })
        return self.async_show_form(step_id=step, data_schema=schema, errors=errors,
                                    description_placeholders={"zont_url": "https://my.zont.online/"} if step == "zont_token" else {})

    async def async_step_zont_token(self, user_input=None):
        return await self._zont_credentials("zont_token", user_input)

    async def async_step_zont_password(self, user_input=None):
        return await self._zont_credentials("zont_password", user_input)

    async def async_step_starline(self, user_input=None):
        errors = {}
        if user_input is not None:
            self._star_auth = StarlineAuth(async_get_clientsession(self.hass))
            try:
                self._star_app_token = await self._star_auth.application(
                    user_input["app_id"], user_input["app_secret"]
                )
            except Exception as exc:
                errors["base"] = self._error(exc)
            else:
                return await self.async_step_starline_login()
        return self.async_show_form(
            step_id="starline",
            description_placeholders={"developer_url": "https://my.starline.ru/developer"},
            data_schema=vol.Schema({vol.Required("app_id"): str,
                                    vol.Required("app_secret"): self._secret()}),
            errors=errors,
        )

    def _star_form(self, step, error=None):
        if step == "starline_login":
            schema = self._credentials()
            placeholders = {}
        elif step == "starline_captcha":
            schema = vol.Schema({vol.Required("captcha_code"): str})
            placeholders = {"captcha_url": self._star_captcha_url}
        else:
            schema = vol.Schema({vol.Required("sms_code"): self._secret()})
            placeholders = {}
        return self.async_show_form(
            step_id=step, data_schema=schema, description_placeholders=placeholders,
            errors={"base": error} if error else {},
        )

    async def async_step_starline_login(self, user_input=None):
        if user_input is None:
            return self._star_form("starline_login")
        self._star_username = user_input[CONF_EMAIL]
        self._star_password = user_input[CONF_PASSWORD]
        self._star_sms = self._star_captcha_sid = self._star_captcha_code = None
        return await self._star_attempt("starline_login")

    async def async_step_starline_captcha(self, user_input=None):
        if user_input is None:
            return self._star_form("starline_captcha")
        self._star_captcha_code = user_input["captcha_code"]
        return await self._star_attempt("starline_captcha")

    async def async_step_starline_mfa(self, user_input=None):
        if user_input is None:
            return self._star_form("starline_mfa")
        self._star_sms = user_input["sms_code"]
        return await self._star_attempt("starline_mfa")

    async def _star_attempt(self, previous_step):
        try:
            kind, value = await self._star_auth.login(
                self._star_app_token, self._star_username, self._star_password,
                self._star_sms, self._star_captcha_sid, self._star_captcha_code
            )
            if kind == "captcha":
                self._star_captcha_sid, self._star_captcha_url = value
                self._star_captcha_code = None
                return self._star_form("starline_captcha",
                    "invalid_auth" if previous_step == "starline_captcha" else None)
            if kind == "mfa":
                self._star_sms = None
                return self._star_form("starline_mfa",
                    "invalid_auth" if previous_step == "starline_mfa" else None)
            session = await self._star_auth.exchange(value)
            data, account_id = await self._validate_external({
                "provider": "starline", "starline_session": session,
            })
        except NoVehicles:
            return self.async_abort(reason="no_vehicles")
        except Exception as exc:
            return self._star_form(previous_step, self._error(exc))
        # Never persist StarLine password, application secret or challenge codes.
        self._star_auth = self._star_app_token = self._star_password = None
        self._star_sms = self._star_captcha_sid = self._star_captcha_code = None
        self._star_captcha_url = None
        return await self._finish(data, account_id, PROVIDERS["starline"])


class NoVehicles(HomeAssistantError):
    """No compatible vehicle was returned by the provider."""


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
