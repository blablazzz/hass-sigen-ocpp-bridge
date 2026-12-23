# Sigenergy AC charger OCPP Bridge for Home Assistant

Reports the charging sessions of a **Sigenergy AC charger (Sigen EVAC)** to **CircleLink**, a Lithuanian service that pays a DAEI benefit for home charging, or to any other OCPP 1.6J backend. The charger's own OCPP is not used, so it stays free for evcc or for the mySigen app.

This is an adaptation of [sannylabs/hass-v2c-ocpp-bridge](https://github.com/sannylabs/hass-v2c-ocpp-bridge), which does the same for the V2C Trydan. The OCPP side is the same, apart from a fix that keeps quick status changes in order.

Home Assistant acts as a *virtual charge point*. It reads the sessions from the `sigen` integration (Sigenergy Local Modbus) you already have, and sends StartTransaction, MeterValues and StopTransaction with a lifetime meter reading to CircleLink. Commands from the backend (remote start/stop, charging profiles, …) are answered but **never** passed to the charger.

![How charging sessions reach CircleLink, before and after the bridge](docs/images/bridge-before-after.svg)

## What you get

| Entity | Meaning |
|---|---|
| `switch.ocpp_bridge_ocpp_connection` | Turns the connection to the backend off and on. See below. |
| `binary_sensor.ocpp_bridge_ocpp_connected` | Whether the backend WebSocket is up. Attribute `last_error`. |
| `sensor.ocpp_bridge_meter_register` | The lifetime register as CircleLink sees it, open session included (kWh). |
| `sensor.ocpp_bridge_session_energy_reported` | Energy of the open session (kWh); 0 while a session is not being reported. |
| `sensor.ocpp_bridge_last_session` | Energy of the last finished session. Attributes: start, end, meter_start, meter_stop, transaction_id. |
| `sensor.ocpp_bridge_connector_status` | Available / Preparing / Charging / SuspendedEV / Finishing. |
| `sensor.ocpp_bridge_queued_messages` | Messages waiting to be sent (diagnostic). |

Repair issues appear in **Settings → System → Repairs** when:
- the backend has been unreachable for 30 minutes;
- the idTag was not accepted;
- messages had to be set aside;
- a session ended while Home Assistant was down, so its end time is approximate.

## Before you start

You need:
- **Home Assistant** with the **Sigenergy (`sigen`)** integration showing your AC charger. The bridge reads three of its sensors: *System state*, *Total energy consumed* and *Charging power*.
- **Four values from the CircleLink app:**

| Value | Where to find it | Example |
|---|---|---|
| OCPP URL | Your charger's OCPP details in CircleLink | `wss://ocpp.circlelink.app/` |
| Charger ID | Same place as the URL | — |
| Station name | The name of your charger in the app | `My Sigen EVAC` |
| Last **Meter end** | Your latest session in the charging history. A new station has none. | `1234.567 kWh` |

Keep the Charger ID private. CircleLink asks for no password, so anyone who knows it can report sessions as your charger.

## Install

**With the Marketplace (HACS):** add `https://github.com/blablazzz/hass-sigen-ocpp-bridge` as a custom repository of type *Integration*, then download it.

**Or by hand:** copy the `custom_components/ocpp_bridge` folder into `/config/custom_components/` on Home Assistant, for example with the Filebrowser or File editor app or over SSH.

Then **restart Home Assistant**. On the first start it installs the `ocpp` library it needs.

## Set up (with no car plugged in)

1. If the charger itself was ever connected to CircleLink, remove that connection. Only one connection can use a Charger ID: if both stay on, they keep pushing each other off. A connection from the charger to evcc is no problem.
2. In Home Assistant, go to **Settings → Devices & services → Add integration** and search for **OCPP Bridge**.
3. Fill in the first form, **OCPP backend**:

   | Field | What to enter |
   |---|---|
   | OCPP URL | `wss://ocpp.circlelink.app/` (already filled in) |
   | Charger ID | Exactly as CircleLink shows it |
   | CircleLink station name | Exactly as the app shows it, at most 20 characters. If it is longer, rename the station in the app first. It is only a fallback: CircleLink normally starts each session with an idTag of its own. |
   | Charge point serial number | Leave empty |

4. Fill in the second form, **Charger data**:

   | Field | What to enter |
   |---|---|
   | Charger state, Lifetime energy, Charging power | Filled in for you from the `sigen` integration. Check that they belong to your charger. |
   | Starting meter reading | Filled in with the charger's own meter: keep it for a new station. If CircleLink already has sessions, enter its last **Meter end** if that is higher. |

   The starting meter reading matters. CircleLink counts each session as meter end minus meter start, so the reading must never go below what CircleLink last saw. You can raise it later under **Configure → Set the meter reading**, but never lower it.

5. Within a few seconds, **OCPP connected** turns on, and CircleLink shows the station **Online**.
6. Do a short test charge. When you unplug, the session is sent after about a minute. Compare the kWh in CircleLink with the bridge's **Last session** sensor.

### The OCPP connection switch

Off, the bridge closes the connection to the backend and doesn't reconnect, also after a restart, until you switch it on again.
- **A charge that starts while it is off is never reported.** The meter register still moves on by that charge's energy, so the next reported session starts from the charger's real total.
- A charge already reported as started is still closed: its StopTransaction is sent once the switch is back on. Meter values are not queued while off.
- A charge whose start was still waiting for the backend's remote start is dropped, as if it had started while off.
- No "can't connect" repair is raised while the switch is off.

## Rollback

Disable or delete the integration. Nothing on the charger was changed.

## After restoring a Home Assistant backup

The bridge's saved meter and queue go back to the time of the backup. To re-sync:
1. Disable the integration.
2. Under **Configure → Set the meter reading**, enter CircleLink's latest Meter end. The reading can only be raised.
3. Under **Configure → Discard queued messages**, drop the old queue.
4. Enable the integration again.

## How sessions are counted

- **A session** runs from plug-in to unplug. It ends after the car has been unplugged for 60 s. `unavailable`, `fault` and similar states never end a session.
- **States:** `not_connected` is unplugged. `reserving`, `preparing`, `ev_ready` and `charging` are plugged in.
- **Energy** is the charger's lifetime meter now, minus the meter just before plug-in. The last bit, which arrives just after the unplug, is included.
- **Bad readings:** a drop, or a rise faster than 25 kW allows (plus 1 kWh), is ignored. If three new readings in a row agree on it, the meter was reset or replaced: counting goes on from there, and the step itself is not counted.
- **Home Assistant down during a session:** no energy is lost, because the meter keeps counting. If the unplug was missed too, a repair notice says the end time is approximate.
- **Home Assistant down for more than 15 minutes before a session:** energy charged meanwhile is *not* reported, because it cannot be tied to a session.
- **Meter register:** what CircleLink sees. It only goes up, by the session's energy when the session ends.

## Development

```bash
uv venv --python 3.14 .venv
uv pip install --python .venv/bin/python "pytest-homeassistant-custom-component==0.13.375" "ocpp==2.1.0"
.venv/bin/python -m pytest tests/ -q
```

The tests:
- run the integration against a **local** OCPP test backend (`tests/csms.py`);
- never contact CircleLink.
