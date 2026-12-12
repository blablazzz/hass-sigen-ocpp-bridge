"""Sensors showing what the bridge reports."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import OcppBridgeConfigEntry
from .entity import OcppBridgeEntity
from .session import AVAILABLE, CHARGING, FINISHING, PREPARING, SUSPENDED_EV


async def async_setup_entry(
    hass: HomeAssistant, entry: OcppBridgeConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    bridge = entry.runtime_data
    async_add_entities(
        [
            MeterRegisterSensor(bridge, "meter_register"),
            SessionEnergySensor(bridge, "session_energy"),
            LastSessionSensor(bridge, "last_session"),
            ConnectorStatusSensor(bridge, "connector_status"),
            QueuedMessagesSensor(bridge, "queued_messages"),
        ]
    )


class _EnergySensor(OcppBridgeEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 3


class MeterRegisterSensor(_EnergySensor):
    """The register as CircleLink sees it; includes the open session."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    @property
    def native_value(self) -> float:
        return round(self.bridge.register_kwh, 3)


class SessionEnergySensor(_EnergySensor):
    """Energy reported for the open session. No state class: it is not a meter."""

    @property
    def native_value(self) -> float:
        return 0.0 if self.bridge.session_unreported else self.bridge.tracker.energy_kwh


class LastSessionSensor(_EnergySensor):
    @property
    def native_value(self) -> float | None:
        last = self.bridge.last_session
        return last["energy_kwh"] if last else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        last = self.bridge.last_session
        if not last:
            return None
        return {key: last.get(key) for key in ("start", "end", "meter_start", "meter_stop", "transaction_id")}


class ConnectorStatusSensor(OcppBridgeEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [AVAILABLE, PREPARING, CHARGING, SUSPENDED_EV, FINISHING]

    @property
    def native_value(self) -> str | None:
        return self.bridge.tracker.status


class QueuedMessagesSensor(OcppBridgeEntity, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self) -> int:
        return len(self.bridge.outbox)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"set_aside": len(self.bridge.outbox.set_aside)}
