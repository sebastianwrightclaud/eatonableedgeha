"""Constants for the Eaton AbleEdge integration."""

from __future__ import annotations

DOMAIN = "eaton_ableedge"

CONF_UDP_KEY = "udp_key"

# Bookkeeping for automatic key rotation (stored in entry data)
CONF_KEY_CREATED_AT = "udp_key_created_at"
CONF_CLOUD_KEY_ID = "cloud_key_id"

# Cloud credentials for automatic key rotation (stored in entry options)
CONF_CLOUD_BASE_URL = "cloud_base_url"
CONF_CLOUD_CLIENT_ID = "cloud_client_id"
CONF_CLOUD_CLIENT_SECRET = "cloud_client_secret"
CONF_CLOUD_SUBSCRIPTION_KEY = "cloud_subscription_key"
CONF_CLOUD_DEVICE_ID = "cloud_device_id"

SERVICE_ROTATE_UDP_KEY = "rotate_udp_key"
ISSUE_ROTATION_FAILED = "key_rotation_failed"

DEFAULT_SCAN_INTERVAL = 5  # seconds
MIN_SCAN_INTERVAL = 2
MAX_SCAN_INTERVAL = 300

MANUFACTURER = "Eaton"
MODEL = "AbleEdge smart breaker"
