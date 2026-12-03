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

Values are pushed by the CLU as they change (the integration subscribes with the
CLU's `clientRegister` and renews every 40 s), so the state in Home Assistant
follows wall switches within about a second. See [CHANGELOG.md](CHANGELOG.md).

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
