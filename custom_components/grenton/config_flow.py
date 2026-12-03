"""Config flow for the Grenton integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST
from homeassistant.exceptions import HomeAssistantError

from .client import GrentonError
from .const import CONF_ENCRYPTION_KEY, CONF_INIT_VECTOR, DOMAIN
from .coordinator import async_read_clu_file, create_client
from .objects import CONFIG_JSON_PATH, CluConfig, ObjectsParseError, parse_config

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_ENCRYPTION_KEY): str,
        vol.Required(CONF_INIT_VECTOR): str,
    }
)


class CannotConnect(HomeAssistantError):
    """The CLU did not answer, or answered with something unreadable."""


class InvalidAuth(HomeAssistantError):
    """The key or IV is not valid."""


async def async_validate_input(data: dict[str, Any]) -> CluConfig:
    """Check the CLU answers ``checkAlive()`` and serves its ``CONFIG.JSON``.

    A wrong key looks the same as no CLU at all: the CLU ignores requests it
    cannot decrypt.
    """
    try:
        client = create_client(
            data[CONF_HOST], data[CONF_ENCRYPTION_KEY], data[CONF_INIT_VECTOR]
        )
    except ValueError as err:
        raise InvalidAuth(str(err)) from err
    try:
        await client.connect()
        await client.check_alive()
        return parse_config(await async_read_clu_file(client, CONFIG_JSON_PATH))
    except (OSError, GrentonError, ObjectsParseError) as err:
        raise CannotConnect(str(err)) from err
    finally:
        await client.close()


class GrentonConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a CLU from its address and the project's key and IV."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._async_abort_entries_match({CONF_HOST: user_input[CONF_HOST]})
            try:
                config = await async_validate_input(user_input)
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except CannotConnect as err:
                _LOGGER.debug("Cannot reach the CLU: %s", err)
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error validating the CLU")
                errors["base"] = "unknown"
            else:
                serial = str(config.serial)
                await self.async_set_unique_id(serial)
                self._abort_if_unique_id_configured(
                    updates={CONF_HOST: user_input[CONF_HOST]}
                )
                return self.async_create_entry(title=serial, data=user_input)

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )
