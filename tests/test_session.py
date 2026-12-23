"""Session tracker: the lifetime meter, dropouts, unplug and restart edge cases."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from custom_components.ocpp_bridge import sigen
from custom_components.ocpp_bridge.session import Reading, SessionEnded, SessionStarted, SessionTracker, StatusChanged

T0 = datetime.fromisoformat("2026-01-15T10:00:00+02:00")
M = 2000.0  # the lifetime meter at T0


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def reading(seconds: float, state: str | None, meter: float | None, *, new: bool = True) -> Reading:
    return Reading(at(seconds), sigen.connected(state), sigen.charging(state), meter, None, new)


def of(events: list, kind: type) -> list:
    return [e for e in events if isinstance(e, kind)]


def idle() -> SessionTracker:
    tracker = SessionTracker()
    tracker.update(reading(0, "not_connected", M))
    return tracker


def charging(kwh: float = 0.5) -> SessionTracker:
    """A session open since 10 s, with this much charged by 100 s."""
    tracker = idle()
    tracker.update(reading(10, "reserving", M))
    tracker.update(reading(45, "charging", M))
    tracker.update(reading(100, "charging", M + kwh))
    return tracker


@pytest.mark.parametrize(
    ("state", "connected", "is_charging"),
    [
        ("not_connected", False, False),
        ("reserving", True, False),
        ("preparing", True, False),
        ("ev_ready", True, False),
        ("charging", True, True),
        ("initializing", None, None),
        ("fault", None, None),
        ("error", None, None),
        ("unavailable", None, None),
        ("unknown", None, None),
        (None, None, None),
    ],
)
def test_state_mapping(state: str | None, connected: bool | None, is_charging: bool | None) -> None:
    assert sigen.connected(state) is connected
    assert sigen.charging(state) is is_charging


def test_status_sequence() -> None:
    tracker = SessionTracker()
    events = []
    for i, state in enumerate(["not_connected", "reserving", "charging", "preparing", "not_connected"]):
        events += tracker.update(reading(i * 10, state, M))
    events += tracker.tick(at(101))
    assert [e.status for e in of(events, StatusChanged)] == [
        "Available",
        "Preparing",
        "Charging",
        "SuspendedEV",
        "Finishing",
        "Available",
    ]


def test_energy_counts_from_the_meter_before_plug_in() -> None:
    tracker = idle()
    tracker.update(reading(10, "charging", M + 0.02))  # already moving when first seen
    tracker.update(reading(20, "charging", M + 0.05))
    assert tracker.energy_kwh == pytest.approx(0.05)


def test_energy_seen_after_unplug_belongs_to_the_session() -> None:
    tracker = charging()
    tracker.update(reading(110, "not_connected", M + 0.5))
    tracker.update(reading(110.001, "not_connected", M + 0.52))
    ended = of(tracker.tick(at(171)), SessionEnded)
    assert ended[0].energy_kwh == pytest.approx(0.52)
    assert ended[0].unplugged_at == at(110)


def test_flapping_never_ends_a_session() -> None:
    tracker = charging()
    events = []
    for i in range(120):
        events += tracker.update(reading(110 + i * 15, None if i % 2 else "charging", None if i % 2 else M + 0.5))
    assert not of(events, SessionEnded)
    assert tracker.active


def test_unavailable_does_not_break_unplug_debounce() -> None:
    tracker = charging()
    events = tracker.update(reading(110, "not_connected", M + 0.5))
    events += tracker.update(reading(140, None, None))
    events += tracker.update(reading(150, "not_connected", M + 0.5))
    assert not of(events, SessionEnded)
    assert len(of(tracker.tick(at(170)), SessionEnded)) == 1


def test_replug_within_debounce_keeps_session() -> None:
    tracker = charging()
    tracker.update(reading(110, "not_connected", M + 0.5))
    tracker.update(reading(140, "charging", M + 0.6))
    assert not of(tracker.tick(at(400)), SessionEnded)
    assert tracker.energy_kwh == pytest.approx(0.6)


def test_replug_after_debounce_before_tick_splits_sessions() -> None:
    tracker = charging()
    events = tracker.update(reading(110, "not_connected", M + 0.5))
    events += tracker.update(reading(171, "preparing", M + 0.5))
    assert [type(e) for e in events if not isinstance(e, StatusChanged)] == [SessionEnded, SessionStarted]
    tracker.update(reading(200, "charging", M + 0.7))
    assert tracker.energy_kwh == pytest.approx(0.2)


def test_zero_glitch_adds_nothing() -> None:
    tracker = charging()
    for i, meter in enumerate([0.0, M + 0.51, 0.0, 0.0, M + 0.52]):
        tracker.update(reading(110 + i * 5, "charging", meter))
    assert tracker.resets == 0
    assert tracker.energy_kwh == pytest.approx(0.52)


def test_zero_glitch_at_plug_in_does_not_become_the_baseline() -> None:
    tracker = idle()
    tracker.update(reading(10, "reserving", 0.0))
    tracker.update(reading(45, "charging", M + 0.1))
    assert tracker.energy_kwh == pytest.approx(0.1)


def test_impossible_jump_is_not_energy() -> None:
    # 100 kWh in 5 s: never reported, whether it goes away or stays.
    tracker = charging()
    tracker.update(reading(105, "charging", M + 100))
    assert tracker.energy_kwh == pytest.approx(0.5)
    tracker.update(reading(110, "charging", M + 0.51))
    assert tracker.energy_kwh == pytest.approx(0.51)
    for i in range(3):
        tracker.update(reading(115 + i * 5, "charging", M + 100 + i / 100))
    assert tracker.resets == 1
    assert tracker.energy_kwh == pytest.approx(0.53)


def test_replaced_charger_goes_on_from_its_own_meter() -> None:
    tracker = charging()
    for i, meter in enumerate([3.00, 3.01, 3.02, 3.10]):
        tracker.update(reading(110 + i * 5, "charging", meter))
    assert tracker.resets == 1
    assert tracker.energy_kwh == pytest.approx(0.6)


def test_repeated_values_do_not_confirm_a_reset() -> None:
    tracker = charging()
    tracker.update(reading(110, "charging", 0.0))
    for i in range(20):
        tracker.update(reading(111 + i, "charging", 0.0, new=False))
    assert tracker.resets == 0


def test_long_dropout_catches_up() -> None:
    tracker = charging()
    tracker.update(reading(110, None, None))
    tracker.update(reading(3710, "charging", M + 11.5))  # 11 kWh in an hour is plausible
    assert tracker.energy_kwh == pytest.approx(11.5)


def test_frozen_meter_catches_up() -> None:
    # The sensor stands still for an hour of charging, then shows the real value.
    tracker = charging()
    for i in range(720):
        tracker.update(reading(105 + i * 5, "charging", M + 0.5, new=False))
    tracker.update(reading(3710, "charging", M + 11.5))
    assert tracker.energy_kwh == pytest.approx(11.5)


def test_restart_mid_session_keeps_all_energy() -> None:
    tracker = SessionTracker.restore(charging().to_dict())
    events = tracker.update(reading(3700, None, None))
    events += tracker.update(reading(3701, "charging", M + 11.0))
    assert not of(events, (SessionEnded, SessionStarted))
    assert tracker.energy_kwh == pytest.approx(11.0)


def test_unplugged_while_down_keeps_energy_and_flags_the_time() -> None:
    tracker = SessionTracker.restore(charging().to_dict())
    tracker.update(reading(3700, None, None))
    tracker.update(reading(3701, "not_connected", None))
    tracker.update(reading(3701.001, "not_connected", M + 8.0))
    ended = of(tracker.tick(at(3762)), SessionEnded)
    assert ended[0].energy_kwh == pytest.approx(8.0)
    assert ended[0].resumed_gap


def test_plugged_in_during_a_short_restart_counts_from_before() -> None:
    tracker = SessionTracker.restore(idle().to_dict())
    events = tracker.update(reading(120, "charging", None))
    tracker.update(reading(120.001, "charging", M + 0.2))
    assert len(of(events, SessionStarted)) == 1
    assert tracker.energy_kwh == pytest.approx(0.2)


@pytest.mark.parametrize("meter_first", [True, False])
def test_unwatched_charges_are_left_out_after_a_long_outage(meter_first: bool) -> None:
    # Down for two days: the 60 kWh may be other sessions, so it is not claimed.
    tracker = SessionTracker.restore(idle().to_dict())
    day = 86400
    if not meter_first:
        tracker.update(reading(2 * day, "charging", None))
    tracker.update(reading(2 * day + 0.001, "charging", M + 60))
    assert tracker.active
    assert tracker.energy_kwh == 0
    tracker.update(reading(2 * day + 60, "charging", M + 60.2))
    assert tracker.energy_kwh == pytest.approx(0.2)


def test_long_idle_with_ha_running_is_not_an_outage() -> None:
    tracker = idle()
    for i in range(1, 100):
        tracker.update(reading(i * 600, "not_connected", M, new=False))
    tracker.update(reading(99 * 600 + 5, "charging", M + 0.02))
    assert tracker.energy_kwh == pytest.approx(0.02)


def test_fresh_start_while_plugged_waits_for_unplug() -> None:
    tracker = SessionTracker()
    events = tracker.update(reading(0, "charging", M))
    assert not of(events, SessionStarted)
    events = tracker.update(reading(100, "not_connected", M + 0.3))
    events += tracker.update(reading(200, "reserving", M + 0.3))
    assert len(of(events, SessionStarted)) == 1
    assert tracker.energy_kwh == 0


def test_state_round_trip() -> None:
    tracker = charging()
    tracker.update(reading(105, "charging", 0.0))  # a pending odd reading
    clone = SessionTracker(tracker.to_dict())
    assert clone.to_dict() == tracker.to_dict()
