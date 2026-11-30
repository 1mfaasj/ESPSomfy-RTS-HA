"""Controller for all the devices."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
import json
import logging
import os
from typing import Any

import aiofiles
import aiohttp
from packaging.version import InvalidVersion, Version

from homeassistant.components.cover import CoverDeviceClass, CoverEntityFeature
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PIN,
    CONF_USERNAME,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    API_DISCOVERY,
    API_GROUPCOMMAND,
    API_GROUPS,
    API_LOGIN,
    API_SETPOSITIONS,
    API_SETSENSOR,
    API_SHADECOMMAND,
    API_SHADES,
    API_TILTCOMMAND,
    BACKUPS_TO_KEEP,
    DOMAIN,
    EVT_CONNECTED,
    EVT_ETHERNET,
    EVT_FWSTATUS,
    EVT_GROUPSTATE,
    EVT_MEMSTATUS,
    EVT_SHADEADDED,
    EVT_SHADECOMMAND,
    EVT_SHADEREMOVED,
    EVT_SHADESTATE,
    EVT_UPDPROGRESS,
    EVT_WIFISTRENGTH,
    ISSUE_OFFLINE,
    OFFLINE_ISSUE_AFTER,
    RECONNECT_MAX,
    RECONNECT_MIN,
    REQUEST_TIMEOUT,
)

_LOGGER = logging.getLogger(__name__)

SOCKET_EVENTS = frozenset(
    {
        EVT_CONNECTED,
        EVT_SHADEADDED,
        EVT_SHADEREMOVED,
        EVT_SHADESTATE,
        EVT_SHADECOMMAND,
        EVT_GROUPSTATE,
        EVT_FWSTATUS,
        EVT_UPDPROGRESS,
        EVT_WIFISTRENGTH,
        EVT_ETHERNET,
        EVT_MEMSTATUS,
    }
)


def parse_version(value: Any) -> Version:
    """Parse a firmware version, unknown or odd values count as 0.0.0."""
    try:
        return Version(str(value).strip())
    except (InvalidVersion, TypeError):
        return Version("0.0.0")


def parse_socket_message(message: str | None) -> dict[str, Any] | None:
    """Turn a socket frame like 42[event,{...}] into a dict with an event key."""
    if not message or not message.startswith("42["):
        return None
    ndx = message.find(",")
    if ndx < 0 or not message.endswith("]"):
        return None
    event = message[3:ndx]
    try:
        data = json.loads(message[ndx + 1 : -1])
    except ValueError:
        _LOGGER.debug("Unreadable socket payload: %s", message[:200])
        return None
    if not isinstance(data, dict):
        return None
    data["event"] = event
    return data


def reconnect_delay(attempt: int) -> float:
    """Wait time before the next connection attempt: 2, 4, 8 ... max 60 seconds."""
    return float(min(RECONNECT_MAX, RECONNECT_MIN * 2 ** max(0, attempt - 1)))


def _async_get_hub_device(
    hass: HomeAssistant, unique_id: str, config_entry_id: str
) -> dr.DeviceEntry | None:
    """Look up the hub device in the device registry for this config entry."""
    dev_registry = dr.async_get(hass)
    return dev_registry.async_get_device_by_identifier(
        (DOMAIN, unique_id), config_entry_id
    )


class ESPSomfyController(DataUpdateCoordinator):
    """Receives the events of an ESPSomfy RTS board over its web socket."""

    def __init__(self, config_entry_id, hass: HomeAssistant, api: ESPSomfyAPI) -> None:
        """Initialize data coordinator."""
        super().__init__(hass, _LOGGER, name=DOMAIN, config_entry=None)
        self.config_entry_id = config_entry_id
        self.api = api
        self.data = {}
        self.connected = False
        self.reconnects = 0
        self.last_error: str | None = None
        self.connected_since: datetime | None = None
        self.disconnected_since: datetime | None = None
        self._ws_task: asyncio.Task | None = None
        self._stopping = False

    @property
    def device_name(self) -> str:
        """Get the device name from the host."""
        return self.api.deviceName

    @property
    def server_id(self) -> str:
        """Get the server id from the api."""
        return self.api.server_id

    @property
    def unique_id(self) -> str:
        """Get a unique id for the controller."""
        return f"espsomfy_{self.server_id}"

    @property
    def model(self) -> str:
        """Get the model for the controller."""
        return self.api.model

    @property
    def version(self) -> str:
        """Get the current version for the controller."""
        return self.api.version

    @property
    def latest_version(self) -> str:
        """Get the latest version for the controller."""
        return self.api.latest_version

    @property
    def check_for_update(self) -> bool:
        """Indicate whether the firmware should check for updates."""
        return self.api.check_for_update

    @property
    def internet_available(self) -> bool:
        """Indicates whether the ESPSomfy RTS hardware has internet access."""
        return self.api.internet_available

    @property
    def can_update(self) -> bool:
        """Get a flag that indicates whether the firmware can be updated."""
        return self.api.can_update

    async def create_backup(self) -> bool:
        """Create a backup of the configuration and stores it in HA."""
        return await self.api.create_backup()

    async def update_firmware(self, version) -> bool:
        """Start the firmware update process."""
        return await self.api.update_firmware(version)

    # ------------------------------------------------------------------ socket

    @callback
    def ws_start(self, create_task: Callable[..., asyncio.Task]) -> None:
        """Start the socket loop as a background task."""
        self._stopping = False
        self._ws_task = create_task(self._ws_loop())

    async def ws_close(self) -> None:
        """Stop the socket loop."""
        self._stopping = True
        if self._ws_task is not None:
            self._ws_task.cancel()
            try:
                await self._ws_task
            except asyncio.CancelledError:
                pass
            self._ws_task = None

    async def _ws_loop(self) -> None:
        """Keep a connection to the board, with growing pauses while it is away."""
        session = async_get_clientsession(self.hass)
        attempt = 0
        self.disconnected_since = dt_util.utcnow()
        while not self._stopping:
            try:
                async with session.ws_connect(
                    self.api.get_sock_url(),
                    heartbeat=20,
                    timeout=aiohttp.ClientWSTimeout(ws_close=10),
                ) as ws:
                    attempt = 0
                    await self._async_on_connected()
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            self._handle_message(msg.data)
                        elif msg.type in (
                            aiohttp.WSMsgType.ERROR,
                            aiohttp.WSMsgType.CLOSE,
                            aiohttp.WSMsgType.CLOSED,
                        ):
                            break
                    self.last_error = "Socket closed by the board"
            except asyncio.CancelledError:
                raise
            except (aiohttp.ClientError, TimeoutError, OSError) as err:
                self.last_error = f"{type(err).__name__}: {err}"
            except Exception as err:  # noqa: BLE001 - keep the loop alive
                self.last_error = f"{type(err).__name__}: {err}"
                _LOGGER.exception("Unexpected error in the ESPSomfy RTS socket")
            if self._stopping:
                break
            self._set_disconnected()
            attempt += 1
            self.reconnects += 1
            delay = reconnect_delay(attempt)
            _LOGGER.debug(
                "ESPSomfy RTS socket %s lost (%s), retry in %.0f s",
                self.api.get_sock_url(),
                self.last_error,
                delay,
            )
            await asyncio.sleep(delay)

    async def _async_on_connected(self) -> None:
        """Socket is open: refresh everything that may have changed meanwhile."""
        _LOGGER.debug("ESPSomfy RTS socket connected")
        self.connected = True
        self.connected_since = dt_util.utcnow()
        self.disconnected_since = None
        self.last_error = None
        ir.async_delete_issue(self.hass, DOMAIN, f"{ISSUE_OFFLINE}_{self.config_entry_id}")
        self.async_set_updated_data({"event": EVT_CONNECTED, "connected": True})
        try:
            data = await self.api.discover()
        except HomeAssistantError as err:
            _LOGGER.debug("Refresh after connecting failed: %s", err)
            return
        for shade in data.get("shades") or []:
            self.async_set_updated_data({**shade, "event": EVT_SHADESTATE})
        for group in data.get("groups") or []:
            self.async_set_updated_data({**group, "event": EVT_GROUPSTATE})
        self.async_set_updated_data({**data, "event": EVT_FWSTATUS})

    @callback
    def _set_disconnected(self) -> None:
        """Mark the board unavailable and raise a repair when it stays away."""
        now = dt_util.utcnow()
        if self.connected or self.disconnected_since is None:
            self.disconnected_since = now
        if self.connected:
            self.connected = False
            self.async_set_updated_data({"event": EVT_CONNECTED, "connected": False})
        if now - self.disconnected_since >= OFFLINE_ISSUE_AFTER:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                f"{ISSUE_OFFLINE}_{self.config_entry_id}",
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_OFFLINE,
                translation_placeholders={
                    "name": self.device_name,
                    "host": self.api.get_host(),
                    "minutes": str(int(OFFLINE_ISSUE_AFTER.total_seconds() // 60)),
                },
            )

    @callback
    def _handle_message(self, message: str) -> None:
        """Process a text frame from the socket."""
        data = parse_socket_message(message)
        if data is None or data["event"] not in SOCKET_EVENTS:
            return
        self.ws_onpacket(data)

    @callback
    def ws_onpacket(self, data: dict[str, Any]) -> None:
        """Packet from the websocket."""
        if data.get("event") == EVT_FWSTATUS:
            self.api.set_firmware(data)
        self.async_set_updated_data(data)

    # ------------------------------------------------------------- registry

    def ensure_group_configured(self, data):
        """Ensure the group exists on Home Assistant."""
        uuid = f"{self.unique_id}_group{data['groupId']}"
        device = _async_get_hub_device(self.hass, self.unique_id, self.config_entry_id)
        entities = er.async_get(self.hass)
        for entity in er.async_entries_for_config_entry(entities, self.config_entry_id):
            if entity.unique_id == uuid:
                return
        entities.async_get_or_create(
            domain=DOMAIN,
            platform=Platform.COVER,
            original_device_class=CoverDeviceClass.SHADE,
            unique_id=uuid,
            device_id=device.id if device else None,
            original_name=data["name"],
            suggested_object_id=f"{str(data['name']).lower().replace(' ', '_')}",
            supported_features=CoverEntityFeature.OPEN
            | CoverEntityFeature.CLOSE
            | CoverEntityFeature.STOP,
        )


class ESPSomfyAPI:
    """API for sending data to ESPSomfy RTS hardware device."""

    def __init__(self, hass: HomeAssistant, config_entry_id, data) -> None:
        """Initialize the API."""
        self.hass = hass
        self.data = data
        self.set_host(data[CONF_HOST])
        self._config: Any = {}
        self._session = async_get_clientsession(self.hass)
        self._headers = {"apikey": ""}
        self._canLogin = False
        self._deviceName = data[CONF_HOST]
        self._can_update = False
        self._config_entry_id = config_entry_id
        self._needsKey = False

    @property
    def shades(self) -> Any:
        """Return the state shades."""
        return self._config.get("shades", [])

    @property
    def groups(self) -> Any:
        """Return the state groups."""
        return self._config.get("groups", [])

    @property
    def server_id(self) -> str | None:
        """Getter for the server id."""
        return self._config.get("serverId")

    @property
    def version(self) -> str:
        """Getter for the api version."""
        if "version" in self._config:
            return self._config["version"]
        if "fwVersion" in self._config:
            return self._config["fwVersion"]
        return "0.0.0"

    @property
    def latest_version(self) -> str | None:
        """Getter for the latest version."""
        return self._config.get("latest") or None

    @property
    def model(self) -> str:
        """Getter for the model number."""
        return self._config.get("model", "ESPSomfyRTS")

    @property
    def apiKey(self) -> str:
        """Getter for the api key."""
        return self._config.get("apiKey", "")

    @property
    def deviceName(self) -> str:
        """Getter for the device name."""
        return self._deviceName

    @property
    def can_update(self) -> bool:
        """Getter for whether the firmware is updatable."""
        return self._can_update

    @property
    def needs_login(self) -> bool:
        """Whether commands need an api key from a login."""
        return self._needsKey

    @property
    def backup_dir(self) -> str:
        """Gets the backup directory for the device."""
        return self.hass.config.path(f"ESPSomfyRTS_{self.server_id}")

    @property
    def check_for_update(self) -> bool:
        """Check for the current update."""
        return bool(self._config.get("checkForUpdate", self._can_update))

    @property
    def internet_available(self) -> bool:
        """Check to see if the ESPSomfy RTS hardware has internet."""
        return bool(self._config.get("inetAvailable", self._can_update))

    def set_host(self, host) -> None:
        """Set the host for the integration."""
        self._host = host
        self._sock_url = f"ws://{self._host}:8080"
        self._api_url = f"http://{self._host}:8081"
        self._config_url = f"http://{self._host}"

    def get_host(self):
        """Get the current host."""
        return self._host

    def get_sock_url(self):
        """Get the socket interface url."""
        return self._sock_url

    def get_api_url(self):
        """Get that url used for api reference."""
        return self._api_url

    def get_config_url(self) -> str:
        """Get the configuration url."""
        return self._config_url

    def get_config(self):
        """Return the initial config."""
        return self._config

    def get_data(self):
        """Return the internal data."""
        return self.data

    def set_firmware(self, data) -> None:
        """Set the firmware data from the socket or the discovery."""
        cver = self._config.get("version", "0.0.0")
        new_ver = cver
        if "fwVersion" in data:
            new_ver = data["fwVersion"]
            if isinstance(new_ver, dict):
                new_ver = new_ver.get("name", cver)
        elif "version" in data:
            new_ver = data["version"]
        if "latest" in data:
            latest_ver = data["latest"]
            if isinstance(latest_ver, dict):
                latest_ver = latest_ver.get("name", "")
            self._config["latest"] = latest_ver
        if "checkForUpdate" in data:
            self._config["checkForUpdate"] = data["checkForUpdate"]
        if "inetAvailable" in data:
            self._config["inetAvailable"] = data["inetAvailable"]
        if cver != new_ver and self.server_id:
            if dev := _async_get_hub_device(
                self.hass, f"espsomfy_{self.server_id}", self._config_entry_id
            ):
                dr.async_get(self.hass).async_update_device(dev.id, sw_version=new_ver)
        self._config["version"] = new_ver
        self._can_update = parse_version(new_ver) > Version("2.2.0")

    # ------------------------------------------------------------- requests

    async def _request(
        self,
        method: str,
        path: str,
        data: Any = None,
        *,
        timeout: float = REQUEST_TIMEOUT,
    ) -> aiohttp.ClientResponse:
        """Send a request; raises HomeAssistantError when the board does not answer well."""
        url = f"{self._api_url}{path}"
        try:
            resp = await self._session.request(
                method,
                url,
                json=data,
                headers=self._headers,
                timeout=aiohttp.ClientTimeout(total=timeout),
            )
        except (aiohttp.ClientError, TimeoutError) as err:
            raise ESPSomfyError(
                f"ESPSomfy RTS {self._host} not reachable ({type(err).__name__})"
            ) from err
        if resp.status != 200:
            try:
                text = (await resp.text())[:200]
            except (aiohttp.ClientError, TimeoutError):
                text = ""
            finally:
                resp.release()
            raise ESPSomfyError(f"ESPSomfy RTS {path}: HTTP {resp.status} {text}")
        return resp

    async def _json(self, method: str, path: str, data: Any = None, **kwargs) -> Any:
        resp = await self._request(method, path, data, **kwargs)
        try:
            return await resp.json(content_type=None)
        except (ValueError, aiohttp.ClientError, TimeoutError) as err:
            raise ESPSomfyError(f"ESPSomfy RTS {path}: no valid answer") from err
        finally:
            resp.release()

    async def put_command(self, command, data):
        """Send a put command to the device."""
        resp = await self._request("PUT", command, data)
        resp.release()

    async def check_address(self, url) -> bool:
        """Check if an url answers."""
        try:
            async with self._session.get(
                url, timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)
            ) as resp:
                return resp.status == 200
        except (aiohttp.ClientError, TimeoutError):
            return False

    async def update_firmware(self, version) -> bool:
        """Update to the given firmware version."""
        try:
            resp = await self._request("GET", f"/downloadFirmware?ver={version}")
            resp.release()
        except ESPSomfyError as err:
            _LOGGER.error("Firmware update failed: %s", err)
            return False
        return True

    async def create_backup(self) -> bool:
        """Create a backup and keep only the newest ones."""
        try:
            resp = await self._request("GET", "/backup?attach=true", timeout=60)
            try:
                data = await resp.read()
            finally:
                resp.release()
            await self.hass.async_add_executor_job(
                os.makedirs, self.backup_dir, 0o755, True
            )
            local_dt = dt_util.as_local(dt_util.utcnow())
            fpath = os.path.join(
                self.backup_dir, f"{local_dt.strftime('%Y-%m-%dT%H_%M_%S')}.backup"
            )
            async with aiofiles.open(fpath, mode="wb") as f:
                await f.write(data)
            await self.hass.async_add_executor_job(self.prune_backups, BACKUPS_TO_KEEP)
        except (ESPSomfyError, aiohttp.ClientError, TimeoutError, OSError) as err:
            _LOGGER.error("An error occurred while creating backup: %s", err)
            return False
        return True

    def get_backups(self) -> list[str] | None:
        """Get a list of all the available backups, newest first."""
        if not os.path.exists(self.backup_dir):
            return None
        files = [
            file
            for file in os.listdir(self.backup_dir)
            if os.path.isfile(os.path.join(self.backup_dir, file))
            and file.endswith(".backup")
            and file[:1].isdigit()
        ]
        files.sort(reverse=True)
        return files

    def prune_backups(self, keep: int) -> list[str]:
        """Remove all but the newest backups; returns what was removed."""
        removed = []
        for file in (self.get_backups() or [])[keep:]:
            os.remove(os.path.join(self.backup_dir, file))
            removed.append(file)
        return removed

    def apply_data(self, data) -> None:
        """Apply the returned data to the configuration."""
        self._config["serverId"] = data["serverId"]
        self._config["model"] = data.get("model", "ESPSomfyRTS")
        for key in ("chipModel", "connType", "checkForUpdate", "memory", "ssid"):
            if key in data:
                self._config[key] = data[key]
        for key in ("rooms", "shades", "groups"):
            if key in data:
                self._config[key] = data[key]
            else:
                self._config.setdefault(key, [])
        if "hostname" in data:
            self._config["hostname"] = data["hostname"]
            self._deviceName = data["hostname"]
        if "authType" in data:
            self._config["authType"] = data["authType"]
            self._canLogin = True
        else:
            self._config.setdefault("authType", 0)
        if "permissions" in data:
            self._config["permissions"] = data["permissions"]
        else:
            self._config.setdefault("permissions", 1)
        self._needsKey = (
            int(self._config["authType"] or 0) > 0
            and self._config["permissions"] != 1
        )
        self.set_firmware(data)

    async def discover(self) -> dict[str, Any]:
        """Read the board configuration (shades, groups, firmware)."""
        data = await self._json("GET", API_DISCOVERY)
        if not isinstance(data, dict) or "serverId" not in data:
            raise DiscoveryError(f"{self._api_url}{API_DISCOVERY} - unexpected answer")
        self.apply_data(data)
        return data

    async def load_shades(self) -> Any | None:
        """Load all the shades from the controller."""
        self._config["shades"] = await self._json("GET", API_SHADES)
        return self._config["shades"]

    async def load_groups(self) -> Any | None:
        """Load all the groups from the controller."""
        self._config["groups"] = await self._json("GET", API_GROUPS)
        return self._config["groups"]

    async def login(self, data=None):
        """Log in to the ESPSomfy hardware device; stores the api key for commands."""
        if data is None:
            data = {
                "username": self.data.get(CONF_USERNAME, ""),
                "password": self.data.get(CONF_PASSWORD, ""),
                "pin": self.data.get(CONF_PIN, ""),
            }
        if not self._canLogin:
            return
        try:
            result = await self._json("PUT", API_LOGIN, data)
        except ESPSomfyError as err:
            raise LoginError(CONF_HOST, "invalid_login") from err
        if not isinstance(result, dict):
            raise LoginError(CONF_HOST, "invalid_login")
        if result.get("success"):
            if "apiKey" in result:
                self._config["apiKey"] = self._headers["apikey"] = result["apiKey"]
            return
        if result.get("type") == 1:
            raise LoginError(CONF_PIN, "invalid_pin")
        if result.get("type") == 2:
            raise LoginError(CONF_USERNAME, "invalid_password")
        raise LoginError(CONF_HOST, "invalid_login")

    # ------------------------------------------------------------- commands

    async def tilt_open(self, shade_id: int):
        """Send the command to open the tilt."""
        await self.tilt_command({"shadeId": shade_id, "command": "up"})

    async def tilt_close(self, shade_id: int):
        """Send the command to close the tilt."""
        await self.tilt_command({"shadeId": shade_id, "command": "down"})

    async def position_tilt(self, shade_id: int, position: int):
        """Send the command to position the tilt."""
        await self.tilt_command({"shadeId": shade_id, "target": position})

    async def sun_flag_off(self, shade_id: int):
        """Send the command to turn off the sun flag."""
        await self.shade_command({"shadeId": shade_id, "command": "flag"})

    async def sun_flag_on(self, shade_id: int):
        """Send the command to turn on the sun flag."""
        await self.shade_command({"shadeId": shade_id, "command": "sunflag"})

    async def sun_flag_group_off(self, group_id: int):
        """Send the command to turn off the sun flag."""
        await self.group_command({"groupId": group_id, "command": "flag"})

    async def sun_flag_group_on(self, group_id: int):
        """Send the command to turn on the sun flag."""
        await self.group_command({"groupId": group_id, "command": "sunflag"})

    async def open_shade(self, shade_id: int):
        """Send the command to open the shade."""
        await self.shade_command({"shadeId": shade_id, "command": "up"})

    async def close_shade(self, shade_id: int):
        """Send the command to close the shade."""
        await self.shade_command({"shadeId": shade_id, "command": "down"})

    async def toggle_shade(self, shade_id: int):
        """Sent the command to toggle."""
        await self.shade_command({"shadeId": shade_id, "command": "toggle"})

    async def stop_shade(self, shade_id: int):
        """Send the command to stop the shade."""
        await self.shade_command({"shadeId": shade_id, "command": "my"})

    async def open_group(self, group_id: int):
        """Send the command to open the group."""
        await self.group_command({"groupId": group_id, "command": "up"})

    async def close_group(self, group_id: int):
        """Send the command to close the group."""
        await self.group_command({"groupId": group_id, "command": "down"})

    async def stop_group(self, group_id: int):
        """Send the command to stop the group."""
        await self.group_command({"groupId": group_id, "command": "my"})

    async def position_shade(self, shade_id: int, position: int):
        """Send the command to position the shade."""
        await self.shade_command({"shadeId": shade_id, "target": position})

    async def raw_command(self, shade_id: int, command: str, repeat: int):
        """Send the command to the shade."""
        await self.shade_command(
            {"shadeId": shade_id, "command": command, "repeat": repeat}
        )

    async def shade_command(self, data):
        """Send commands to ESPSomfyRTS via PUT request."""
        await self.put_command(API_SHADECOMMAND, data)

    async def group_command(self, data):
        """Send group commands to ESPSomfyRTS via PUT request."""
        await self.put_command(API_GROUPCOMMAND, data)

    async def tilt_command(self, data):
        """Send tilt commands to ESPSomfyRTS via PUT request."""
        await self.put_command(API_TILTCOMMAND, data)

    async def set_current_position(self, shade_id: int, position: int):
        """Set the current position without moving the motor."""
        await self.put_command(
            API_SETPOSITIONS, {"shadeId": shade_id, "position": position}
        )

    async def set_current_tilt_position(self, shade_id: int, tilt_position: int):
        """Set the current tilt position without moving the motor."""
        await self.put_command(
            API_SETPOSITIONS, {"shadeId": shade_id, "tiltPosition": tilt_position}
        )

    async def set_sunny(self, shade_id: int, sunny: bool):
        """Set the sunny condition for the motor."""
        await self.put_command(API_SETSENSOR, {"shadeId": shade_id, "sunny": sunny})

    async def set_windy(self, shade_id: int, windy: bool):
        """Set the windy condition for the motor."""
        await self.put_command(API_SETSENSOR, {"shadeId": shade_id, "windy": windy})


class ESPSomfyError(HomeAssistantError):
    """The board did not answer or answered with an error."""


class InvalidHost(HomeAssistantError):
    """Error to indicate that hostname/IP address is invalid."""


class DiscoveryError(ESPSomfyError):
    """Error that occurred during discovery."""


class LoginError(HomeAssistantError):
    """Error that occurs when login fails."""
