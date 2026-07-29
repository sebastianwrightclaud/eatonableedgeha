"""Tests for the cloud API response-parsing helpers (pure Python)."""

from __future__ import annotations

import base64
import sys
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "custom_components" / "eaton_ableedge")
)

import em_api  # noqa: E402

KEY = bytes(range(32))
KEY_HEX = KEY.hex()
KEY_B64 = base64.b64encode(KEY).decode()


def test_decode_key_material() -> None:
    assert em_api.decode_key_material(KEY_HEX) == KEY
    assert em_api.decode_key_material(KEY_HEX.upper()) == KEY
    assert em_api.decode_key_material(KEY_B64) == KEY
    assert em_api.decode_key_material(f"  {KEY_B64}  ") == KEY
    assert em_api.decode_key_material("nope") is None
    assert em_api.decode_key_material("00" * 16) is None  # 16 bytes, too short
    assert em_api.decode_key_material(base64.b64encode(b"short").decode()) is None


def test_find_key_material() -> None:
    # Preferred field names win
    assert em_api.find_key_material({"value": KEY_B64}) == KEY
    assert em_api.find_key_material({"udpKey": KEY_HEX}) == KEY
    # Nested shapes
    assert em_api.find_key_material({"data": {"key": KEY_B64}}) == KEY
    assert em_api.find_key_material({"data": [{"whatever": KEY_B64}]}) == KEY
    # Non-key strings are ignored
    assert (
        em_api.find_key_material({"id": "abc", "name": "home-assistant"}) is None
    )


def test_find_key_id() -> None:
    assert em_api.find_key_id({"id": "k-123"}) == "k-123"
    assert em_api.find_key_id({"keyId": 42}) == "42"
    assert em_api.find_key_id({"data": {"udpKeyId": "u-9"}}) == "u-9"
    assert em_api.find_key_id({"name": "x"}) is None


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"PASS {name}")
    print("All tests passed")
