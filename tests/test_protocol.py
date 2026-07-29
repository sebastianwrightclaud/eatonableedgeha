"""Tests for the SBLCP protocol module.

These are pure-Python tests (no Home Assistant required):

    python3 tests/test_protocol.py
    # or
    python3 -m pytest tests/
"""

from __future__ import annotations

import asyncio
import struct
import sys
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "custom_components" / "eaton_ableedge")
)

import sblcp  # noqa: E402

KEY = bytes(range(32))
DEVICE_ID = b"AE12345678901234"


def _phase_block(
    active_mj: int, reactive: int, apparent: int, voltage_mv: int, current_ma: int
) -> bytes:
    return (
        struct.pack("<qqQ", active_mj, reactive, apparent)
        + struct.pack("<II", voltage_mv, current_ma)
        + struct.pack("<4Q", 1, 2, 3, 4)
        + struct.pack("<4Q", 5, 6, 7, 8)
        + struct.pack("<4Q", 9, 10, 11, 12)
    )


def _telemetry_body() -> bytes:
    body = (
        bytes([7])  # update_num
        + struct.pack("<I", 60_042)  # frequency mHz
        + struct.pack("<H", 5)  # period s
        + _phase_block(3_600_000_000, -20, 30, 121_500, 4_200)
        + _phase_block(-7_200_000_000, 21, 31, 122_000, 1_000)
        + struct.pack("<I", 243_100)  # L-L mV
    )
    assert len(body) == sblcp.TELEMETRY_BODY_LENGTH
    return body


def test_packet_roundtrip() -> None:
    packet = sblcp.build_packet(
        sblcp.HEADER_START_COORDINATOR, 42, sblcp.GET_DEVICE_STATUS, b"abc", KEY
    )
    parsed = sblcp.parse_packet(packet, KEY)
    assert parsed.start == sblcp.HEADER_START_COORDINATOR
    assert parsed.sequence_number == 42
    assert parsed.message_code == sblcp.GET_DEVICE_STATUS
    assert parsed.body == b"abc"

    # Tampering must be detected
    tampered = packet[:12] + bytes([packet[12] ^ 0xFF]) + packet[13:]
    try:
        sblcp.parse_packet(tampered, KEY)
    except sblcp.SblcpProtocolError:
        pass
    else:
        raise AssertionError("Tampered packet passed signature check")

    # Wrong key must be detected
    try:
        sblcp.parse_packet(packet, bytes(32))
    except sblcp.SblcpProtocolError:
        pass
    else:
        raise AssertionError("Wrong key passed signature check")


def test_parse_telemetry() -> None:
    meter = sblcp.parse_meter_telemetry(_telemetry_body())
    assert meter.update_num == 7
    assert abs(meter.frequency - 60.042) < 1e-9
    assert meter.period_s == 5
    p0, p1 = meter.phases
    assert p0.active_energy_mj == 3_600_000_000
    assert abs(p0.active_energy_kwh - 1.0) < 1e-12
    assert p0.reactive_energy_mvars == -20
    assert p0.apparent_energy_mvas == 30
    assert abs(p0.voltage - 121.5) < 1e-9
    assert abs(p0.current - 4.2) < 1e-9
    assert abs(p0.apparent_power_va - 121.5 * 4.2) < 1e-6
    assert p0.q_active_mj == (1, 2, 3, 4)
    assert p1.active_energy_mj == -7_200_000_000
    assert abs(meter.ll_voltage - 243.1) < 1e-9


def test_parse_device_status() -> None:
    body = bytes([sblcp.HandlePosition.CLOSED]) + _telemetry_body()
    status = sblcp.parse_device_status(body)
    assert status.handle_position is sblcp.HandlePosition.CLOSED
    assert status.meter.period_s == 5


class FakeBreakerNode(asyncio.DatagramProtocol):
    """A minimal SBLCP node: enforces sequence numbers and HMAC like a breaker."""

    def __init__(self) -> None:
        self.expected_seq = 1_000_000
        self.handle = sblcp.HandlePosition.OPEN
        self.transport: asyncio.DatagramTransport | None = None
        self.requests = 0
        self.key = KEY  # swappable, to simulate cloud-driven key rotation

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def _reply(self, addr, seq: int, code: int, body: bytes) -> None:
        assert self.transport is not None
        packet = sblcp.build_packet(sblcp.HEADER_START_NODE, seq, code, body, self.key)
        self.transport.sendto(packet, addr)

    def datagram_received(self, data: bytes, addr) -> None:
        try:
            packet = sblcp.parse_packet(data, self.key)
        except sblcp.SblcpProtocolError:
            return  # real breakers silently drop unauthenticated datagrams
        if packet.start != sblcp.HEADER_START_COORDINATOR:
            return
        self.requests += 1
        code = packet.message_code

        if code == sblcp.GET_NEXT_SEQUENCE_NUMBER:
            if packet.sequence_number != 0:
                return
            body = (
                struct.pack("<I", self.expected_seq)
                + DEVICE_ID
                + struct.pack("<I", sblcp.IMPLEMENTED_PROTOCOL_REVISION)
                + packet.body  # echo nonce
            )
            self._reply(addr, packet.sequence_number, code, body)
            return

        if packet.sequence_number != self.expected_seq:
            return  # silent drop, like real hardware
        self.expected_seq = (self.expected_seq + 1) % (1 << 32)

        if code == sblcp.GET_DEVICE_STATUS:
            body = bytes([self.handle]) + _telemetry_body()
        elif code == sblcp.GET_METER_TELEMETRY_DATA:
            body = _telemetry_body()
        elif code == sblcp.GET_REMOTE_HANDLE_POSITION:
            body = bytes([self.handle])
        elif code == sblcp.SET_REMOTE_HANDLE_POSITION:
            desired = packet.body[0]
            if desired == sblcp.HANDLE_TOGGLE:
                self.handle = (
                    sblcp.HandlePosition.OPEN
                    if self.handle == sblcp.HandlePosition.CLOSED
                    else sblcp.HandlePosition.CLOSED
                )
            else:
                self.handle = sblcp.HandlePosition(desired)
            body = bytes([sblcp.ACK, self.handle])
        elif code == sblcp.SET_NEXT_SEQUENCE_NUMBER:
            self.expected_seq = struct.unpack("<I", packet.body)[0]
            body = bytes([sblcp.ACK])
        elif code == sblcp.SET_BARGRAPH_LED_TO_USER_DEFINED:
            assert len(packet.body) == 25
            body = bytes([sblcp.ACK])
        else:
            return
        self._reply(addr, packet.sequence_number, code, body)


async def _run_client_scenario() -> None:
    loop = asyncio.get_running_loop()
    transport, node = await loop.create_datagram_endpoint(
        FakeBreakerNode, local_addr=("127.0.0.1", 0)
    )
    port = transport.get_extra_info("sockname")[1]

    client = sblcp.SblcpClient(
        "127.0.0.1", KEY, port=port, request_timeout=0.5, min_send_interval=0.01
    )
    try:
        await client.async_connect()

        handshake = await client.async_handshake()
        assert handshake.device_id == DEVICE_ID.decode()
        assert handshake.next_sequence_number == 1_000_000
        assert client.device_id == DEVICE_ID.decode()

        status = await client.async_get_device_status()
        assert status.handle_position is sblcp.HandlePosition.OPEN
        assert abs(status.meter.frequency - 60.042) < 1e-9

        new_pos = await client.async_set_handle_position(sblcp.HandlePosition.CLOSED)
        assert new_pos is sblcp.HandlePosition.CLOSED

        pos = await client.async_get_handle_position()
        assert pos is sblcp.HandlePosition.CLOSED

        await client.async_set_bargraph_led(
            True, 5, [(255, 0, 255, True)] * 5
        )

        # Simulate the breaker rebooting (sequence number reset): the client
        # must transparently re-handshake and recover.
        node.expected_seq = 5
        meter = await client.async_get_meter_telemetry()
        assert meter.update_num == 7

        new_pos = await client.async_set_handle_position(sblcp.HANDLE_TOGGLE)
        assert new_pos is sblcp.HandlePosition.OPEN

        # Simulate a key rotation: the cloud pushes a new key to the breaker
        # and the coordinator swaps it in live via update_key().
        new_key = bytes(reversed(range(32)))
        node.key = new_key
        client.update_key(new_key)
        status = await client.async_get_device_status()
        assert status.handle_position is sblcp.HandlePosition.OPEN
    finally:
        client.close()
        transport.close()


async def _run_wrong_key_scenario() -> None:
    loop = asyncio.get_running_loop()
    transport, _node = await loop.create_datagram_endpoint(
        FakeBreakerNode, local_addr=("127.0.0.1", 0)
    )
    port = transport.get_extra_info("sockname")[1]

    client = sblcp.SblcpClient(
        "127.0.0.1",
        bytes(32),
        port=port,
        request_timeout=0.2,
        min_send_interval=0.01,
        attempts=2,
    )
    try:
        await client.async_connect()
        try:
            await client.async_handshake()
        except sblcp.SblcpTimeoutError:
            pass
        else:
            raise AssertionError("Handshake with wrong key should time out")
    finally:
        client.close()
        transport.close()


def test_client_against_fake_node() -> None:
    asyncio.run(_run_client_scenario())


def test_wrong_key_times_out() -> None:
    asyncio.run(_run_wrong_key_scenario())


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"PASS {name}")
    print("All tests passed")
