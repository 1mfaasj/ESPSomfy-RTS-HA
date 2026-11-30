"""Pure helpers."""

from __future__ import annotations

from packaging.version import Version

from custom_components.espsomfy_rts.controller import (
    parse_socket_message,
    parse_version,
    reconnect_delay,
)


def test_parse_socket_message() -> None:
    data = parse_socket_message('42[shadeState,{"shadeId":1,"position":50}]')
    assert data == {"shadeId": 1, "position": 50, "event": "shadeState"}


def test_parse_socket_message_rubbish() -> None:
    assert parse_socket_message(None) is None
    assert parse_socket_message("connected") is None
    assert parse_socket_message("42[shadeState,{not json}]") is None
    assert parse_socket_message("42[shadeState,[1,2]]") is None
    assert parse_socket_message("42[noComma]") is None


def test_reconnect_delay_grows_to_a_maximum() -> None:
    assert [reconnect_delay(n) for n in range(1, 8)] == [2, 4, 8, 16, 32, 60, 60]


def test_parse_version() -> None:
    assert parse_version("v2.4.6") == Version("2.4.6")
    assert parse_version("3.0.0") > Version("2.3.0")
    assert parse_version("") == Version("0.0.0")
    assert parse_version(None) == Version("0.0.0")
    assert parse_version("nightly-build") == Version("0.0.0")
