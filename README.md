# Eaton AbleEdge Smart Breakers for Home Assistant

A **local-only** [HACS](https://hacs.xyz) custom integration for [Eaton AbleEdge smart breakers](https://www.eaton.com/us/en-us/catalog/electrical-circuit-protection/energy-management-circuit-breaker.html) (SBR2 series Wi‑Fi circuit breakers).

It talks directly to the breaker on your LAN over Eaton's **EM Local Communications Protocol** (EMLCP, historically called SBLCP) — UDP port `32866` — with no cloud round-trip for control or telemetry.

> ⚠️ This project is not affiliated with or endorsed by Eaton. A circuit breaker is safety equipment: the remotely controllable contacts are a *load control* feature, and opening/closing them from software should be treated with the same care as any other high-power switching.

## Features

Per breaker (one config entry per breaker):

| Entity | Description |
|---|---|
| Switch | Open/close the breaker's remotely controllable contacts (ON = closed) |
| Sensor: Voltage L1 / L2 | Line-neutral RMS voltage per pole |
| Sensor: Current L1 / L2 | RMS current per pole |
| Sensor: Power (+ per pole) | Net active power, derived from the breaker's energy accumulators |
| Sensor: Apparent power L1 / L2 | V×A (disabled by default) |
| Sensor: Energy L1 / L2 | Net active energy (kWh) — usable in the Energy dashboard |
| Sensor: Frequency | Line frequency |
| Sensor: Voltage L1-L2 | Phase-phase voltage (two-pole models) |
| Binary sensor: Handle feedback mismatch | Contact feedback doesn't match the commanded state |
| Button: Identify | Blinks the breaker's bargraph LEDs so you can find it in the panel |

L2 entities are only created for two-pole breakers (detected automatically). Everything is polled locally (default every 5 s, configurable in the integration options).

## How local control works (research notes)

Eaton **does support local UDP control** of AbleEdge breakers, but with an important catch around key management:

- The breaker listens on **UDP port 32866** for EMLCP/SBLCP messages. Every message is `["ETNM" | "ETNS"] + sequence number (u32 LE) + message code (u16 LE) + body`, followed by a 32-byte **HMAC-SHA256** signature over the header+body. Traffic is authenticated but not encrypted; a sequence number tracked by the breaker prevents replay.
- Supported operations include reading device status, reading the remote handle (contact) position, opening/closing/toggling the contacts, reading full meter telemetry (per-pole voltage, current, frequency, and cumulative active/reactive/apparent energy, including per-quadrant accumulators), and overriding the bargraph LEDs.
- The 32-byte **UDP signing keys are generated and assigned to the breaker through Eaton's cloud Smart Breaker API** (developer portal). Per Eaton's AbleEdge documentation, **UDP keys expire after 7 days** and must be rotated via the cloud API.

So: **runtime control and telemetry are fully local** (this integration never touches the cloud), but **key provisioning is cloud-dependent**. You need access to Eaton's [Smart Breaker API](https://api.em.eaton.com/docs) / [AbleEdge developer portal](https://ableedge-portal.eaton.com/) to provision a unicast UDP key for each breaker — and to re-provision keys when they expire.

References:

- [Eaton EM Local Communications Protocol specification](https://api.em.eaton.com/docs/emlcp.html)
- [Eaton Smart Breaker API documentation](https://api.em.eaton.com/docs)
- [Eaton AbleEdge API specification page](https://www.eaton.com/us/en-us/digital/secure/specification-page/ableedge-api---specification.html)
- [EatonEM/emcb-udp-master](https://github.com/EatonEM/emcb-udp-master) — Eaton's open-source Node.js coordinator SDK for the same protocol, used as the byte-level reference for this integration's pure-Python implementation ([`sblcp.py`](custom_components/eaton_ableedge/sblcp.py))

## Installation

### HACS (recommended)

1. In HACS, open **⋮ → Custom repositories**, add this repository's URL with type **Integration**.
2. Install **Eaton AbleEdge Smart Breakers** and restart Home Assistant.

### Manual

Copy `custom_components/eaton_ableedge/` into your Home Assistant `config/custom_components/` directory and restart.

## Configuration

**Settings → Devices & services → Add integration → Eaton AbleEdge**, then enter:

- **IP address** — the breaker's LAN address. Give the breaker a static DHCP reservation; the integration targets it by IP.
- **UDP key** — the breaker's *unicast* UDP key as 64 hex characters, provisioned via the Smart Breaker API.

The integration performs the EMLCP handshake (`GET_NEXT_SEQUENCE_NUMBER`) to verify the key and uses the breaker's 16-character device ID as its unique ID.

### Getting a UDP key

1. Register on the [AbleEdge developer portal](https://ableedge-portal.eaton.com/) and onboard your organization/panel per Eaton's docs.
2. Use the Smart Breaker API's UDP-key endpoints to generate and assign a **unicast key** to your breaker (the API can also issue a shared *broadcast* key, which this integration does not use).
3. Paste the 64-hex-character key into the config flow.

Because Eaton expires UDP keys after **7 days**, the key must be re-provisioned periodically. You have two options:

- **Automatic rotation (recommended)** — see below.
- **Manual** — re-provision the key yourself and update it via the integration's **Reconfigure** option (no re-adding needed; entities are preserved). If the breaker stops responding after about a week, an expired key is the most likely cause.

## Automatic key rotation

The integration can rotate the UDP key for you through Eaton's cloud Smart Breaker API. Runtime control stays 100% local; the cloud is contacted only to mint a fresh key (about once every 5 days).

Configure it under **Settings → Devices & services → Eaton AbleEdge → Configure → Automatic UDP key rotation**:

| Field | Meaning |
|---|---|
| API base URL | `https://api.em.eaton.com` unless Eaton directs you elsewhere |
| Client ID / Client secret | Your application or organization service-account credentials from the Eaton developer portal (OAuth2 client-credentials) |
| API subscription key | Sent as the `Em-Api-Subscription-Key` header, if your Eaton plan issues one |
| Cloud device ID | Defaults to the breaker's local device ID, which is normally correct |

How it works:

1. Every 6 hours the integration checks the key's age. Once it reaches **5 days** (2 days before Eaton's expiry), it requests a new unicast key via the cloud API (`POST /udpKeys` / `POST /devices/{deviceId}/udpKeys`) — the cloud pushes the key to the breaker over the breaker's own connection.
2. The new key is **verified with a local SBLCP handshake** before anything is committed. Only then is it swapped into the running client (no reload, no entity interruption) and persisted.
3. If provisioning or verification fails, the old key stays in place, a **repair issue** appears in Home Assistant with the reason and current key age, and the integration retries at the next 6-hour check.

You can trigger a rotation at any time with the **`eaton_ableedge.rotate_udp_key`** action (useful in automations or for testing credentials).

> Note: the exact response schemas of Eaton's `udpKeys` endpoints sit behind their developer portal. The cloud client parses responses defensively (multiple candidate field names, hex or base64 key material) and the local handshake verification guarantees a bad guess can't break a working setup — but if rotation fails for you, please open an issue with debug logs so the client can be tightened against the real API.

## Troubleshooting

- **"The breaker did not respond"** — the breaker silently drops packets signed with a wrong/expired key, so a bad key looks identical to an offline device. Verify the IP, that HA and the breaker share a network (UDP unicast must reach it), and that the key is current.
- **Out-of-sync sequence numbers** (e.g. after a breaker reboot) are handled automatically: the client re-handshakes and retries.
- The breaker rate-limits to roughly one message per 200 ms; the integration enforces this spacing and serializes requests.
- Enable debug logging with:

```yaml
logger:
  logs:
    custom_components.eaton_ableedge: debug
```

## Development

The protocol implementation is dependency-free Python. Run the test suite (includes a simulated breaker node) with:

```bash
python3 tests/test_protocol.py
```

## Disclaimer

The EMLCP byte layout implemented here follows Eaton's published SBLCP SDK and the public EMLCP documentation. Full access to the AbleEdge API specification requires an Eaton developer account; if you have AbleEdge hardware and hit a protocol mismatch, please open an issue with debug logs.
