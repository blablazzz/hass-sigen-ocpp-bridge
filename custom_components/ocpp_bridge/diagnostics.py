"""Diagnostics, with the Charger ID redacted."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import OcppBridgeConfigEntry
from .const import CONF_CHARGER_ID, CONF_ID_TAG

TO_REDACT = {CONF_CHARGER_ID, CONF_ID_TAG, "id_tag", "unique_id"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: OcppBridgeConfigEntry) -> dict[str, Any]:
    bridge = entry.runtime_data
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "enabled": bridge.enabled,
        "connected": bridge.link.connected,
        "last_error": bridge.link.last_error,
        "link_config": bridge.link.config,
        "register_wh": bridge.register.value_wh,
        "tracker": bridge.tracker.to_dict(),
        "last_session": bridge.last_session,
        "outbox": async_redact_data(bridge.outbox.to_dict(), TO_REDACT),
    }
