"""Constants for the ESPSomfy RTS integration."""

from datetime import timedelta

from homeassistant.const import Platform

VERSION = "v2.5.0"
DOMAIN = "espsomfy_rts"
MANUFACTURER = "rstrouse"
API_CONTROLLER = "/controller"
API_SHADES = "/shades"
API_GROUPS = "/groups"
API_SHADECOMMAND = "/shadeCommand"
API_GROUPCOMMAND = "/groupCommand"
API_TILTCOMMAND = "/tiltCommand"
API_DISCOVERY = "/discovery"
API_LOGIN = "/login"
API_SETPOSITIONS = "/setPositions"
API_SETSENSOR = "/setSensor"
API_BACKUP = "/backup"
API_REBOOT = "/reboot"
API_RESTORE = "/restore"
EVT_CONTROLLER = "controller"
EVT_SHADESTATE = "shadeState"
EVT_GROUPSTATE = "groupState"
EVT_SHADECOMMAND = "shadeCommand"
EVT_SHADEADDED = "shadeAdded"
EVT_SHADEREMOVED = "shadeRemoved"
EVT_CONNECTED = "connected"
EVT_FWSTATUS = "fwStatus"
EVT_UPDPROGRESS = "updateProgress"
EVT_WIFISTRENGTH = "wifiStrength"
EVT_ETHERNET = "ethernet"
EVT_MEMSTATUS = "memStatus"

# Connection behaviour
REQUEST_TIMEOUT = 10  # seconds per HTTP request to the board
RECONNECT_MIN = 2  # seconds before the first new connection attempt
RECONNECT_MAX = 60  # longest pause between connection attempts
OFFLINE_ISSUE_AFTER = timedelta(minutes=10)
ISSUE_OFFLINE = "board_offline"
BACKUPS_TO_KEEP = 10

ATTR_RESTOREFILE = "Restore File"
ATTR_AVAILABLE_MODES = "???"

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.COVER,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]
