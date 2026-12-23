"""Config and options flows for OCPP Bridge."""

from __future__ import annotations

import hashlib
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er, selector

from . import sigen
from .bridge import OcppBridge, _as_float, async_load_stored, async_save_stored
from .const import (
    CONF_CHARGER_ID,
    CONF_ENERGY,
    CONF_ID_TAG,
    CONF_METER_START,
    CONF_POWER,
    CONF_SERIAL,
    CONF_STATE,
    CONF_URL,
    DEFAULT_URL,
    DOMAIN,
)
from .meter import kwh_to_wh

ID_TAG_MAX = 20  # OCPP 1.6 IdToken is CiString20Type

# Unique ID endings the `sigen` integration gives its AC charger sensors. They
# stay the same when an entity is renamed, unlike entity IDs.
_SUFFIXES = {
    CONF_STATE: "_ac_charger_system_state",
    CONF_ENERGY: "_ac_charger_total_energy_consumed",
    CONF_POWER: "_ac_charger_charging_power",
}


def _unique_id(charger_id: str) -> str:
    """Never the Charger ID itself: it is the only credential."""
    return hashlib.sha256(charger_id.encode()).hexdigest()[:16]


class OcppBridgeConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OcppBridgeOptionsFlow:
        return OcppBridgeOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            charger_id = user_input[CONF_CHARGER_ID].strip()
            url = user_input[CONF_URL].strip()
            if not url.startswith(("ws://", "wss://")):
                errors[CONF_URL] = "invalid_url"
            if not charger_id or "/" in charger_id or " " in charger_id:
                errors[CONF_CHARGER_ID] = "invalid_charger_id"
            # CircleLink expects its station name as the idTag, not the Charger ID.
            id_tag = user_input[CONF_ID_TAG].strip()
            if not id_tag:
                errors[CONF_ID_TAG] = "id_tag_missing"
            elif len(id_tag) > ID_TAG_MAX:
                errors[CONF_ID_TAG] = "id_tag_too_long"
            if not errors:
                await self.async_set_unique_id(_unique_id(charger_id))
                self._abort_if_unique_id_configured()
                self._data = {
                    CONF_URL: url,
                    CONF_CHARGER_ID: charger_id,
                    CONF_ID_TAG: id_tag,
                    CONF_SERIAL: (user_input.get(CONF_SERIAL) or "").strip() or None,
                }
                return await self.async_step_source()

        schema = vol.Schema(
            {
                vol.Required(CONF_URL, default=DEFAULT_URL): selector.TextSelector(),
                vol.Required(CONF_CHARGER_ID): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                ),
                vol.Required(CONF_ID_TAG): selector.TextSelector(),
                vol.Optional(CONF_SERIAL): selector.TextSelector(),
            }
        )
        return self.async_show_form(
            step_id="user", data_schema=self.add_suggested_values_to_schema(schema, user_input), errors=errors
        )

    async def async_step_source(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            state = self.hass.states.get(user_input[CONF_STATE])
            if state is None or sigen.NOT_CONNECTED not in (state.attributes.get("options") or ()):
                errors[CONF_STATE] = "not_a_sigen_state"
            else:
                return self.async_create_entry(title="OCPP Bridge", data={**self._data, **user_input})

        guesses = self._guess_entities()

        def entity(key: str, device_class: str) -> Any:
            config = selector.EntitySelectorConfig(domain="sensor", device_class=device_class)
            marker = vol.Required(key, default=guesses[key]) if key in guesses else vol.Required(key)
            return marker, selector.EntitySelector(config)

        # The charger's own meter is the natural starting point for a station
        # CircleLink has not seen a session from yet.
        meter = _as_float(self.hass.states.get(guesses[CONF_ENERGY])) if CONF_ENERGY in guesses else None
        meter_marker = (
            vol.Required(CONF_METER_START) if meter is None else vol.Required(CONF_METER_START, default=meter)
        )
        fields = dict([entity(CONF_STATE, "enum"), entity(CONF_ENERGY, "energy"), entity(CONF_POWER, "power")])
        fields[meter_marker] = selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=0, step=0.001, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="kWh"
            )
        )
        return self.async_show_form(
            step_id="source",
            data_schema=self.add_suggested_values_to_schema(vol.Schema(fields), user_input),
            errors=errors,
        )

    def _guess_entities(self) -> dict[str, str]:
        entries = [e for e in er.async_get(self.hass).entities.values() if e.platform == "sigen" and not e.disabled_by]
        return {
            key: entry.entity_id
            for key, suffix in _SUFFIXES.items()
            for entry in reversed(entries)
            if entry.unique_id.endswith(suffix)
        }


class OcppBridgeOptionsFlow(OptionsFlow):
    """Align the meter register or discard stuck messages.

    Works while the integration is disabled too (the backup-recovery steps
    disable it first); then the saved state is edited directly.
    """

    def _bridge(self) -> OcppBridge | None:
        if self.config_entry.state is ConfigEntryState.LOADED:
            return self.config_entry.runtime_data
        return None

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=["meter", "discard_queue"])

    async def async_step_meter(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        bridge = self._bridge()
        if bridge is not None:
            current_wh, session_open = bridge.register.value_wh, bridge.tracker.active
        else:
            stored = await async_load_stored(self.hass, self.config_entry)
            current_wh = stored.get("register_wh", kwh_to_wh(self.config_entry.data[CONF_METER_START]))
            session_open = stored.get("tracker", {}).get("active", False)

        errors: dict[str, str] = {}
        if user_input is not None:
            new_wh = kwh_to_wh(user_input["meter_kwh"])
            if session_open:
                errors["base"] = "session_open"
            elif new_wh < current_wh:
                errors["base"] = "meter_lower"
            elif bridge is not None:
                bridge.async_set_register(user_input["meter_kwh"])
                return self.async_create_entry(data=dict(self.config_entry.options))
            else:
                await async_save_stored(self.hass, self.config_entry, {**stored, "register_wh": new_wh})
                return self.async_create_entry(data=dict(self.config_entry.options))

        schema = vol.Schema(
            {
                vol.Required("meter_kwh", default=current_wh / 1000): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0, step=0.001, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="kWh"
                    )
                )
            }
        )
        return self.async_show_form(step_id="meter", data_schema=schema, errors=errors)

    async def async_step_discard_queue(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        bridge = self._bridge()
        stored = {} if bridge is not None else await async_load_stored(self.hass, self.config_entry)
        if user_input is not None:
            if bridge is not None:
                bridge.async_discard_queue()
            else:
                await async_save_stored(self.hass, self.config_entry, {**stored, "outbox": {}, "tx_ids": {}})
            return self.async_create_entry(data=dict(self.config_entry.options))
        outbox = bridge.outbox.to_dict() if bridge is not None else stored.get("outbox", {})
        return self.async_show_form(
            step_id="discard_queue",
            data_schema=vol.Schema({}),
            description_placeholders={
                "queued": str(len(outbox.get("queue", []))),
                "set_aside": str(len(outbox.get("set_aside", []))),
            },
        )
