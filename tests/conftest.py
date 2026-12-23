"""Shared fixtures for the Home Assistant tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from homeassistant.core import HomeAssistant

from custom_components.ocpp_bridge.const import (
    CONF_CHARGER_ID,
    CONF_ENERGY,
    CONF_ID_TAG,
    CONF_METER_START,
    CONF_POWER,
    CONF_SERIAL,
    CONF_STATE,
    CONF_URL,
)

from .csms import Csms

STATE = "sensor.evac_test_system_state"
ENERGY = "sensor.evac_test_total_energy_consumed"
POWER = "sensor.evac_test_charging_power"
STATION = "My Sigen EVAC"  # the station name in the CircleLink app, sent as the idTag
STATE_OPTIONS = ["initializing", "not_connected", "reserving", "preparing", "ev_ready", "charging", "fault", "error"]
ENERGY_ATTRS = {"unit_of_measurement": "kWh", "device_class": "energy"}
LIFETIME = 2000.0  # the charger's meter before the first test session


@pytest.fixture(autouse=True)
def allow_instant_energy(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bridge tests add kWh within milliseconds, which the meter check would refuse."""
    if request.module.__name__.endswith("test_bridge"):
        monkeypatch.setattr("custom_components.ocpp_bridge.session.JUMP_ALLOWANCE_KWH", 10.0)


def set_source(
    hass: HomeAssistant,
    *,
    connected: bool | None,
    charging: bool | None = False,
    energy: float | None = 0.0,
    power: float | None = 0.0,
) -> None:
    """Write the charger's entities in the order the sigen integration does.

    `energy` is what the lifetime meter counted since LIFETIME.
    """
    if connected is None:
        state = "unavailable"
    elif not connected:
        state = "not_connected"
    else:
        state = "charging" if charging else "preparing"
    hass.states.async_set(STATE, state, {"options": STATE_OPTIONS, "device_class": "enum"})
    meter = "unavailable" if energy is None else str(round(LIFETIME + energy, 3))
    hass.states.async_set(ENERGY, meter, ENERGY_ATTRS)
    hass.states.async_set(
        POWER, "unavailable" if power is None else str(power), {"unit_of_measurement": "kW", "device_class": "power"}
    )


def entry_data(url: str) -> dict:
    return {
        CONF_URL: url,
        CONF_CHARGER_ID: "CP-TEST",
        CONF_ID_TAG: STATION,
        CONF_SERIAL: None,
        CONF_STATE: STATE,
        CONF_ENERGY: ENERGY,
        CONF_POWER: POWER,
        CONF_METER_START: 1234.567,
    }


@pytest.fixture
async def csms(socket_enabled: None) -> AsyncIterator[Csms]:
    """A local OCPP backend on 127.0.0.1. Never CircleLink."""
    server = Csms()
    server.url = await server.start()
    yield server
    await server.stop()
