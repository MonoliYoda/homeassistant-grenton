# Changelog

## 1.1.0

A rewrite of how the integration talks to the CLU. Existing entities keep their
unique IDs, entity IDs, names and units, so history, statistics and dashboards
carry over unchanged.

- **Native asyncio client.** The CLU protocol (AES-encrypted UDP on port 1234)
  runs on Home Assistant's event loop, with no blocking I/O and one request in
  flight at a time. Encryption uses `cryptography`, which ships with Home
  Assistant; the integration no longer installs `pycryptodome` or anything else.
- **Push updates.** The integration subscribes to every value it shows with the
  CLU's `clientRegister` and renews the subscriptions every 40 seconds, so a
  change on the CLU (a wall switch, a thermostat) reaches Home Assistant within
  about a second. There is no polling any more (`iot_class: local_push`).
  Entities go unavailable when their subscription stops answering and recover
  on their own.
- **One shared coordinator.** All entities read from a single batched fetch
  instead of one request each.
- **Discovery is cached.** `om.lua` and `CONFIG.JSON` are read over TFTP when the
  integration loads and kept in Home Assistant's storage; if the CLU's TFTP
  server does not answer at startup, the cached copy is used. Reload the
  integration to pick up changes made in Object Manager.
- **Config flow** identifies the CLU by its serial number and refuses to add
  the same CLU twice. Existing entries adopt the serial on first load.
- **Temperature sensors** gain `device_class: temperature` (unit still `°C`).

## 1.0.1

Baseline: polling integration with switches, sensors, per-channel lights and
thermostats, installable through HACS.
