"""Config flow for Smart Meter B Route integration."""

import logging
from typing import Any, override

from momonga import Momonga, MomongaConnectionFailure, MomongaSkJoinFailure
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_DEVICE, CONF_ID, CONF_PASSWORD
from homeassistant.helpers.selector import SerialPortSelector

from .const import DOMAIN, ENTRY_TITLE

_LOGGER = logging.getLogger(__name__)

DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_DEVICE): SerialPortSelector(),
        probatio.Required(CONF_ID): str,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
    }
)


def _validate_input(device: str, id: str, password: str) -> None:
    """Validate the user input allows us to connect."""
    with Momonga(dev=device, rbid=id, pwd=password):
        pass


class BRouteConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Smart Meter B Route."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        suggested_values: dict[str, Any] = {}
        if user_input is not None:
            try:
                await self.hass.async_add_executor_job(
                    _validate_input,
                    user_input[CONF_DEVICE],
                    user_input[CONF_ID],
                    user_input[CONF_PASSWORD],
                )
            except MomongaSkJoinFailure:
                errors["base"] = "invalid_auth"
            except MomongaConnectionFailure:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(
                    user_input[CONF_ID], raise_on_progress=False
                )
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=ENTRY_TITLE, data=user_input)
            suggested_values = {
                key: value for key, value in user_input.items() if key != CONF_PASSWORD
            }

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                DATA_SCHEMA, suggested_values
            ),
            errors=errors,
        )
