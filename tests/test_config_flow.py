"""Config flow. Setup is patched out so nothing connects anywhere."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import entity_registry as er

from custom_components.ocpp_bridge.config_flow import _unique_id
from custom_components.ocpp_bridge.const import (
    CONF_CHARGER_ID,
    CONF_ENERGY,
    CONF_ID_TAG,
    CONF_METER_START,
    CONF_POWER,
    CONF_STATE,
    CONF_URL,
    DEFAULT_URL,
    DOMAIN,
)

from .conftest import ENERGY, LIFETIME, POWER, STATE, STATION, set_source


def defaults(result: dict) -> dict:
    return {
        str(key): key.default() for key in result["data_schema"].schema if callable(getattr(key, "default", None))
    }


def register_sigen(hass: HomeAssistant) -> None:
    """The charger's registry entries, plus ones that must not be picked."""
    for entity_id, key in (
        (STATE, "ac_charger_system_state"),
        (ENERGY, "ac_charger_total_energy_consumed"),
        (POWER, "ac_charger_charging_power"),
        ("sensor.evac_test_rated_power", "ac_charger_rated_power"),
    ):
        er.async_get(hass).async_get_or_create(
            "sensor", "sigen", f"ENTRY_sigen_ac_charger_{key}", suggested_object_id=entity_id.split(".")[1]
        )
    er.async_get(hass).async_get_or_create("sensor", "sigen_smartport", "SN_energy_lifetime")


async def test_flow_creates_entry(hass: HomeAssistant, enable_custom_integrations: None) -> None:
    register_sigen(hass)
    set_source(hass, connected=False)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert defaults(result)[CONF_URL] == DEFAULT_URL

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: "https://wrong", CONF_CHARGER_ID: "CP-TEST", CONF_ID_TAG: STATION}
    )
    assert result["errors"] == {CONF_URL: "invalid_url"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: DEFAULT_URL, CONF_CHARGER_ID: " CP-TEST ", CONF_ID_TAG: f" {STATION} "}
    )
    assert result["step_id"] == "source"
    assert defaults(result) == {
        CONF_STATE: STATE,
        CONF_ENERGY: ENERGY,
        CONF_POWER: POWER,
        CONF_METER_START: LIFETIME,
    }

    # Any other enum sensor is refused.
    hass.states.async_set("sensor.washer", "idle", {"options": ["idle", "charging"], "device_class": "enum"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_STATE: "sensor.washer", CONF_ENERGY: ENERGY, CONF_POWER: POWER, CONF_METER_START: 1234.567},
    )
    assert result["errors"] == {CONF_STATE: "not_a_sigen_state"}

    with patch("custom_components.ocpp_bridge.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_STATE: STATE,
                CONF_ENERGY: ENERGY,
                CONF_POWER: POWER,
                CONF_METER_START: 1234.567,
            },
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    data = result["data"]
    assert data[CONF_CHARGER_ID] == "CP-TEST"
    assert data[CONF_ID_TAG] == STATION
    assert data[CONF_METER_START] == 1234.567
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.unique_id == _unique_id("CP-TEST")
    assert "CP-TEST" not in entry.unique_id


async def test_flow_rejects_bad_charger_id(hass: HomeAssistant, enable_custom_integrations: None) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: DEFAULT_URL, CONF_CHARGER_ID: "a/b", CONF_ID_TAG: STATION}
    )
    assert result["errors"] == {CONF_CHARGER_ID: "invalid_charger_id"}


async def test_flow_aborts_on_duplicate(hass: HomeAssistant, enable_custom_integrations: None) -> None:
    MockConfigEntry(domain=DOMAIN, unique_id=_unique_id("CP-TEST"), data={}).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: DEFAULT_URL, CONF_CHARGER_ID: "CP-TEST", CONF_ID_TAG: STATION}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_flow_rejects_id_tag_over_20_characters(hass: HomeAssistant, enable_custom_integrations: None) -> None:
    # OCPP 1.6 idTag is CiString20.
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: DEFAULT_URL, CONF_CHARGER_ID: "CP-TEST", CONF_ID_TAG: "A" * 21}
    )
    assert result["errors"] == {CONF_ID_TAG: "id_tag_too_long"}


async def test_flow_requires_station_name(hass: HomeAssistant, enable_custom_integrations: None) -> None:
    # CircleLink expects the station name as the idTag, so there is no fallback to the Charger ID.
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: DEFAULT_URL, CONF_CHARGER_ID: "CP-TEST"}
        )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: DEFAULT_URL, CONF_CHARGER_ID: "CP-TEST", CONF_ID_TAG: "   "}
    )
    assert result["errors"] == {CONF_ID_TAG: "id_tag_missing"}
