"""OCPP Bridge: report Sigenergy AC charger sessions to an OCPP 1.6J backend."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .bridge import OcppBridge

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR, Platform.SWITCH]

type OcppBridgeConfigEntry = ConfigEntry[OcppBridge]


async def async_setup_entry(hass: HomeAssistant, entry: OcppBridgeConfigEntry) -> bool:
    bridge = OcppBridge(hass, entry)
    await bridge.async_start()
    entry.runtime_data = bridge
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: OcppBridgeConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_stop()
    return unloaded
