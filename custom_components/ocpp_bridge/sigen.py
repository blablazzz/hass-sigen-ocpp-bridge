"""Read a Sigenergy AC charger (Sigen EVAC) as the `sigen` integration shows it.

Pure logic, no Home Assistant imports. The charger has one enum sensor for its
state instead of separate "connected" and "charging" sensors.
"""

from __future__ import annotations

NOT_CONNECTED = "not_connected"
CHARGING = "charging"
# "reserving" is what the charger shows for about 35 s right after plug-in.
PLUGGED_IN = frozenset({"reserving", "preparing", "ev_ready", CHARGING})


def connected(state: str | None) -> bool | None:
    """Whether a car is plugged in. None when the state does not say
    (unavailable, initializing, fault, error): that never ends a session."""
    if state in PLUGGED_IN:
        return True
    if state == NOT_CONNECTED:
        return False
    return None


def charging(state: str | None) -> bool | None:
    return None if connected(state) is None else state == CHARGING
