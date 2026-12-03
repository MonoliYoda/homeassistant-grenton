# Changelog

## 1.2.0

New entity types for analog outputs, roller shutters, digital inputs and
voltages, and a service to call CLU functions. Existing entities keep their
unique IDs, entity IDs, names and units.

- **Analog outputs (0–10 V) are numbers**, in volts, settable in 0.1 V steps.
- **An analog output can be a fan instead.** In the integration's options
  (Configure), pick the outputs that drive a fan's 0–10 V speed input, such as
  a ventilation unit. The fan runs in 10 % steps (1–10 V); Off writes 0 V,
  which many units treat as "follow your own panel". The state always follows
  the CLU, so a change made on the CLU side shows at once. Saving the choice
  reloads the integration and moves the output between number and fan.
- **Roller shutters are covers** with open, close, stop and set position
  (100 = fully open, as in Grenton). Open and close run the motor for the
  shutter's own MaxTime.
- **Digital inputs are binary sensors**, on while the input is closed.
- **Analog inputs are voltage sensors** (V). Module supply voltages are added
  too, as diagnostic sensors that are disabled until you enable them.
- **`grenton.call` service** (administrators only) runs one Lua call on the
  CLU, such as a user function or `OBJECT:method(...)`, and returns its reply.
  It is never retried.

## 1.1.1

Quieter, cleaner sensor history. Entity IDs, names and units are unchanged.

- **Measurements are throttled.** A sensor reading, or a thermostat's current
  temperature, that only dithers in its last digit is published at most every
  30 seconds; a change of 0.5 °C (or 5 for a panel's light sensor) or more
  still shows at once. Before this, a temperature flickering by 0.1 °C wrote a
  new history row every second. Thermostat modes, set points, switches, lights
  and availability still update immediately.
- **Impossible readings are ignored.** A failed sensor read (the CLU reports
  -255) no longer lands in history as a temperature. The last good value keeps
  showing; if the fault lasts 5 minutes the sensor goes unavailable (a
  thermostat keeps working and shows no current temperature) until a valid
  reading returns.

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
