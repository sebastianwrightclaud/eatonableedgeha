"""Config flow for the Eaton AbleEdge integration."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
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
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_CLOUD_BASE_URL,
    CONF_CLOUD_CLIENT_ID,
    CONF_CLOUD_CLIENT_SECRET,
    CONF_CLOUD_DEVICE_ID,
    CONF_CLOUD_SUBSCRIPTION_KEY,
    CONF_KEY_CREATED_AT,
    CONF_UDP_KEY,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .em_api import DEFAULT_BASE_URL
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
                            CONF_KEY_CREATED_AT: datetime.now(
                                timezone.utc
                            ).isoformat(),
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
                            CONF_KEY_CREATED_AT: datetime.now(
                                timezone.utc
                            ).isoformat(),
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
    """Options flow: polling interval and cloud key-rotation credentials."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options menu."""
        return self.async_show_menu(
            step_id="init", menu_options=["polling", "key_rotation"]
        )

    async def async_step_polling(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the polling interval."""
        if user_input is not None:
            return self.async_create_entry(
                data={
                    **self.config_entry.options,
                    CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                }
            )

        return self.async_show_form(
            step_id="polling",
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

    async def async_step_key_rotation(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage cloud credentials for automatic UDP key rotation.

        Leaving client ID/secret empty disables automatic rotation.
        """
        if user_input is not None:
            options = {
                key: value
                for key, value in self.config_entry.options.items()
                if not key.startswith("cloud_")
            }
            for key in (
                CONF_CLOUD_BASE_URL,
                CONF_CLOUD_CLIENT_ID,
                CONF_CLOUD_CLIENT_SECRET,
                CONF_CLOUD_SUBSCRIPTION_KEY,
                CONF_CLOUD_DEVICE_ID,
            ):
                if value := (user_input.get(key) or "").strip():
                    options[key] = value
            return self.async_create_entry(data=options)

        options = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_CLOUD_BASE_URL,
                    description={
                        "suggested_value": options.get(
                            CONF_CLOUD_BASE_URL, DEFAULT_BASE_URL
                        )
                    },
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
                vol.Optional(
                    CONF_CLOUD_CLIENT_ID,
                    description={
                        "suggested_value": options.get(CONF_CLOUD_CLIENT_ID, "")
                    },
                ): TextSelector(),
                vol.Optional(
                    CONF_CLOUD_CLIENT_SECRET,
                    description={
                        "suggested_value": options.get(CONF_CLOUD_CLIENT_SECRET, "")
                    },
                ): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(
                    CONF_CLOUD_SUBSCRIPTION_KEY,
                    description={
                        "suggested_value": options.get(
                            CONF_CLOUD_SUBSCRIPTION_KEY, ""
                        )
                    },
                ): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(
                    CONF_CLOUD_DEVICE_ID,
                    description={
                        "suggested_value": options.get(CONF_CLOUD_DEVICE_ID, "")
                    },
                ): TextSelector(),
            }
        )
        return self.async_show_form(step_id="key_rotation", data_schema=schema)
