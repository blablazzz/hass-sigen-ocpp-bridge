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

## Before you start

You need:
- **Home Assistant** with the core **V2C** integration already set up for your Trydan. The bridge reads four of its entities: car connected, charging, charge energy and charge power.
- **The V2C app**, to switch the charger's own OCPP off.
- **Four values from the CircleLink app:**

| Value | Where to find it | Example |
|---|---|---|
| OCPP URL | Your charger's OCPP details in CircleLink | `wss://ocpp.circlelink.app/` |
| Charger ID | Same place as the URL | — |
| Station name | The name of your charger in the app | `Home Trydan` |
| Last **Meter end** | Your latest session in the charging history | `555.772 kWh` |

If the charger's own OCPP was set up before, the V2C app's OCPP settings show the same URL and Charger ID.

Keep the Charger ID private. CircleLink asks for no password, so anyone who knows it can report sessions as your charger.

## Install

**With the Terminal & SSH app** (one command):

```bash
cd /tmp && curl -fsSL https://github.com/sannylabs/hass-v2c-ocpp-bridge/archive/refs/heads/main.tar.gz | tar -xz && mkdir -p /config/custom_components && rm -rf /config/custom_components/ocpp_bridge && cp -r hass-v2c-ocpp-bridge-main/custom_components/ocpp_bridge /config/custom_components/ && rm -rf hass-v2c-ocpp-bridge-main
```

**Or by hand:** download this repository as a ZIP (**Code → Download ZIP**). Copy its `custom_components/ocpp_bridge` folder into `/config/custom_components/` on Home Assistant, using the Samba share or File editor app. Create `custom_components` if it doesn't exist.

Then **restart Home Assistant**. On the first start it installs the `ocpp` library it needs.

## Set up (with no car plugged in)

1. In the **V2C app**, switch the charger's **OCPP off**. Only one connection can use a Charger ID: if both stay on, they keep pushing each other off.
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
   | Car connected, Charging, Session energy, Charge power | Your V2C entities. They are usually filled in for you: check that they belong to your Trydan. |
   | Starting meter reading | CircleLink's last **Meter end**, in kWh |

   The starting meter reading matters. CircleLink counts each session as meter end minus meter start, so the reading must never go below what CircleLink last saw. You can raise it later under **Configure → Set the meter reading**, but never lower it.

5. Within a few seconds, **OCPP connected** turns on, and CircleLink shows the station **Online**.
6. Do a short test charge. When you unplug, the session is sent after about a minute. Compare the kWh in CircleLink with the bridge's **Last session** sensor.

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
