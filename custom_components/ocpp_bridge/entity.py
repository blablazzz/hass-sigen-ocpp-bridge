"""Base entity for OCPP Bridge."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .bridge import OcppBridge
from .const import DOMAIN


class OcppBridgeEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, bridge: OcppBridge, key: str) -> None:
        self.bridge = bridge
        self._attr_translation_key = key
        self._attr_unique_id = f"{bridge.entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, bridge.entry.entry_id)},
            name="OCPP Bridge",
            manufacturer="OCPP Bridge",
            model="Virtual OCPP 1.6J charge point",
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.bridge.async_add_listener(self.async_write_ha_state))
