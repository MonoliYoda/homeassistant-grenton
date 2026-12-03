# Grenton for Home Assistant

Custom integration that talks to a Grenton CLU directly over its native
encrypted UDP protocol (port 1234), no Gate or HTTP bridge needed. Objects are
discovered by reading the CLU's `om.lua` over TFTP.

## What it supports

| Grenton object | Home Assistant entity |
|---|---|
| Digital output (DOUT) | switch |
| RGBW LED module | one dimmable light per channel (R, G, B, W) |
| Thermostat | climate |
| Panel temperature, panel light and 1-Wire sensors | sensor |
| Analog output (AnalogOUT, 0–10 V) | number, or fan if chosen in the options |
| Roller shutter | cover |
| Digital input (DIN) | binary sensor |
| Analog input (AnalogIN) on an analog module | sensor (V) |
| Module supply voltage | sensor (V), diagnostic, disabled by default |

Values are pushed by the CLU as they change (the integration subscribes with the
CLU's `clientRegister` and renews every 40 s), so the state in Home Assistant
follows wall switches within about a second. See [CHANGELOG.md](CHANGELOG.md).

### Analog outputs: numbers and fans

Every analog output is a **number** in volts, 0–10 V in 0.1 V steps.

An output that drives a fan's 0–10 V speed input (for example a ventilation
unit) can be a **fan** instead: Settings → Devices & services → Grenton →
**Configure**, then pick the outputs that are fans. Saving reloads the
integration, which replaces each chosen output's number with a fan (and back,
if you clear the choice). The entity keeps the same unique ID either way.

- Speed runs in 10 % steps, written as 1–10 V. A percentage between steps is
  rounded **up** (45 % runs at 50 %, 5 V).
- **Off writes 0 V.** Many units treat 0 V on that input as "follow your own
  panel and schedule", so Off hands control back to the unit rather than
  stopping it.
- Turning the fan on without a speed restores the last percentage Home
  Assistant set, or 100 % if it has set none since the integration was loaded.
- The state always follows the value on the CLU, so a change made there (a
  boost button driving the same output) shows at once. The fan counts as on
  from 1 V up.

### Roller shutters

Each roller shutter is a **cover** (device class shutter) with open, close,
stop and set position; there is no tilt. Position 100 is fully open and 0 fully
closed, as in Grenton.

- Open and close run the motor for the shutter's own MaxTime, read from the
  CLU. Until the CLU has reported MaxTime, open and close fail with an error.
- Set position uses Grenton's own SetPosition.

### Digital inputs

Each digital input is a **binary sensor**, on while the input is closed. It has
no device class, because a digital input may be wired to a button, a contact or
a detector and the CLU does not say which; set one under the entity's
settings ("Show as") if you like.

### Voltages

- **Analog inputs** on an analog module are voltage sensors in V, named after
  the object. The value is the input's Value as the CLU reports it: if you
  have given the input a Scale in Object Manager, the scaled value is shown,
  still labelled V.
- **Module supply voltages** (the voltage objects on every other module) are
  diagnostic sensors in V, **disabled by default**. Enable one in the entity's
  settings; Home Assistant then reloads the integration, which subscribes it
  and it starts reporting.

## Service: `grenton.call`

Runs one Lua call on the CLU and returns its reply, for example to trigger a
user function from an automation. **Administrators only.**

```yaml
action: grenton.call
data:
  lua: MyFunction(1)
response_variable: reply
```

- `lua` (required): one call on a single line, either `Function(...)` or
  `OBJECT:method(...)`. Anything else is rejected before it is sent.
- `config_entry_id` (optional): which CLU to call. Needed only when more than
  one CLU is set up.
- The response is `{"result": <value>}`: the reply parsed as a Lua value (a
  number, string, boolean, a list for a table, or `null` for `nil`), or the
  raw reply text if it does not parse.
- The call is sent **once and never retried**, so a call with side effects
  never runs twice. The CLU does not answer a call to a function or object
  that does not exist, so no answer is reported as an error that suggests
  checking the name.

## Install

### HACS (recommended)

1. HACS → ⋮ → **Custom repositories** → add this repository's URL, category
   **Integration**.
2. Install **Grenton**, then restart Home Assistant.
3. Settings → Devices & services → **Add integration** → **Grenton**.

### Manual

Copy `custom_components/grenton` into your Home Assistant
`config/custom_components/` and restart, then add the **Grenton** integration.

### Configuration

You need the CLU's IP address plus the project cipher key and IV from Object
Manager (`properties.xml` → `projectCipherKey`). Objects are discovered from the
CLU itself; after changing the project in Object Manager, reload the
integration.

## Layout

- `custom_components/grenton/`: the integration (this is what goes into Home Assistant)
- `tests/`: pytest suites (protocol layer and Home Assistant integration tests)
- `scripts/`: development tooling (CI, read-only live checks)
- `docs/protocol.md`: notes on the CLU protocol
