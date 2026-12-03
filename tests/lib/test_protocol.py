"""Framing, encryption and Lua value text."""

from __future__ import annotations

import base64
from collections.abc import Sequence

import pytest

from custom_components.grenton.protocol import (
    MAX_REQUEST_BYTES,
    GrentonCipher,
    LuaParseError,
    LuaValue,
    Pair,
    build_request,
    check_identifier,
    chunk_pairs,
    encrypted_size,
    fetch_values_call,
    parse_client_report,
    parse_lua,
    parse_reply,
    parse_values,
    to_lua,
)

KEY = bytes(range(16))
IV = bytes(range(16, 32))


# --- Encryption ---------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "",
        "req:10.0.0.9:0a1b2c:checkAlive()",
        "exactly sixteen!",
        'resp:10.0.0.2:000a1b2c:values:{1,"zażółć",20.50}',
        "x" * 1000,
    ],
)
def test_encrypt_decrypt_round_trip(text: str) -> None:
    cipher = GrentonCipher(KEY, IV)
    data = cipher.encrypt(text)

    assert len(data) % 16 == 0
    assert len(data) == encrypted_size(text)
    assert cipher.decrypt(data) == text


def test_every_message_uses_a_fresh_cipher() -> None:
    cipher = GrentonCipher(KEY, IV)
    assert cipher.encrypt("same") == cipher.encrypt("same")


def test_from_base64_matches_raw_key() -> None:
    cipher = GrentonCipher.from_base64(
        base64.b64encode(KEY).decode(), base64.b64encode(IV).decode()
    )
    assert cipher.decrypt(GrentonCipher(KEY, IV).encrypt("hi")) == "hi"


def test_bad_key_material_is_refused() -> None:
    with pytest.raises(ValueError):
        GrentonCipher(b"short", IV)
    with pytest.raises(ValueError):
        GrentonCipher.from_base64("not base64!", "also not")


def test_decrypt_with_wrong_key_fails() -> None:
    data = GrentonCipher(KEY, IV).encrypt("hello")
    wrong = GrentonCipher(bytes(16), IV)
    with pytest.raises(ValueError):
        wrong.decrypt(data)
    with pytest.raises(ValueError):
        wrong.decrypt(b"not a block multiple")


def test_encrypted_size_always_pads() -> None:
    assert encrypted_size("") == 16
    assert encrypted_size("a" * 15) == 16
    assert encrypted_size("a" * 16) == 32


# --- Framing ------------------------------------------------------------------


def test_build_request() -> None:
    assert (
        build_request("10.0.0.9", "0a1b2c", "checkAlive()")
        == "req:10.0.0.9:0a1b2c:checkAlive()"
    )


def test_parse_reply_keeps_colons_in_payload() -> None:
    reply = parse_reply('resp:10.0.0.2:000a1b2c:values:{"a:b",1}')

    assert reply is not None
    assert reply.clu_ip == "10.0.0.2"
    assert reply.req_id == 0x0A1B2C
    assert reply.payload == 'values:{"a:b",1}'
    assert not reply.is_push


def test_parse_reply_push_and_unframed() -> None:
    push = parse_reply("resp:10.0.0.2:00000000:clientReport:77:{1}")
    assert push is not None
    assert push.is_push

    assert parse_reply("resp:OK") is None
    assert parse_reply("req:10.0.0.9:0a1b2c:checkAlive()") is None
    assert parse_reply("resp:10.0.0.2:zzzz:nil") is None


def test_parse_values() -> None:
    assert parse_values('values:{1,nil,"x,y"}') == [1, None, "x,y"]
    with pytest.raises(LuaParseError):
        parse_values("nil")
    with pytest.raises(LuaParseError):
        parse_values("values:5")


def test_parse_client_report() -> None:
    assert parse_client_report("clientReport:51515:{0,500,1}") == (51515, [0, 500, 1])
    assert parse_client_report("ok") is None
    assert parse_client_report("51515") is None
    with pytest.raises(LuaParseError):
        parse_client_report("clientReport:x:{1}")


def test_fetch_values_call() -> None:
    assert (
        fetch_values_call([("DOU0001", 0), ("LED0001", 15)])
        == "SYSTEM:fetchValues({{DOU0001,0},{LED0001,15}})"
    )


def test_object_ids_must_be_identifiers() -> None:
    assert check_identifier("DOU0001") == "DOU0001"
    for bad in ("", "1ABC", "DOU0001,0}}),x", "a b", "x)"):
        with pytest.raises(ValueError):
            check_identifier(bad)
    with pytest.raises(ValueError):
        fetch_values_call([("os.exit()", 0)])


# --- Chunking -----------------------------------------------------------------


def _render(pairs: Sequence[Pair]) -> str:
    return build_request("10.0.0.9", "ffffff", fetch_values_call(pairs))


def test_chunk_pairs_fits_budget_and_keeps_order() -> None:
    pairs = [(f"DOU{n:04d}", n % 16) for n in range(300)]

    chunks = chunk_pairs(pairs, _render)

    assert len(chunks) >= 3
    assert [p for chunk in chunks for p in chunk] == pairs
    for i, chunk in enumerate(chunks):
        assert encrypted_size(_render(chunk)) <= MAX_REQUEST_BYTES
        if i + 1 < len(chunks):  # greedy: the next pair would not have fitted
            nxt = chunks[i + 1][0]
            assert encrypted_size(_render([*chunk, nxt])) > MAX_REQUEST_BYTES


def test_chunk_pairs_edge_cases() -> None:
    assert chunk_pairs([], _render) == []
    with pytest.raises(ValueError):
        chunk_pairs([("X" * 2000, 0)], _render)


# --- Lua values ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("nil", None),
        ("true", True),
        ("false", False),
        ("0", 0),
        ("-3", -3),
        ("1700000000", 1700000000),
        ("20.50", 20.5),
        ("-0.5", -0.5),
        ("1e3", 1000.0),
        ("0a1b2c3d", "0a1b2c3d"),
        ('""', ""),
        ('"#123abc"', "#123abc"),
        ('"a,b:c"', "a,b:c"),
        ('"say \\"hi\\", ok"', 'say "hi", ok'),
        ('"back\\\\slash"', "back\\slash"),
        ('"line\\nbreak"', "line\nbreak"),
        ('"\\65\\066"', "AB"),
        ("'single'", "single"),
        ("{}", []),
        ("{1,2,3}", [1, 2, 3]),
        ("{ 1 , nil , true }", [1, None, True]),
        ('{1,{2,{"x}",nil}},"y,{z}"}', [1, [2, ["x}", None]], "y,{z}"]),
        ("{1,2,}", [1, 2]),
    ],
)
def test_parse_lua(text: str, expected: object) -> None:
    assert parse_lua(text) == expected


def test_parse_lua_long_binary_looking_string() -> None:
    blob = "".join(chr(c) for c in range(32, 127) if chr(c) not in '"\\') * 8
    text = f'{{1,"{blob}",2}}'
    assert parse_lua(text) == [1, blob, 2]


@pytest.mark.parametrize("text", ["", "{1,2", '"open', "{1 2}", "1 2", "}"])
def test_parse_lua_rejects_malformed(text: str) -> None:
    with pytest.raises(LuaParseError):
        parse_lua(text)


@pytest.mark.parametrize(
    "value",
    [None, True, False, 0, -7, 20.5, "", 'a "q", b\\c\nd', [1, [None, "x,y"], []]],
)
def test_to_lua_round_trips(value: LuaValue) -> None:
    assert parse_lua(to_lua(value)) == value
