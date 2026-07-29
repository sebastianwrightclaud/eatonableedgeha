"""Pure-Python asyncio client for Eaton's Smart Breaker Local Communications Protocol.

The protocol (called SBLCP for the EMCB generation and EMLCP for AbleEdge)
is a UDP application-layer protocol. Every message is:

    +-----------------------------+----------------+---------------------+
    | Header (10 bytes)           | Body (varies)  | Footer (32 bytes)   |
    | start (4) | seq (4) | code (2) | message data | HMAC-SHA256         |
    +-----------------------------+----------------+---------------------+

* start bytes: ``ETNM`` for Coordinator->Node requests, ``ETNS`` for
  Node->Coordinator responses.
* sequence number: unsigned 32-bit little-endian. The node tracks the next
  sequence number it expects; requests with the wrong number are dropped.
  Sequence number 0 is reserved for the GET_NEXT_SEQUENCE_NUMBER handshake
  (which carries a 4-byte nonce that the node echoes back).
* message code: unsigned 16-bit little-endian.
* footer: HMAC-SHA256 over header+body using the 32-byte UDP key that is
  provisioned to the breaker through Eaton's cloud Smart Breaker API.

This module intentionally has no Home Assistant imports so it can be tested
standalone and eventually extracted to PyPI.

Protocol reference: Eaton "EM Local Communications Protocol"
(https://api.em.eaton.com/docs/emlcp.html) and Eaton's open-source Node.js
coordinator SDK (https://github.com/EatonEM/emcb-udp-master).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
import struct
import time
from dataclasses import dataclass
from enum import IntEnum

_LOGGER = logging.getLogger(__name__)

SBLCP_PORT = 32866  # "EATON" on a phone keypad
UDP_KEY_LENGTH = 32

HEADER_START_COORDINATOR = b"ETNM"
HEADER_START_NODE = b"ETNS"
HEADER_STRUCT = struct.Struct("<4sIH")
HASH_LENGTH = 32

IMPLEMENTED_PROTOCOL_REVISION = 1

# GET message codes
GET_NEXT_SEQUENCE_NUMBER = 0x0000
GET_DEVICE_STATUS = 0x00FF
GET_REMOTE_HANDLE_POSITION = 0x0100
GET_METER_TELEMETRY_DATA = 0x0200

# SET message codes
SET_NEXT_SEQUENCE_NUMBER = 0x8000
SET_REMOTE_HANDLE_POSITION = 0x8100
SET_METER_MODE = 0x8201
SET_BARGRAPH_LED_TO_USER_DEFINED = 0x8300

ACK = 0

HANDSHAKE_BODY_LENGTH = 28
TELEMETRY_BODY_LENGTH = 267
DEVICE_STATUS_BODY_LENGTH = 268
DEVICE_ID_LENGTH = 16

_PHASE_BLOCK_LENGTH = 128
_SEQ_MODULO = 1 << 32


class HandlePosition(IntEnum):
    """Position of the breaker's remotely controllable contacts."""

    OPEN = 0
    CLOSED = 1
    FEEDBACK_MISMATCH = 2


#: Body value used with SET_REMOTE_HANDLE_POSITION to toggle the contacts.
HANDLE_TOGGLE = 2


class SblcpError(Exception):
    """Base error for SBLCP failures."""


class SblcpTimeoutError(SblcpError):
    """The breaker did not answer in time.

    Note that a breaker silently drops requests signed with the wrong UDP
    key or carrying an unexpected sequence number, so an expired/incorrect
    key is indistinguishable from an offline device at this layer.
    """


class SblcpProtocolError(SblcpError):
    """The breaker answered with something we could not parse."""


class SblcpNackError(SblcpError):
    """The breaker answered a SET request with a non-ACK code."""

    def __init__(self, message: str, ack: int) -> None:
        super().__init__(message)
        self.ack = ack


@dataclass(frozen=True)
class Handshake:
    """Result of the GET_NEXT_SEQUENCE_NUMBER handshake."""

    next_sequence_number: int
    device_id: str
    protocol_revision: int


@dataclass(frozen=True)
class PhaseTelemetry:
    """Metering data for a single pole/phase of the breaker."""

    active_energy_mj: int  # signed, milliJoules (= mW·s)
    reactive_energy_mvars: int  # signed, mVAR·s
    apparent_energy_mvas: int  # unsigned, mVA·s
    voltage_mv: int  # line-neutral RMS, mV
    current_ma: int  # RMS, mA
    q_active_mj: tuple[int, int, int, int]  # per-quadrant, unsigned mJ
    q_reactive_mvars: tuple[int, int, int, int]
    q_apparent_mvas: tuple[int, int, int, int]

    @property
    def voltage(self) -> float:
        """Line-neutral RMS voltage in volts."""
        return self.voltage_mv / 1000

    @property
    def current(self) -> float:
        """RMS current in amperes."""
        return self.current_ma / 1000

    @property
    def active_energy_kwh(self) -> float:
        """Net active energy in kWh (negative when exporting)."""
        return self.active_energy_mj / 3_600_000_000

    @property
    def apparent_power_va(self) -> float:
        """Apparent power in VA derived from RMS voltage and current."""
        return (self.voltage_mv / 1000) * (self.current_ma / 1000)


@dataclass(frozen=True)
class MeterTelemetry:
    """Full meter telemetry snapshot returned by the breaker."""

    update_num: int
    frequency_mhz: int
    period_s: int
    phases: tuple[PhaseTelemetry, PhaseTelemetry]
    ll_voltage_mv: int  # phase-phase RMS voltage, mV (two-pole breakers)

    @property
    def frequency(self) -> float:
        """Line frequency in Hz."""
        return self.frequency_mhz / 1000

    @property
    def ll_voltage(self) -> float:
        """Phase-phase RMS voltage in volts."""
        return self.ll_voltage_mv / 1000


@dataclass(frozen=True)
class DeviceStatus:
    """Combined breaker handle position + meter telemetry."""

    handle_position: HandlePosition
    meter: MeterTelemetry


@dataclass(frozen=True)
class _Packet:
    start: bytes
    sequence_number: int
    message_code: int
    body: bytes


def build_packet(
    start: bytes, sequence_number: int, message_code: int, body: bytes, key: bytes
) -> bytes:
    """Build a signed SBLCP datagram."""
    data = HEADER_STRUCT.pack(start, sequence_number & 0xFFFFFFFF, message_code) + body
    return data + hmac.new(key, data, hashlib.sha256).digest()


def parse_packet(datagram: bytes, key: bytes) -> _Packet:
    """Parse and authenticate a received SBLCP datagram.

    Raises SblcpProtocolError when the datagram cannot be an SBLCP message
    signed with ``key`` (bad length, bad start bytes, or bad signature).
    """
    if len(datagram) < HEADER_STRUCT.size + HASH_LENGTH:
        raise SblcpProtocolError(f"Datagram too short ({len(datagram)} bytes)")

    data, signature = datagram[:-HASH_LENGTH], datagram[-HASH_LENGTH:]
    expected = hmac.new(key, data, hashlib.sha256).digest()
    if not hmac.compare_digest(signature, expected):
        raise SblcpProtocolError("Invalid HMAC signature")

    start, sequence_number, message_code = HEADER_STRUCT.unpack_from(data)
    return _Packet(start, sequence_number, message_code, data[HEADER_STRUCT.size :])


def _parse_phase(body: bytes, offset: int) -> PhaseTelemetry:
    active, reactive, apparent = struct.unpack_from("<qqQ", body, offset)
    voltage, current = struct.unpack_from("<II", body, offset + 24)
    q_active = struct.unpack_from("<4Q", body, offset + 32)
    q_reactive = struct.unpack_from("<4Q", body, offset + 64)
    q_apparent = struct.unpack_from("<4Q", body, offset + 96)
    return PhaseTelemetry(
        active_energy_mj=active,
        reactive_energy_mvars=reactive,
        apparent_energy_mvas=apparent,
        voltage_mv=voltage,
        current_ma=current,
        q_active_mj=q_active,
        q_reactive_mvars=q_reactive,
        q_apparent_mvas=q_apparent,
    )


def parse_meter_telemetry(body: bytes) -> MeterTelemetry:
    """Parse a GET_METER_TELEMETRY_DATA response body (267 bytes)."""
    if len(body) != TELEMETRY_BODY_LENGTH:
        raise SblcpProtocolError(
            f"Telemetry body must be {TELEMETRY_BODY_LENGTH} bytes, got {len(body)}"
        )
    update_num = body[0]
    frequency_mhz = struct.unpack_from("<I", body, 1)[0]
    period_s = struct.unpack_from("<H", body, 5)[0]
    phase0 = _parse_phase(body, 7)
    phase1 = _parse_phase(body, 7 + _PHASE_BLOCK_LENGTH)
    ll_voltage_mv = struct.unpack_from("<I", body, 263)[0]
    return MeterTelemetry(
        update_num=update_num,
        frequency_mhz=frequency_mhz,
        period_s=period_s,
        phases=(phase0, phase1),
        ll_voltage_mv=ll_voltage_mv,
    )


def parse_handle_position(body: bytes) -> HandlePosition:
    """Parse a GET_REMOTE_HANDLE_POSITION response body (1 byte)."""
    if len(body) != 1:
        raise SblcpProtocolError(
            f"Handle position body must be 1 byte, got {len(body)}"
        )
    try:
        return HandlePosition(body[0])
    except ValueError as err:
        raise SblcpProtocolError(f"Unknown handle position {body[0]}") from err


def parse_device_status(body: bytes) -> DeviceStatus:
    """Parse a GET_DEVICE_STATUS response body (268 bytes)."""
    if len(body) != DEVICE_STATUS_BODY_LENGTH:
        raise SblcpProtocolError(
            f"Device status body must be {DEVICE_STATUS_BODY_LENGTH} bytes,"
            f" got {len(body)}"
        )
    return DeviceStatus(
        handle_position=parse_handle_position(body[:1]),
        meter=parse_meter_telemetry(body[1:]),
    )


class _SblcpDatagramProtocol(asyncio.DatagramProtocol):
    """Feeds received datagrams into a queue for the client to consume."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.queue.put_nowait(data)

    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("SBLCP socket error: %s", exc)

    def connection_lost(self, exc: Exception | None) -> None:
        self.transport = None


class SblcpClient:
    """Asyncio coordinator for a single Smart Breaker node.

    Usage:
        client = SblcpClient("192.168.1.50", udp_key)
        await client.async_connect()
        handshake = await client.async_handshake()
        status = await client.async_get_device_status()
        await client.async_set_handle_position(HandlePosition.OPEN)
        client.close()
    """

    def __init__(
        self,
        host: str,
        udp_key: bytes,
        port: int = SBLCP_PORT,
        request_timeout: float = 1.0,
        min_send_interval: float = 0.2,
        attempts: int = 3,
    ) -> None:
        if len(udp_key) != UDP_KEY_LENGTH:
            raise ValueError(
                f"UDP key must be {UDP_KEY_LENGTH} bytes, got {len(udp_key)}"
            )
        self.host = host
        self.port = port
        self._udp_key = udp_key
        self._request_timeout = request_timeout
        self._min_send_interval = min_send_interval
        self._attempts = attempts

        self._protocol: _SblcpDatagramProtocol | None = None
        self._lock = asyncio.Lock()
        self._last_send = 0.0
        self._next_sequence_number: int | None = None

        self.device_id: str | None = None
        self.protocol_revision: int | None = None

    @property
    def connected(self) -> bool:
        """Return True when the UDP endpoint is open."""
        return self._protocol is not None and self._protocol.transport is not None

    async def async_connect(self) -> None:
        """Open the (connected) UDP endpoint towards the breaker."""
        if self.connected:
            return
        loop = asyncio.get_running_loop()
        _, protocol = await loop.create_datagram_endpoint(
            _SblcpDatagramProtocol, remote_addr=(self.host, self.port)
        )
        self._protocol = protocol

    def update_key(self, udp_key: bytes) -> None:
        """Swap in a rotated UDP key.

        The next request re-handshakes so the sequence number is re-synced
        under the new key.
        """
        if len(udp_key) != UDP_KEY_LENGTH:
            raise ValueError(
                f"UDP key must be {UDP_KEY_LENGTH} bytes, got {len(udp_key)}"
            )
        self._udp_key = udp_key
        self._next_sequence_number = None

    def close(self) -> None:
        """Close the UDP endpoint."""
        if self._protocol is not None and self._protocol.transport is not None:
            self._protocol.transport.close()
        self._protocol = None
        self._next_sequence_number = None

    async def _exchange(
        self,
        message_code: int,
        body: bytes,
        sequence_number: int,
        timeout: float | None = None,
    ) -> _Packet:
        """Send one request and wait for its authenticated response."""
        if not self.connected:
            await self.async_connect()
        assert self._protocol is not None and self._protocol.transport is not None

        # The breaker rate-limits to one message per ~200 ms.
        now = time.monotonic()
        delay = self._last_send + self._min_send_interval - now
        if delay > 0:
            await asyncio.sleep(delay)

        # Drop any stale datagrams from previous (timed-out) exchanges.
        while not self._protocol.queue.empty():
            self._protocol.queue.get_nowait()

        request = build_packet(
            HEADER_START_COORDINATOR,
            sequence_number,
            message_code,
            body,
            self._udp_key,
        )
        self._protocol.transport.sendto(request)
        self._last_send = time.monotonic()

        deadline = self._last_send + (timeout or self._request_timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SblcpTimeoutError(
                    f"No response from {self.host} for message"
                    f" 0x{message_code:04X} (offline, wrong/expired UDP key,"
                    " or out-of-sync sequence number)"
                )
            try:
                datagram = await asyncio.wait_for(
                    self._protocol.queue.get(), remaining
                )
            except asyncio.TimeoutError:
                continue

            try:
                packet = parse_packet(datagram, self._udp_key)
            except SblcpProtocolError as err:
                _LOGGER.debug("Ignoring unauthenticated datagram: %s", err)
                continue
            if packet.start != HEADER_START_NODE:
                _LOGGER.debug("Ignoring datagram with start %r", packet.start)
                continue
            if packet.message_code != message_code:
                _LOGGER.debug(
                    "Ignoring response code 0x%04X while waiting for 0x%04X",
                    packet.message_code,
                    message_code,
                )
                continue
            if packet.sequence_number != sequence_number:
                _LOGGER.debug(
                    "Ignoring response with sequence number %d (expected %d)",
                    packet.sequence_number,
                    sequence_number,
                )
                continue
            return packet

    async def async_handshake(self) -> Handshake:
        """Perform the GET_NEXT_SEQUENCE_NUMBER handshake (sequence number 0)."""
        async with self._lock:
            return await self._handshake_locked()

    async def _handshake_locked(self) -> Handshake:
        nonce = secrets.token_bytes(4)
        packet = await self._exchange(GET_NEXT_SEQUENCE_NUMBER, nonce, 0)
        body = packet.body
        if len(body) != HANDSHAKE_BODY_LENGTH:
            raise SblcpProtocolError(
                f"Handshake body must be {HANDSHAKE_BODY_LENGTH} bytes,"
                f" got {len(body)}"
            )
        next_seq = struct.unpack_from("<I", body, 0)[0]
        device_id = body[4 : 4 + DEVICE_ID_LENGTH].decode("ascii", "replace")
        protocol_revision = struct.unpack_from("<I", body, 20)[0]
        echoed_nonce = body[24:28]
        if echoed_nonce != nonce:
            raise SblcpProtocolError(
                f"Nonce mismatch: sent {nonce.hex()}, got {echoed_nonce.hex()}"
            )
        if protocol_revision != IMPLEMENTED_PROTOCOL_REVISION:
            _LOGGER.warning(
                "Breaker %s speaks protocol revision %d; this client implements"
                " revision %d - some functionality may not work",
                device_id,
                protocol_revision,
                IMPLEMENTED_PROTOCOL_REVISION,
            )
        self._next_sequence_number = next_seq
        self.device_id = device_id
        self.protocol_revision = protocol_revision
        return Handshake(next_seq, device_id, protocol_revision)

    async def _request(
        self, message_code: int, body: bytes = b"", timeout: float | None = None
    ) -> _Packet:
        """Send a sequenced request, re-syncing the sequence number as needed."""
        async with self._lock:
            last_error: SblcpError = SblcpTimeoutError("No attempts made")
            for attempt in range(self._attempts):
                if self._next_sequence_number is None:
                    try:
                        await self._handshake_locked()
                    except SblcpError as err:
                        last_error = err
                        continue
                sequence_number = self._next_sequence_number
                assert sequence_number is not None
                try:
                    packet = await self._exchange(
                        message_code, body, sequence_number, timeout
                    )
                except SblcpTimeoutError as err:
                    # Force a re-sync on the next attempt: a silent drop is
                    # frequently a sequence number mismatch.
                    _LOGGER.debug("Attempt %d failed: %s", attempt + 1, err)
                    self._next_sequence_number = None
                    last_error = err
                    continue
                self._next_sequence_number = (sequence_number + 1) % _SEQ_MODULO
                return packet
            raise last_error

    async def async_get_device_status(self) -> DeviceStatus:
        """Read breaker handle position and meter telemetry in one request."""
        packet = await self._request(GET_DEVICE_STATUS)
        return parse_device_status(packet.body)

    async def async_get_meter_telemetry(self) -> MeterTelemetry:
        """Read meter telemetry."""
        packet = await self._request(GET_METER_TELEMETRY_DATA)
        return parse_meter_telemetry(packet.body)

    async def async_get_handle_position(self) -> HandlePosition:
        """Read the position of the remotely controllable contacts."""
        # The node replies only after sampling the contact position, which
        # takes longer than a normal request.
        packet = await self._request(GET_REMOTE_HANDLE_POSITION, timeout=1.5)
        return parse_handle_position(packet.body)

    async def async_set_handle_position(self, position: int) -> HandlePosition:
        """Open (0), close (1), or toggle (2) the breaker contacts.

        Returns the reported handle position after the operation.
        """
        if position not in (
            HandlePosition.OPEN,
            HandlePosition.CLOSED,
            HANDLE_TOGGLE,
        ):
            raise ValueError(f"Invalid desired handle position {position}")
        packet = await self._request(
            SET_REMOTE_HANDLE_POSITION, bytes([position]), timeout=1.5
        )
        if len(packet.body) != 2:
            raise SblcpProtocolError(
                f"Set handle response must be 2 bytes, got {len(packet.body)}"
            )
        ack = packet.body[0]
        if ack != ACK:
            raise SblcpNackError(f"Breaker rejected handle command (ack={ack})", ack)
        return parse_handle_position(packet.body[1:])

    async def async_set_next_sequence_number(self, sequence_number: int) -> None:
        """Tell the breaker which sequence number to expect next."""
        body = struct.pack("<I", sequence_number & 0xFFFFFFFF)
        packet = await self._request(SET_NEXT_SEQUENCE_NUMBER, body)
        if len(packet.body) != 1:
            raise SblcpProtocolError(
                f"Set sequence response must be 1 byte, got {len(packet.body)}"
            )
        ack = packet.body[0]
        if ack != ACK:
            raise SblcpNackError(
                f"Breaker rejected sequence number (ack={ack})", ack
            )
        self._next_sequence_number = sequence_number % _SEQ_MODULO

    async def async_set_bargraph_led(
        self,
        enabled: bool = True,
        duration_s: int = 5,
        colors: list[tuple[int, int, int, bool]] | None = None,
    ) -> None:
        """Override the breaker's bargraph LEDs (5 LEDs, RGB + blink each).

        Pass duration_s=0 for indefinite; enabled=False returns control to
        the breaker.
        """
        if not 0 <= duration_s <= 10_737_418:
            raise ValueError(f"Invalid duration {duration_s}")
        body = bytearray(25)
        body[0] = 1 if enabled else 0
        struct.pack_into("<i", body, 1, duration_s)
        colors = colors or []
        for led in range(5):
            red, green, blue, blinking = (
                colors[led] if led < len(colors) else (0, 0, 0, False)
            )
            offset = 5 + led * 4
            body[offset] = red & 0xFF
            body[offset + 1] = green & 0xFF
            body[offset + 2] = blue & 0xFF
            body[offset + 3] = 1 if blinking else 0
        packet = await self._request(SET_BARGRAPH_LED_TO_USER_DEFINED, bytes(body))
        if len(packet.body) != 1 or packet.body[0] != ACK:
            raise SblcpNackError(
                "Breaker rejected bargraph LED command",
                packet.body[0] if packet.body else -1,
            )
