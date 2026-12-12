"""Switch to turn the OCPP connection off and on."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import OcppBridgeConfigEntry
from .entity import OcppBridgeEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: OcppBridgeConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([OcppConnectionSwitch(entry.runtime_data, "ocpp_connection")])


class OcppConnectionSwitch(OcppBridgeEntity, SwitchEntity):
    """Off: disconnected from the backend, and sessions that start are not reported."""

    @property
    def is_on(self) -> bool:
        return self.bridge.enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.bridge.async_set_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.bridge.async_set_enabled(False)
