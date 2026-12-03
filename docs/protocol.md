# Grenton CLU protocol notes

What this integration relies on when talking to a Grenton CLU (Gen 2 firmware
05.10.x), established by read-only probing of a real CLU. Every example below
is synthetic: addresses are `10.0.0.x`, object ids are made up.

## Transport and encryption

- UDP to port **1234** on the CLU. The CLU answers to the source address and
  port of the request, so one connected socket on an ephemeral port is enough.
- Every datagram is **AES-128-CBC** with the project's key and IV (shown in
  Object Manager as base64), **PKCS7** padded. Each message is encrypted from
  a fresh cipher with the same IV: equal plaintexts give equal ciphertexts.
- Encrypted size is `16 × (⌊len / 16⌋ + 1)` bytes: padding always adds at
  least one byte.

## Requests and replies

```
req:<own ip>:<id>:<lua>
resp:<clu ip>:<id, zero-padded to 8>:<result>
```

`<id>` is six random hex characters chosen by the client. The reply echoes it
padded to eight, so `0a1b2c` comes back as `000a1b2c`; compare ids as numbers.

```
req:10.0.0.9:0a1b2c:checkAlive()
resp:10.0.0.2:000a1b2c:7f3e91c4

req:10.0.0.9:3d4e5f:DOU0001:set(0, 1)
resp:10.0.0.2:003d4e5f:nil
```

The `<result>` is a Lua value printed as text:

| Shape | Example |
|---|---|
| nil | `nil` |
| number | `1`, `-3`, `20.50`, `1700000000` |
| boolean | `true` |
| quoted string | `"#123abc"`; may contain commas, colons, quotes and long runs of binary-looking characters |
| table | `{1,20.50,"a,b",{2,3}}` |
| bare token | `checkAlive()` answers an unquoted hex token such as `7f3e91c4` |

Some calls wrap their result:

- `SYSTEM:fetchValues({{DOU0001,0},{PAN0001,0}})` → `values:{1,21.50}`
- `SYSTEM:clientRegister(...)` → `clientReport:<cookie>:{…}`
- `SYSTEM:clientDestroy(...)` → `<cookie>`

### Silence is an answer

- A method call on an **unknown object** (`NOPE0001:get(0)`) gets **no reply
  at all**.
- Inside a `fetchValues` or `clientRegister` pair list, an unknown object or
  an unknown feature index reads as `nil`; the rest of the list is answered.
- A request that is **too large** gets no reply (below).

So every request needs a timeout, and a timeout alone does not mean the CLU is
down. The client retries reads once and never retries writes (`set`,
`execute`), since a write may have been carried out with only its reply lost.

### Size limit

`fetchValues` with 100 pairs (1,248 encrypted bytes) is answered; with 120
pairs (1,488 bytes) it is not. `clientRegister` with 80 pairs is answered. The
client keeps **every encrypted request at or under 1,200 bytes**, splitting
pair lists by measured encrypted length rather than by pair count. Replies may
be larger than requests and are not limited the same way.

### One request at a time

The CLU loses datagrams that arrive while it is busy, so the client sends one
request, waits for its reply or timeout, then sends the next. Replies that
arrive late, after their request timed out, are recognised by id and dropped.

## Push subscriptions

```
req:10.0.0.9:1a2b3c:SYSTEM:clientRegister("10.0.0.9",50123,4242,{{DOU0001,0},{PAN0001,0}})
resp:10.0.0.2:001a2b3c:clientReport:4242:{0,21.50}
```

The reply carries the current values immediately. After that, whenever any
registered value changes, the CLU sends an unsolicited message to the given
address and port, with id **`00000000`** and the values of **all** pairs in the
subscription, in registration order:

```
resp:10.0.0.2:00000000:clientReport:4242:{1,21.50}
```

- A value changing every second produced one push a second.
- **A subscription lapses after about 60 seconds**: pushes stop even though
  values keep changing. Registering again with the same cookie renews it.
- `SYSTEM:clientDestroy("10.0.0.9",50123,4242)` ends one early and answers
  `4242`.
- The CLU sends other unsolicited messages with id `00000000` (for example
  `ok`); only `clientReport:` ones are pushes.

## TFTP

Sending the bare text `req_start_ftp` (encrypted, no `req:` framing) is
answered with `resp:OK`. A standard TFTP read request (`RRQ`, mode
`netascii`) to port 69 then works from any local port; the CLU answers from
its own ephemeral port. Files of interest:

- `a:\om.lua`: the object list the integration discovers entities from.
- `a:\CONFIG.JSON`: the CLU's serial number, firmware, and the modules on its
  bus (`tfbusDevices`: serial, hardware type, firmware per module).

## `om.lua`

```lua
mm_0001aa = OBJECT:new(2, 0x0001aa, 0x0012, "0001aa")
DOU0001 = OBJECT:new(4, mm_0001aa, 0, "DOU0001")
-- NAME_IO Kitchen_Light=DOU0001
THE0001	=	OBJECT:new	(18, "THE0001")
-- NAME_CLU Heating=THE0001
-- REMOVED DOU0002 = OBJECT:new(4, mm_0001aa, 1, "DOU0002")
```

- Module I/O: `ID = OBJECT:new(<class>, <module var>, <channel>, "ID")`.
- Virtual objects: `ID = OBJECT:new(<class>, "ID")`.
- The next line names the object: `-- NAME_IO`, `-- NAME_PERIPHERY` or
  `-- NAME_CLU`, then `<name>=<ID>`.
- Whitespace varies: tabs, extra spaces, a tab before `(`.
- Lines starting `-- REMOVED` are deleted objects.
- Modules: `mm_<serial> = OBJECT:new(2, 0x<hex>, 0x<hwType>, "<hex>")`.
