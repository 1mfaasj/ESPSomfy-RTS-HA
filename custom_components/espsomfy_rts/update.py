"""Support for ESPSomfy RTS updates."""

from __future__ import annotations

from typing import Any

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, EVT_FWSTATUS, EVT_UPDPROGRESS
from .controller import ESPSomfyController
from .entity import ESPSomfyEntity


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up ESPSomfy RTS update based on a config entry."""
    controller: ESPSomfyController = hass.data[DOMAIN][config_entry.entry_id]
    data = controller.api.get_config()
    if "serverId" in data:
        async_add_entities([ESPSomfyRTSUpdateEntity(controller)])


class ESPSomfyRTSUpdateEntity(ESPSomfyEntity, UpdateEntity):
    """Defines an ESPSomfy RTS update entity."""

    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_supported_features = (
        UpdateEntityFeature.SPECIFIC_VERSION
        | UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.PROGRESS
    )
    _attr_title = "ESPSomfy RTS Firmware"

    def __init__(self, controller: ESPSomfyController) -> None:
        """Initialize the update entity."""
        self._controller = controller
        self._attr_name = "Firmware Update"
        self._attr_unique_id = f"update_{controller.unique_id}"
        self._update_status = 0
        self._fw_progress = 100
        self._app_progress = 100
        self._total_progress = 100
        if controller.check_for_update:
            self._attr_supported_features = (
                UpdateEntityFeature.INSTALL
                | UpdateEntityFeature.SPECIFIC_VERSION
                | UpdateEntityFeature.PROGRESS
                | UpdateEntityFeature.BACKUP
            )

        super().__init__(controller=controller, data=None)

    def _handle_event(self, data) -> None:
        """Handle an event of the board."""
        evt = data.get("event")
        if evt == EVT_FWSTATUS:
            if self._controller.check_for_update and self._controller.internet_available:
                self._attr_supported_features = (
                    UpdateEntityFeature.INSTALL
                    | UpdateEntityFeature.SPECIFIC_VERSION
                    | UpdateEntityFeature.PROGRESS
                    | UpdateEntityFeature.BACKUP
                )
            else:
                self._attr_supported_features = (
                    UpdateEntityFeature.SPECIFIC_VERSION | UpdateEntityFeature.PROGRESS
                )
            self.async_write_ha_state()
        elif evt == EVT_UPDPROGRESS and "part" in data:
            total = int(data.get("total") or 0)
            loaded = int(data.get("loaded") or 0)
            pct = (loaded / total) * 100 if total else 0
            if int(data["part"]) == 0:
                self._app_progress = 0
                self._fw_progress = pct
            elif int(data["part"]) == 100:
                self._fw_progress = 100
                self._app_progress = pct
            self._total_progress = int((self._fw_progress + self._app_progress) / 2)
            self.async_write_ha_state()

    @property
    def installed_version(self) -> str | None:
        """Version currently installed and in use."""
        if (version := self.coordinator.version) is None:
            return None
        return str(version)

    @property
    def latest_version(self) -> str | None:
        """Latest version available for install."""
        if self.coordinator.check_for_update is False:
            return None
        if (latest := self.coordinator.latest_version) is None:
            return None
        return str(latest)

    @property
    def in_progress(self) -> bool:
        """Whether an update is being installed."""
        return self._total_progress < 100

    @property
    def update_percentage(self) -> int | None:
        """Progress of the installation."""
        if self._total_progress < 100:
            return self._total_progress
        return None

    @property
    def release_url(self) -> str | None:
        """URL to the full release notes of the latest version available."""
        if (version := self.latest_version) is None:
            return None
        return f"https://github.com/rstrouse/ESPSomfy-RTS/releases/tag/{version}"

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install an update (the latest, or the version that was asked for)."""
        if backup and not await self._controller.create_backup():
            raise HomeAssistantError("Backup before the firmware update failed")
        version = version or self.latest_version
        if version is None:
            raise HomeAssistantError("No firmware version to install")
        if not await self.controller.update_firmware(version):
            raise HomeAssistantError(f"Firmware update to {version} failed")
