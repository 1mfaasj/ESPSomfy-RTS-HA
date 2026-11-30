"""Setup, commands, socket handling and robustness."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import os
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.espsomfy_rts.const import DOMAIN, ISSUE_OFFLINE
from custom_components.espsomfy_rts.controller import ESPSomfyController
from custom_components.espsomfy_rts.diagnostics import (
    async_get_config_entry_diagnostics,
)
from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from .conftest import API, HOST, SERVER_ID


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> ESPSomfyController:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return hass.data[DOMAIN][entry.entry_id]


async def _connected(hass: HomeAssistant, entry: MockConfigEntry) -> ESPSomfyController:
    controller = await _setup(hass, entry)
    await controller._async_on_connected()
    await hass.async_block_till_done()
    return controller


async def test_setup_and_states(hass: HomeAssistant, config_entry, board) -> None:
    controller = await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    # Without a socket connection the shades are unavailable
    assert hass.states.get("cover.espsomfyrts_kaj").state == STATE_UNAVAILABLE

    await controller._async_on_connected()
    await hass.async_block_till_done()
    kaj = hass.states.get("cover.espsomfyrts_kaj")
    assert kaj.state == "open"
    assert kaj.attributes["current_position"] == 100
    assert hass.states.get("cover.espsomfyrts_raf").state == "closed"


async def test_unreachable_board_retries(
    hass: HomeAssistant, config_entry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{API}/discovery", exc=aiohttp.ClientError())
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_timeout_is_a_retry_too(
    hass: HomeAssistant, config_entry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{API}/discovery", exc=TimeoutError())
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_open_cover_sends_command(hass: HomeAssistant, config_entry, board) -> None:
    await _connected(hass, config_entry)
    board.clear_requests()
    board.put(f"{API}/shadeCommand", json={})
    await hass.services.async_call(
        "cover", "close_cover", {"entity_id": "cover.espsomfyrts_kaj"}, blocking=True
    )
    method, url, data, _headers = board.mock_calls[-1]
    assert method == "PUT"
    assert str(url) == f"{API}/shadeCommand"
    assert data == {"shadeId": 1, "command": "down"}


async def test_failing_command_raises(hass: HomeAssistant, config_entry, board) -> None:
    await _connected(hass, config_entry)
    board.clear_requests()
    board.put(f"{API}/shadeCommand", status=500, text="busy")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "cover", "open_cover", {"entity_id": "cover.espsomfyrts_kaj"}, blocking=True
        )


async def test_unreachable_command_raises(hass: HomeAssistant, config_entry, board) -> None:
    await _connected(hass, config_entry)
    board.clear_requests()
    board.put(f"{API}/shadeCommand", exc=TimeoutError())
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "cover", "open_cover", {"entity_id": "cover.espsomfyrts_kaj"}, blocking=True
        )


async def test_login_key_is_sent_with_commands(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovery
) -> None:
    discovery.update({"authType": 1, "permissions": 0})
    aioclient_mock.get(f"{API}/discovery", json=discovery)
    aioclient_mock.put(f"{API}/login", json={"success": True, "apiKey": "KEY123"})
    aioclient_mock.put(f"{API}/shadeCommand", json={})
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=f"espsomfy_{SERVER_ID}", data={"host": HOST, "pin": "1234"}
    )
    await _connected(hass, entry)
    await hass.services.async_call(
        "cover", "open_cover", {"entity_id": "cover.espsomfyrts_kaj"}, blocking=True
    )
    login = [c for c in aioclient_mock.mock_calls if str(c[1]).endswith("/login")]
    assert login and login[0][2]["pin"] == "1234"
    _m, _u, _d, headers = aioclient_mock.mock_calls[-1]
    assert headers["apikey"] == "KEY123"


async def test_wrong_login_stops_setup(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovery
) -> None:
    discovery.update({"authType": 1, "permissions": 0})
    aioclient_mock.get(f"{API}/discovery", json=discovery)
    aioclient_mock.put(f"{API}/login", json={"success": False, "type": 1})
    entry = MockConfigEntry(domain=DOMAIN, data={"host": HOST, "pin": "0000"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_unique_id_follows_board(hass: HomeAssistant, board) -> None:
    ignored = MockConfigEntry(
        domain=DOMAIN, source=SOURCE_IGNORE, unique_id=f"espsomfy_{SERVER_ID}", data={}
    )
    ignored.add_to_hass(hass)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="espsomfy_78C2D4", data={"host": HOST})
    await _setup(hass, entry)
    await hass.async_block_till_done()
    assert entry.unique_id == f"espsomfy_{SERVER_ID}"
    assert hass.config_entries.async_get_entry(ignored.entry_id) is None


async def test_socket_events(hass: HomeAssistant, config_entry, board) -> None:
    controller = await _connected(hass, config_entry)
    controller._handle_message('42[shadeState,{"shadeId":1,"position":60,"direction":1}]')
    await hass.async_block_till_done()
    kaj = hass.states.get("cover.espsomfyrts_kaj")
    assert kaj.attributes["current_position"] == 40
    assert kaj.state == "closing"

    events = []
    hass.bus.async_listen("espsomfy-rts_event", events.append)
    controller._handle_message(
        '42[shadeCommand,{"shadeId":1,"cmd":"Up","source":"remote","sourceAddress":99}]'
    )
    await hass.async_block_till_done()
    kaj = hass.states.get("cover.espsomfyrts_kaj")
    assert kaj.attributes["last_cmd"] == "Up"
    assert kaj.attributes["cmd_fired"] > 0
    assert events and events[0].data["command"] == "Up"

    controller._handle_message('42[shadeRemoved,{"shadeId":2}]')
    await hass.async_block_till_done()
    assert hass.states.get("cover.espsomfyrts_raf").state == STATE_UNAVAILABLE


async def test_disconnect_and_offline_issue(hass: HomeAssistant, config_entry, board) -> None:
    controller = await _connected(hass, config_entry)
    issue_id = f"{ISSUE_OFFLINE}_{config_entry.entry_id}"
    controller._set_disconnected()
    await hass.async_block_till_done()
    assert hass.states.get("cover.espsomfyrts_kaj").state == STATE_UNAVAILABLE
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None

    controller.disconnected_since = dt_util.utcnow() - timedelta(minutes=11)
    controller._set_disconnected()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    await controller._async_on_connected()
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert hass.states.get("cover.espsomfyrts_kaj").state == "open"


async def test_socket_loop_waits_longer_each_time(hass: HomeAssistant, config_entry, board) -> None:
    controller = await _setup(hass, config_entry)
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)
        if len(delays) == 4:
            controller._stopping = True

    session = MagicMock()
    session.ws_connect = MagicMock(side_effect=aiohttp.ClientConnectionError("refused"))
    with (
        patch("custom_components.espsomfy_rts.controller.async_get_clientsession", return_value=session),
        patch("custom_components.espsomfy_rts.controller.asyncio.sleep", fake_sleep),
    ):
        await controller._ws_loop()
    assert delays == [2, 4, 8, 16]
    assert controller.reconnects == 4
    assert "refused" in controller.last_error


async def test_ws_close_cancels_loop(hass: HomeAssistant, config_entry, board) -> None:
    controller = await _setup(hass, config_entry)
    started = asyncio.Event()

    async def forever() -> None:
        started.set()
        await asyncio.sleep(3600)

    with patch.object(controller, "_ws_loop", forever):
        controller._stopping = False
        controller._ws_task = hass.async_create_task(controller._ws_loop())
        await started.wait()
        await controller.ws_close()
    assert controller._ws_task is None


async def test_backups_are_pruned(hass: HomeAssistant, config_entry, board, tmp_path) -> None:
    controller = await _setup(hass, config_entry)
    hass.config.config_dir = str(tmp_path)
    board.get(f"{API}/backup?attach=true", text="BACKUPDATA")
    os.makedirs(controller.api.backup_dir)
    for i in range(12):
        with open(os.path.join(controller.api.backup_dir, f"2026-01-{i + 1:02d}T00_00_00.backup"), "w") as f:
            f.write("x")
    assert await controller.create_backup()
    backups = controller.api.get_backups()
    assert len(backups) == 10
    assert "2026-01-01T00_00_00.backup" not in backups


async def test_diagnostics_redacts(hass: HomeAssistant, board) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=f"espsomfy_{SERVER_ID}",
        data={"host": HOST, "password": "geheim", "pin": "1234"},
    )
    await _setup(hass, entry)
    diag: dict[str, Any] = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["entry"]["data"]["password"] == "**REDACTED**"
    assert diag["entry"]["data"]["pin"] == "**REDACTED**"
    assert diag["connection"]["connected"] is False
    assert diag["board"]["serverId"] == SERVER_ID


async def test_unload(hass: HomeAssistant, config_entry, board) -> None:
    controller = await _setup(hass, config_entry)
    controller.ws_close = AsyncMock()
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    controller.ws_close.assert_awaited()
    assert config_entry.entry_id not in hass.data[DOMAIN]
