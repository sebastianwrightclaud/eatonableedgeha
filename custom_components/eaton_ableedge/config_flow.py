"""Config flow for the Eaton AbleEdge integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_SCAN_INTERVAL
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from .const import (
    CONF_UDP_KEY,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .coordinator import AbleEdgeConfigEntry
from .sblcp import (
    UDP_KEY_LENGTH,
    Handshake,
    SblcpClient,
    SblcpError,
    SblcpTimeoutError,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_UDP_KEY): str,
    }
)


def _parse_udp_key(value: str) -> bytes:
    """Parse the user-supplied UDP key (64 hex characters)."""
    key = bytes.fromhex(value.strip().replace(" ", "").replace(":", ""))
    if len(key) != UDP_KEY_LENGTH:
        raise ValueError(f"Key must be {UDP_KEY_LENGTH} bytes")
    return key


async def _async_validate(host: str, key: bytes) -> Handshake:
    """Try to handshake with the breaker."""
    client = SblcpClient(host, key)
    try:
        await client.async_connect()
        return await client.async_handshake()
    finally:
        client.close()


class AbleEdgeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the config flow for an AbleEdge breaker."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial (manual) step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                key = _parse_udp_key(user_input[CONF_UDP_KEY])
            except ValueError:
                errors[CONF_UDP_KEY] = "invalid_key"
            else:
                try:
                    handshake = await _async_validate(user_input[CONF_HOST], key)
                except SblcpTimeoutError:
                    errors["base"] = "cannot_connect"
                except SblcpError:
                    errors["base"] = "cannot_connect"
                except Exception:
                    _LOGGER.exception("Unexpected error validating breaker")
                    errors["base"] = "unknown"
                else:
                    await self.async_set_unique_id(
                        handshake.device_id, raise_on_progress=False
                    )
                    self._abort_if_unique_id_configured(
                        updates={CONF_HOST: user_input[CONF_HOST]}
                    )
                    return self.async_create_entry(
                        title=f"AbleEdge {handshake.device_id}",
                        data={
                            CONF_HOST: user_input[CONF_HOST],
                            CONF_UDP_KEY: key.hex(),
                        },
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow updating the breaker's IP address or rotated UDP key."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                key = _parse_udp_key(user_input[CONF_UDP_KEY])
            except ValueError:
                errors[CONF_UDP_KEY] = "invalid_key"
            else:
                try:
                    handshake = await _async_validate(user_input[CONF_HOST], key)
                except SblcpError:
                    errors["base"] = "cannot_connect"
                except Exception:
                    _LOGGER.exception("Unexpected error validating breaker")
                    errors["base"] = "unknown"
                else:
                    await self.async_set_unique_id(handshake.device_id)
                    self._abort_if_unique_id_mismatch()
                    return self.async_update_reload_and_abort(
                        entry,
                        data_updates={
                            CONF_HOST: user_input[CONF_HOST],
                            CONF_UDP_KEY: key.hex(),
                        },
                    )

        suggested = user_input or {CONF_HOST: entry.data[CONF_HOST]}
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, suggested
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: AbleEdgeConfigEntry,
    ) -> AbleEdgeOptionsFlow:
        """Create the options flow."""
        return AbleEdgeOptionsFlow()


class AbleEdgeOptionsFlow(OptionsFlow):
    """Options flow: polling interval."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(
                data={CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL])}
            )

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SCAN_INTERVAL,
                        default=self.config_entry.options.get(
                            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                        ),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_SCAN_INTERVAL,
                            max=MAX_SCAN_INTERVAL,
                            step=1,
                            unit_of_measurement="s",
                            mode=NumberSelectorMode.BOX,
                        )
                    )
                }
            ),
        )
