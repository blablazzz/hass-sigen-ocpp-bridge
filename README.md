# V2C Trydan OCPP Bridge for Home Assistant

A V2C Trydan wallbox can be registered with **CircleLink**, a Lithuanian service that records home charging sessions over OCPP. For each kWh recorded, CircleLink pays a DAEI benefit of 3.9 ct, which is credited in the CircleLink app and paid out to a bank account.

To report to CircleLink, the charger's own OCPP client has to be switched on. That changes how the charger behaves:
- it always starts charging at maximum current;
- the physical buttons stop working;
- and so on.

This integration lets the charger keep behaving normally, with its own OCPP **off**, while **Home Assistant** sends the charging sessions to CircleLink (or any OCPP 1.6J backend) in the charger's place.

Home Assistant acts as a *virtual charge point*. It reads the sessions from the core V2C integration you already have, and sends StartTransaction, MeterValues and StopTransaction with a lifetime meter reading to CircleLink. Commands from the backend (remote start/stop, charging profiles, …) are answered but **never** passed to the charger.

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
- a session may be under-reported because Home Assistant was down when it ended.

## Install

1. Copy `custom_components/ocpp_bridge/` to `/config/custom_components/ocpp_bridge/` on Home Assistant, using the File editor, Samba share, or Terminal & SSH App.
2. Restart Home Assistant. It installs the `ocpp==2.1.0` library on first start.

## Switch over (do this with no car plugged in)

1. In the CircleLink app, note the last **Meter end** (for example `555.772 kWh`), the **OCPP URL**, the **Charger ID** and the charger's **station name**.
2. In the V2C app, **switch OCPP off** on the charger. Only one connection can use a Charger ID.
3. In Home Assistant, go to **Settings → Devices & services → Add integration → OCPP Bridge**:
   - **OCPP URL:** `wss://ocpp.circlelink.app/` (the default).
   - **Charger ID:** as shown in the CircleLink app.
   - **CircleLink station name:** exactly as the app shows it, at most 20 characters. It is a fallback: when the car is plugged in, CircleLink starts the session itself with an idTag of its own, and the bridge uses that one. The station name is sent only if no such start arrives within 30 s. If the name is longer, rename the station in the app first.
   - The V2C entities are pre-filled. Check them.
   - **Starting meter reading:** CircleLink's last Meter end.
4. Check that `OCPP connected` turns on, and that CircleLink shows the station **Online**. CircleLink may first answer the connection with "Pending" and then ask the bridge to connect again; the bridge does so straight away.
5. Do a short test charge. Compare the kWh CircleLink records with the V2C session energy and `Last session`.

### The OCPP connection switch

Off, the bridge closes the connection to the backend and doesn't reconnect, also after a restart, until you switch it on again.
- **A charge that starts while it is off is never reported.** That way nothing is counted twice if the charger's own OCPP reports it meanwhile. The meter register still moves on by that charge's energy, so the next reported session starts from the charger's real total.
- A charge already reported as started is still closed: its StopTransaction is sent once the switch is back on. Meter values are not queued while off.
- A charge whose start was still waiting for the backend's remote start is dropped, as if it had started while off.
- No "can't connect" repair is raised while the switch is off.

## Rollback

Disable the integration, then switch OCPP back on in the V2C app.

## After restoring a Home Assistant backup

The bridge's saved meter and queue go back to the time of the backup. To re-sync:
1. Disable the integration.
2. Under **Configure → Set the meter reading**, enter CircleLink's latest Meter end. The reading can only be raised.
3. Under **Configure → Discard queued messages**, drop the old queue.
4. Enable the integration again.

## How sessions are counted

- **A session** runs from plug-in to unplug. It ends after the car has been unplugged for 60 s. Brief `unavailable` readings never end a session.
- **Noise:** a drop of up to 0.02 kWh in the V2C session energy is ignored.
- **Resets:** a bigger drop, confirmed by two more readings, is a reset of the charger's counter. The energy before it is kept and added on.
- **Meter register:** it only goes up. It advances by the session's energy when the session ends.

## Development

```bash
uv venv --python 3.14 .venv
uv pip install --python .venv/bin/python "pytest-homeassistant-custom-component==0.13.375" "ocpp==2.1.0"
.venv/bin/python -m pytest tests/ -q
```

The tests:
- run the integration against a **local** OCPP test backend (`tests/csms.py`);
- never contact CircleLink.
