"""OCPP connection state."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import OcppBridgeConfigEntry
from .entity import OcppBridgeEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: OcppBridgeConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([OcppConnectedSensor(entry.runtime_data, "ocpp_connected")])


class OcppConnectedSensor(OcppBridgeEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool:
        return self.bridge.link.connected

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"last_error": self.bridge.link.last_error}
