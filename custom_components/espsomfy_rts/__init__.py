"""The ESPSomfy RTS integration."""

from __future__ import annotations

from enum import IntFlag
import logging

from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.device_registry import DeviceEntry

from .const import DOMAIN, PLATFORMS
from .controller import ESPSomfyAPI, ESPSomfyController, ESPSomfyError, LoginError

_LOGGER = logging.getLogger(__name__)


class ESPSomfyRTSEntityFeature(IntFlag):
    """Supported features of ESPSomfy Entities."""

    REBOOT = 1
    BACKUP = 2


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up ESPSomfy RTS from a config entry."""
    api = ESPSomfyAPI(hass, entry.entry_id, entry.data)
    try:
        await api.discover()
    except ESPSomfyError as err:
        raise ConfigEntryNotReady(
            f"Could not reach ESPSomfy RTS at {api.get_api_url()}: {err}"
        ) from err
    if api.needs_login:
        try:
            await api.login()
        except LoginError as err:
            raise ConfigEntryError(f"Login on {api.get_host()} failed") from err

    _async_fix_unique_id(hass, entry, f"espsomfy_{api.server_id}")
    if entry.title != api.deviceName:
        hass.config_entries.async_update_entry(entry, title=api.deviceName)

    controller = ESPSomfyController(entry.entry_id, hass, api)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = controller
    entry.runtime_data = controller

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    controller.ws_start(
        lambda coro: entry.async_create_background_task(
            hass, coro, f"{DOMAIN} socket {api.get_host()}"
        )
    )

    async def _async_ws_close(_: Event) -> None:
        await controller.ws_close()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_ws_close)
    )
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


def _async_fix_unique_id(hass: HomeAssistant, entry: ConfigEntry, unique_id: str) -> None:
    """Keep the entry unique id in step with the board (a replaced ESP32 has a new id).

    Otherwise zeroconf keeps offering the board as a new device.
    """
    if entry.unique_id == unique_id:
        return
    for other in hass.config_entries.async_entries(DOMAIN, include_ignore=True):
        if other.entry_id == entry.entry_id or other.unique_id != unique_id:
            continue
        if other.source != SOURCE_IGNORE:
            return
        hass.async_create_task(hass.config_entries.async_remove(other.entry_id))
    _LOGGER.info(
        "ESPSomfy RTS unique id changed from %s to %s", entry.unique_id, unique_id
    )
    hass.config_entries.async_update_entry(entry, unique_id=unique_id)


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload after the host or login was changed."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    controller: ESPSomfyController | None = hass.data.get(DOMAIN, {}).get(
        entry.entry_id
    )
    if controller is not None:
        await controller.ws_close()
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return unload_ok


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: ConfigEntry, device_entry: DeviceEntry
) -> bool:
    """Remove a config entry from a device."""
    return True
