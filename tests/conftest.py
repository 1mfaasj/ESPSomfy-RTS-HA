"""Shared fixtures: a fake ESPSomfy RTS board on the HTTP side."""

from __future__ import annotations

from collections.abc import Generator
import copy
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.espsomfy_rts.const import DOMAIN

HOST = "192.0.2.10"
API = f"http://{HOST}:8081"
SERVER_ID = "6EE04C"

SHADE = {
    "shadeId": 1,
    "name": "Kaj",
    "shadeType": 0,
    "tiltType": 0,
    "position": 0,
    "direction": 0,
    "target": 0,
    "myPos": -1,
    "flags": 0,
    "flipPosition": False,
    "sunSensor": False,
    "remoteAddress": 1234,
}

DISCOVERY: dict[str, Any] = {
    "serverId": SERVER_ID,
    "version": "v2.4.6",
    "latest": "v2.4.6",
    "model": "ESPSomfyRTS",
    "hostname": "ESPSomfyRTS",
    "authType": 0,
    "permissions": 0,
    "chipModel": "",
    "connType": "Wifi",
    "checkForUpdate": True,
    "memory": {"free": 100000, "max": 90000, "min": 80000, "total": 300000},
    "rooms": [],
    "shades": [SHADE, {**SHADE, "shadeId": 2, "name": "Raf", "position": 100}],
    "groups": [],
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load custom_components/."""


@pytest.fixture(autouse=True)
def no_socket() -> Generator[None]:
    """The socket loop is tested on its own; setup must not open one."""
    with patch(
        "custom_components.espsomfy_rts.controller.ESPSomfyController.ws_start"
    ):
        yield


@pytest.fixture
def discovery() -> dict[str, Any]:
    return copy.deepcopy(DISCOVERY)


@pytest.fixture
def board(aioclient_mock: AiohttpClientMocker, discovery: dict[str, Any]) -> AiohttpClientMocker:
    """Answer /discovery and accept commands."""
    aioclient_mock.get(f"{API}/discovery", json=discovery)
    aioclient_mock.put(f"{API}/shadeCommand", json={})
    aioclient_mock.put(f"{API}/groupCommand", json={})
    return aioclient_mock


@pytest.fixture
def config_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="ESPSomfyRTS",
        unique_id=f"espsomfy_{SERVER_ID}",
        data={"host": HOST},
    )
