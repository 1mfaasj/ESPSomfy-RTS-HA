"""Diagnostics for ESPSomfy RTS (download from the device page)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_PIN, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .controller import ESPSomfyController

TO_REDACT = {CONF_PASSWORD, CONF_PIN, CONF_USERNAME, "apiKey", "apikey", "ssid"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    controller: ESPSomfyController | None = hass.data.get(DOMAIN, {}).get(
        entry.entry_id
    )
    result: dict[str, Any] = {
        "entry": {
            "title": entry.title,
            "unique_id": entry.unique_id,
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": async_redact_data(dict(entry.options), TO_REDACT),
        }
    }
    if controller is None:
        return result
    api = controller.api
    result["connection"] = {
        "connected": controller.connected,
        "reconnects": controller.reconnects,
        "last_error": controller.last_error,
        "connected_since": controller.connected_since,
        "disconnected_since": controller.disconnected_since,
        "socket_url": api.get_sock_url(),
        "api_url": api.get_api_url(),
        "needs_login": api.needs_login,
    }
    result["board"] = async_redact_data(dict(api.get_config()), TO_REDACT)
    result["backups"] = await hass.async_add_executor_job(api.get_backups)
    return result
