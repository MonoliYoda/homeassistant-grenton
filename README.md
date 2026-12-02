# Grenton for Home Assistant

Custom integration that talks to a Grenton CLU directly over its native
encrypted UDP protocol (port 1234), no Gate or HTTP bridge needed. Objects are
discovered by reading the CLU's `om.lua` over TFTP.

## Layout

- `custom_components/grenton/`: the integration (this is what goes into Home Assistant)
- `local/`: private house data and protocol research (CLU dumps, captured
  traffic, manuals, test scripts); ignored by git

## Install (manual)

Copy `custom_components/grenton` into your Home Assistant `config/custom_components/`
and restart, then add the **Grenton** integration. You need the CLU IP plus the
project cipher key and IV from Object Manager (`properties.xml` → `projectCipherKey`).
