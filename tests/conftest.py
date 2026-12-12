"""Shared fixtures for the Home Assistant tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from homeassistant.core import HomeAssistant

from custom_components.ocpp_bridge.const import (
    CONF_CHARGER_ID,
    CONF_CHARGING,
    CONF_CONNECTED,
    CONF_ENERGY,
    CONF_ID_TAG,
    CONF_METER_START,
    CONF_POWER,
    CONF_SERIAL,
    CONF_URL,
)

from .csms import Csms

CONNECTED = "binary_sensor.evse_test_connected"
CHARGING = "binary_sensor.evse_test_charging"
ENERGY = "sensor.evse_test_charge_energy"
POWER = "sensor.evse_test_charge_power"
STATION = "Home Trydan"  # the station name in the CircleLink app, sent as the idTag


def set_source(
    hass: HomeAssistant,
    *,
    connected: bool | None,
    charging: bool | None = False,
    energy: float | None = 0.0,
    power: float | None = 0.0,
) -> None:
    """Write the four V2C entities the way the V2C integration would."""

    def onoff(value: bool | None) -> str:
        return "unavailable" if value is None else ("on" if value else "off")

    def number(value: float | None) -> str:
        return "unavailable" if value is None else str(value)

    hass.states.async_set(CONNECTED, onoff(connected))
    hass.states.async_set(CHARGING, onoff(charging))
    hass.states.async_set(ENERGY, number(energy), {"unit_of_measurement": "kWh", "device_class": "energy"})
    hass.states.async_set(POWER, number(power), {"unit_of_measurement": "kW", "device_class": "power"})


def entry_data(url: str) -> dict:
    return {
        CONF_URL: url,
        CONF_CHARGER_ID: "CP-TEST",
        CONF_ID_TAG: STATION,
        CONF_SERIAL: None,
        CONF_CONNECTED: CONNECTED,
        CONF_CHARGING: CHARGING,
        CONF_ENERGY: ENERGY,
        CONF_POWER: POWER,
        CONF_METER_START: 555.772,
    }


@pytest.fixture
async def csms(socket_enabled: None) -> AsyncIterator[Csms]:
    """A local OCPP backend on 127.0.0.1. Never CircleLink."""
    server = Csms()
    server.url = await server.start()
    yield server
    await server.stop()
