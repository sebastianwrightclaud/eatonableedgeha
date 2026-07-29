"""Automatic UDP key rotation for Eaton AbleEdge breakers.

Eaton expires locally provisioned UDP keys after 7 days. When cloud
credentials are configured, this manager provisions a fresh unicast key
through the Smart Breaker API before the current one expires, verifies the
new key with a local SBLCP handshake, and only then swaps it into the
running client and persists it on the config entry. If anything goes
wrong the old key stays in place and a repair issue is raised.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval

from .const import (
    CONF_CLOUD_BASE_URL,
    CONF_CLOUD_CLIENT_ID,
    CONF_CLOUD_CLIENT_SECRET,
    CONF_CLOUD_DEVICE_ID,
    CONF_CLOUD_KEY_ID,
    CONF_CLOUD_SUBSCRIPTION_KEY,
    CONF_KEY_CREATED_AT,
    CONF_UDP_KEY,
    DOMAIN,
    ISSUE_ROTATION_FAILED,
)
from .coordinator import AbleEdgeConfigEntry
from .em_api import DEFAULT_BASE_URL, EmApiError, EmCloudClient
from .sblcp import SblcpClient, SblcpError

_LOGGER = logging.getLogger(__name__)

# Rotate well before Eaton's 7-day expiry.
KEY_MAX_AGE = timedelta(days=5)
# How often to check whether rotation is due.
CHECK_INTERVAL = timedelta(hours=6)
# The cloud pushes the new key to the breaker over the breaker's own cloud
# connection; give it time to arrive before each verification attempt.
VERIFY_DELAYS = (5, 10, 15, 30, 60)


class KeyRotationManager:
    """Rotates one config entry's UDP key via the Eaton cloud API."""

    def __init__(self, hass: HomeAssistant, entry: AbleEdgeConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        """Rotation is enabled when cloud credentials are configured."""
        options = self._entry.options
        return bool(
            options.get(CONF_CLOUD_CLIENT_ID)
            and options.get(CONF_CLOUD_CLIENT_SECRET)
        )

    @property
    def key_age(self) -> timedelta | None:
        """Age of the current UDP key, if known."""
        created_at = self._entry.data.get(CONF_KEY_CREATED_AT)
        if not created_at:
            return None
        try:
            created = datetime.fromisoformat(created_at)
        except ValueError:
            return None
        return datetime.now(timezone.utc) - created

    @callback
    def async_start(self) -> None:
        """Begin periodic rotation checks (no-op when disabled)."""
        # Record when we first saw this key so age tracking works for
        # entries configured before rotation support existed.
        if CONF_KEY_CREATED_AT not in self._entry.data:
            self._hass.config_entries.async_update_entry(
                self._entry,
                data={
                    **self._entry.data,
                    CONF_KEY_CREATED_AT: datetime.now(timezone.utc).isoformat(),
                },
            )
        if not self.enabled:
            return
        self._entry.async_on_unload(
            async_track_time_interval(
                self._hass, self._async_check_due, CHECK_INTERVAL
            )
        )
        # Also check shortly after startup in case rotation came due while
        # Home Assistant was down.
        self._entry.async_create_background_task(
            self._hass, self._async_check_due(), name=f"{DOMAIN} rotation check"
        )

    async def _async_check_due(self, _now: datetime | None = None) -> None:
        if not self.enabled:
            return
        age = self.key_age
        if age is None or age >= KEY_MAX_AGE:
            await self.async_rotate()

    async def async_rotate(self) -> bool:
        """Rotate the key now. Returns True on success."""
        async with self._lock:
            return await self._async_rotate_locked()

    async def _async_rotate_locked(self) -> bool:
        options = self._entry.options
        coordinator = self._entry.runtime_data
        device_cloud_id = (
            options.get(CONF_CLOUD_DEVICE_ID) or coordinator.device_id
        )
        cloud = EmCloudClient(
            session=async_get_clientsession(self._hass),
            client_id=options[CONF_CLOUD_CLIENT_ID],
            client_secret=options[CONF_CLOUD_CLIENT_SECRET],
            subscription_key=options.get(CONF_CLOUD_SUBSCRIPTION_KEY) or None,
            base_url=options.get(CONF_CLOUD_BASE_URL) or DEFAULT_BASE_URL,
        )

        _LOGGER.info(
            "Rotating UDP key for %s (device %s)",
            self._entry.title,
            device_cloud_id,
        )
        try:
            new_key, cloud_key_id = await cloud.async_rotate_device_key(
                device_cloud_id
            )
        except EmApiError as err:
            self._async_report_failure(
                f"Provisioning a new UDP key via the Eaton cloud API failed: {err}"
            )
            return False

        if not await self._async_verify_key(new_key):
            self._async_report_failure(
                "The cloud API issued a new UDP key, but the breaker did not"
                " accept a handshake signed with it. The previous key remains"
                " in use."
            )
            return False

        # The new key works: swap it into the live client and persist it.
        coordinator.client.update_key(new_key)
        old_key_id = self._entry.data.get(CONF_CLOUD_KEY_ID)
        self._hass.config_entries.async_update_entry(
            self._entry,
            data={
                **self._entry.data,
                CONF_UDP_KEY: new_key.hex(),
                CONF_KEY_CREATED_AT: datetime.now(timezone.utc).isoformat(),
                CONF_CLOUD_KEY_ID: cloud_key_id,
            },
        )
        ir.async_delete_issue(
            self._hass, DOMAIN, f"{ISSUE_ROTATION_FAILED}_{self._entry.entry_id}"
        )
        if old_key_id and old_key_id != cloud_key_id:
            await cloud.async_delete_key(old_key_id)
        _LOGGER.info("UDP key rotated successfully for %s", self._entry.title)
        return True

    async def _async_verify_key(self, new_key: bytes) -> bool:
        """Handshake with the breaker using the new key (with patience:
        the cloud needs time to push the key to the breaker)."""
        client = SblcpClient(self._entry.data[CONF_HOST], new_key)
        try:
            await client.async_connect()
            for delay in VERIFY_DELAYS:
                await asyncio.sleep(delay)
                try:
                    await client.async_handshake()
                except SblcpError:
                    continue
                return True
            return False
        finally:
            client.close()

    @callback
    def _async_report_failure(self, message: str) -> None:
        _LOGGER.error(
            "UDP key rotation failed for %s: %s", self._entry.title, message
        )
        age = self.key_age
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            f"{ISSUE_ROTATION_FAILED}_{self._entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_ROTATION_FAILED,
            translation_placeholders={
                "name": self._entry.title,
                "error": message,
                "key_age_days": (
                    f"{age.total_seconds() / 86400:.1f}" if age else "unknown"
                ),
            },
        )
