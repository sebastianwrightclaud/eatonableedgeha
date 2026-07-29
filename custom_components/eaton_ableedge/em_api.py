"""Minimal client for Eaton's cloud Smart Breaker API (EM API).

Used only for UDP key provisioning/rotation - all runtime breaker control
stays on the local network. Endpoints per the Eaton Smart Breaker API
documentation (https://api.em.eaton.com/docs):

* ``POST oauth/accesstoken`` - OAuth2 client-credentials token (1 h expiry)
* ``POST /udpKeys`` - generate a new UDP key
* ``POST /devices/{deviceId}/udpKeys`` - assign a UDP key to a device
* ``GET  /udpKeys/{keyId}`` - fetch an individual UDP key
* ``DELETE /udpKeys/{keyId}`` - delete a UDP key

The full request/response schemas sit behind Eaton's developer portal, so
this client parses responses defensively (multiple field-name candidates,
hex or base64 key material). The integration verifies every rotated key
with a local SBLCP handshake before committing it, so schema drift results
in a clean, reported failure - never a bricked config entry.

This module has no Home Assistant imports; the HTTP session is injected
(any aiohttp.ClientSession-compatible object works).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import time
from typing import Any

_LOGGER = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.em.eaton.com"
_API_PREFIX = "/api/v1"
_REQUEST_TIMEOUT = 30.0
_TOKEN_SAFETY_MARGIN = 300  # refresh tokens 5 minutes before expiry

_KEY_LENGTH = 32
_PREFERRED_KEY_FIELDS = (
    "value",
    "key",
    "udpkey",
    "udp_key",
    "keyvalue",
    "secret",
)
_KEY_ID_FIELDS = ("keyid", "udpkeyid", "id")
_TOKEN_FIELDS = ("access_token", "accesstoken", "token")

try:  # aiohttp is always present under Home Assistant
    from aiohttp import ClientError as _HttpError
except ImportError:  # pragma: no cover - test environments without aiohttp
    _HttpError = OSError  # type: ignore[misc,assignment]


class EmApiError(Exception):
    """Base error talking to the Eaton cloud API."""


class EmApiAuthError(EmApiError):
    """Credentials were rejected by the Eaton cloud API."""


def decode_key_material(value: str) -> bytes | None:
    """Decode a candidate string into a 32-byte key (hex or base64)."""
    text = value.strip()
    if len(text) == _KEY_LENGTH * 2:
        try:
            return bytes.fromhex(text)
        except ValueError:
            pass
    try:
        decoded = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None
    return decoded if len(decoded) == _KEY_LENGTH else None


def find_key_material(payload: Any) -> bytes | None:
    """Recursively locate 32 bytes of key material in an API response."""
    if isinstance(payload, str):
        return decode_key_material(payload)
    if isinstance(payload, dict):
        # Preferred, unambiguous field names first
        for name, value in payload.items():
            if name.lower() in _PREFERRED_KEY_FIELDS and isinstance(value, str):
                if (key := decode_key_material(value)) is not None:
                    return key
        for value in payload.values():
            if (key := find_key_material(value)) is not None:
                return key
    if isinstance(payload, list):
        for item in payload:
            if (key := find_key_material(item)) is not None:
                return key
    return None


def find_key_id(payload: Any) -> str | None:
    """Locate the created key's id in an API response."""
    if isinstance(payload, dict):
        for name, value in payload.items():
            if name.lower() in _KEY_ID_FIELDS and isinstance(value, (str, int)):
                return str(value)
        for value in payload.values():
            if (key_id := find_key_id(value)) is not None:
                return key_id
    if isinstance(payload, list):
        for item in payload:
            if (key_id := find_key_id(item)) is not None:
                return key_id
    return None


class EmCloudClient:
    """Talks to the Eaton Smart Breaker (EM) cloud API for key rotation."""

    def __init__(
        self,
        session: Any,
        client_id: str,
        client_secret: str,
        subscription_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
    ) -> None:
        self._session = session
        self._client_id = client_id
        self._client_secret = client_secret
        self._subscription_key = subscription_key
        self._base_url = base_url.rstrip("/")
        if self._base_url.endswith(_API_PREFIX):
            self._base_url = self._base_url[: -len(_API_PREFIX)]
        self._token: str | None = None
        self._token_expires = 0.0

    @property
    def _resource_base(self) -> str:
        return f"{self._base_url}{_API_PREFIX}"

    def _headers(self, with_token: bool = True) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._subscription_key:
            headers["Em-Api-Subscription-Key"] = self._subscription_key
        if with_token and self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    async def _async_json(self, response: Any) -> Any:
        try:
            return await response.json(content_type=None)
        except ValueError:
            return None

    async def async_authenticate(self) -> None:
        """Fetch (or refresh) the OAuth2 client-credentials token."""
        if self._token and time.monotonic() < self._token_expires:
            return

        data = {
            "grant_type": "client_credentials",
            "client_id": self._client_id,
            "client_secret": self._client_secret,
        }
        last_status: Any = None
        for url in (
            f"{self._resource_base}/oauth/accesstoken",
            f"{self._base_url}/oauth/accesstoken",
            f"{self._resource_base}/oauth/token",
        ):
            try:
                async with asyncio.timeout(_REQUEST_TIMEOUT):
                    response = await self._session.post(
                        url, data=data, headers=self._headers(with_token=False)
                    )
            except (TimeoutError, asyncio.TimeoutError, _HttpError) as err:
                raise EmApiError(f"Error reaching {url}: {err}") from err

            payload = await self._async_json(response)
            if response.status in (401, 403):
                raise EmApiAuthError(
                    f"Cloud API rejected the credentials (HTTP {response.status})"
                )
            if response.status == 404:
                last_status = response.status
                continue  # try the next known token path
            if response.status >= 400:
                raise EmApiError(
                    f"Token request to {url} failed with HTTP {response.status}"
                )

            token = None
            if isinstance(payload, dict):
                for name, value in payload.items():
                    if name.lower() in _TOKEN_FIELDS and isinstance(value, str):
                        token = value
                        break
            if not token:
                raise EmApiError(f"No access token in response from {url}")

            expires_in = 3600
            if isinstance(payload, dict):
                for name in ("expiresIn", "expires_in"):
                    if name in payload:
                        try:
                            expires_in = int(payload[name])
                        except (TypeError, ValueError):
                            pass
                        break
            self._token = token
            self._token_expires = (
                time.monotonic() + max(60, expires_in - _TOKEN_SAFETY_MARGIN)
            )
            return

        raise EmApiError(
            f"No known OAuth token endpoint found (last HTTP status {last_status})"
        )

    async def _async_request(
        self, method: str, url: str, json_body: Any | None = None
    ) -> tuple[int, Any]:
        await self.async_authenticate()
        try:
            async with asyncio.timeout(_REQUEST_TIMEOUT):
                response = await self._session.request(
                    method, url, json=json_body, headers=self._headers()
                )
        except (TimeoutError, asyncio.TimeoutError, _HttpError) as err:
            raise EmApiError(f"Error reaching {url}: {err}") from err
        if response.status in (401, 403):
            raise EmApiAuthError(
                f"Cloud API rejected the request (HTTP {response.status})"
            )
        payload = await self._async_json(response)
        _LOGGER.debug("%s %s -> HTTP %s", method, url, response.status)
        return response.status, payload

    async def async_rotate_device_key(
        self, device_id: str
    ) -> tuple[bytes, str | None]:
        """Provision a fresh unicast UDP key for a device.

        Returns (key_bytes, cloud_key_id). Tries the device-scoped
        create-and-assign endpoint first, then falls back to creating an
        org-level key and assigning it to the device.
        """
        device_url = f"{self._resource_base}/devices/{device_id}/udpKeys"

        # Preferred: device-scoped POST creates + assigns in one call.
        for body in ({"type": "unicast"}, None):
            status, payload = await self._async_request("POST", device_url, body)
            if 200 <= status < 300:
                key = find_key_material(payload)
                key_id = find_key_id(payload)
                if key is None and key_id is not None:
                    key = await self._async_fetch_key_value(key_id)
                if key is not None:
                    return key, key_id
                _LOGGER.debug(
                    "Device-scoped key creation succeeded but no key material"
                    " found in response; falling back"
                )
                break
            _LOGGER.debug(
                "POST %s with body %s failed (HTTP %s)", device_url, body, status
            )

        # Fallback: create an org-level key, then assign it to the device.
        create_url = f"{self._resource_base}/udpKeys"
        payload = None
        for body in (
            {"type": "unicast", "name": f"home-assistant-{device_id}"},
            {"name": f"home-assistant-{device_id}"},
            None,
        ):
            status, payload = await self._async_request("POST", create_url, body)
            if 200 <= status < 300:
                break
            _LOGGER.debug(
                "POST %s with body %s failed (HTTP %s)", create_url, body, status
            )
        else:
            raise EmApiError("Could not create a UDP key via the cloud API")

        key = find_key_material(payload)
        key_id = find_key_id(payload)
        if key is None and key_id is not None:
            key = await self._async_fetch_key_value(key_id)
        if key is None:
            raise EmApiError("Created a UDP key but found no key material")

        if key_id is not None:
            assigned = False
            for body in ({"keyId": key_id}, {"udpKeyId": key_id}, {"id": key_id}):
                status, _ = await self._async_request("POST", device_url, body)
                if 200 <= status < 300:
                    assigned = True
                    break
            if not assigned:
                raise EmApiError(
                    f"Created UDP key {key_id} but could not assign it to"
                    f" device {device_id}"
                )
        return key, key_id

    async def _async_fetch_key_value(self, key_id: str) -> bytes | None:
        status, payload = await self._async_request(
            "GET", f"{self._resource_base}/udpKeys/{key_id}"
        )
        if 200 <= status < 300:
            return find_key_material(payload)
        return None

    async def async_delete_key(self, key_id: str) -> bool:
        """Best-effort deletion of an old key (expired keys count against
        the org's key limit)."""
        try:
            status, _ = await self._async_request(
                "DELETE", f"{self._resource_base}/udpKeys/{key_id}"
            )
        except EmApiError as err:
            _LOGGER.debug("Failed to delete old UDP key %s: %s", key_id, err)
            return False
        return 200 <= status < 300
