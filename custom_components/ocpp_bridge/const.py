"""Constants for the OCPP Bridge integration."""

from datetime import timedelta

DOMAIN = "ocpp_bridge"

CONF_URL = "url"
CONF_CHARGER_ID = "charger_id"
CONF_ID_TAG = "id_tag"
CONF_SERIAL = "serial"
CONF_CONNECTED = "connected_entity"
CONF_CHARGING = "charging_entity"
CONF_ENERGY = "energy_entity"
CONF_POWER = "power_entity"
CONF_METER_START = "meter_start_kwh"

DEFAULT_URL = "wss://ocpp.circlelink.app/"

STORAGE_VERSION = 1
TICK_INTERVAL = timedelta(seconds=5)
# CircleLink starts each session itself: about 2 s after a Preparing status it
# sends RemoteStartTransaction with an idTag of its own. Wait this long for it.
REMOTE_START_WAIT = timedelta(seconds=30)
OFFLINE_REPAIR_AFTER = timedelta(minutes=30)
METER_VALUES_KEEP = 120  # newest MeterValues kept per outage, about two hours

ISSUE_OFFLINE = "offline"
ISSUE_ID_TAG_REJECTED = "id_tag_rejected"
ISSUE_SET_ASIDE = "message_set_aside"
ISSUE_UNDER_REPORTED = "session_under_reported"
