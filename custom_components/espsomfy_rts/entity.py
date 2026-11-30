"""ESPSomfy parent entity class."""

from __future__ import annotations

from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, EVT_CONNECTED, MANUFACTURER, VERSION
from .controller import ESPSomfyController


class ESPSomfyEntity(CoordinatorEntity[ESPSomfyController]):
    """Base entity for the ESPSomfy controller.

    Availability follows the socket connection of the board; an entity can
    also mark itself unavailable (a removed shade) via ``_entity_available``.
    """

    _attr_should_poll = False
    _entity_available = True

    def __init__(self, *, data: Any, controller: ESPSomfyController) -> None:
        """Initialize the entity."""
        super().__init__(coordinator=controller)
        self.controller = controller

    @property
    def available(self) -> bool:
        """Available while the board is connected."""
        return self.coordinator.connected and self._entity_available

    @callback
    def _handle_coordinator_update(self) -> None:
        """Route an event from the board to the entity."""
        data = self.coordinator.data or {}
        if data.get("event") == EVT_CONNECTED:
            self.async_write_ha_state()
            return
        if self.registry_entry is not None and self.registry_entry.disabled:
            return
        self._handle_event(data)

    @callback
    def _handle_event(self, data: dict[str, Any]) -> None:
        """Handle an event of the board; overridden by the platforms."""

    @property
    def device_info(self) -> DeviceInfo | None:
        """Device info."""
        return DeviceInfo(
            configuration_url=self.controller.api.get_config_url(),
            identifiers={(DOMAIN, self.controller.unique_id)},
            name=self.controller.device_name,
            manufacturer=MANUFACTURER,
            model=f"ESPSomfy RTS Integration {VERSION}",
            sw_version=self.controller.version,
            hw_version=None,
        )
