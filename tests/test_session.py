"""Session tracker: noise, resets, dropouts, unplug and restart edge cases."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from custom_components.ocpp_bridge.session import (
    Reading,
    SessionEnded,
    SessionStarted,
    SessionTracker,
    StatusChanged,
)

T0 = datetime.fromisoformat("2026-01-15T10:00:00+02:00")


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def active_state(ts: datetime, energy_kwh: float, *, charging: bool | None) -> dict:
    """A saved state with a session already open, as if HA had been running."""
    return {
        "active": True,
        "started_at": ts.isoformat(),
        "closed_kwh": 0.0,
        "segment_max_kwh": energy_kwh,
        "pending": [],
        "unplugged_since": None,
        "connected": True,
        "charging": charging,
        "has_charged": bool(charging),
        "resets": 0,
        "status": "Charging" if charging else "Preparing",
        "last_reading_at": ts.isoformat(),
    }


def replay(tracker: SessionTracker, readings: list[Reading]) -> list:
    events = []
    for reading in readings:
        events += tracker.update(reading)
    return events


def of(events: list, kind: type) -> list:
    return [e for e in events if isinstance(e, kind)]


def test_flapping_never_ends_a_session() -> None:
    tracker = SessionTracker(active_state(at(0), 1.0, charging=True))
    events = []
    for i in range(1, 120):
        connected = None if i % 2 else True
        events += tracker.update(Reading(at(i * 15), connected, connected, 1.0 if connected else None, None))
    events += tracker.tick(at(2000))
    assert not of(events, SessionEnded)
    assert tracker.active


def test_unavailable_does_not_break_unplug_debounce() -> None:
    tracker = SessionTracker(active_state(at(0), 2.0, charging=True))
    events = tracker.update(Reading(at(10), False, False, 0.0, 0.0))
    events += tracker.update(Reading(at(40), None, None, None, None))
    events += tracker.update(Reading(at(50), False, False, 0.0, 0.0))
    assert not of(events, SessionEnded)
    events += tracker.tick(at(70))
    ended = of(events, SessionEnded)
    assert len(ended) == 1
    assert ended[0].energy_kwh == pytest.approx(2.0)
    assert ended[0].unplugged_at == at(10)


def test_replug_within_debounce_keeps_session() -> None:
    tracker = SessionTracker(active_state(at(0), 2.0, charging=True))
    tracker.update(Reading(at(10), False, False, 0.0, 0.0))
    tracker.update(Reading(at(40), True, True, 2.0, 3.0))
    assert not of(tracker.tick(at(200)), SessionEnded)
    assert tracker.active


def test_glitch_drop_recovers() -> None:
    tracker = SessionTracker(active_state(at(0), 5.0, charging=True))
    replay(tracker, [Reading(at(i), True, True, e, 3.0) for i, e in enumerate([3.0, 5.01, 5.02], 1)])
    assert tracker.resets == 0
    assert tracker.energy_kwh == pytest.approx(5.02)


def test_reset_first_seen_after_long_dropout() -> None:
    tracker = SessionTracker(active_state(at(0), 5.0, charging=True))
    tracker.update(Reading(at(10), None, None, None, None))
    replay(tracker, [Reading(at(600 + i), True, True, e, 3.0) for i, e in enumerate([0.40, 0.45, 0.50])])
    assert tracker.resets == 1
    assert tracker.energy_kwh == pytest.approx(5.50)


def test_unplug_energy_zero_before_connected_off() -> None:
    tracker = SessionTracker(active_state(at(0), 3.70, charging=True))
    events = tracker.update(Reading(at(10), True, True, 0.0, 0.0))
    events += tracker.update(Reading(at(10.001), False, True, 0.0, 0.0))
    events += tracker.update(Reading(at(10.002), False, False, 0.0, 0.0))
    events += tracker.tick(at(80))
    ended = of(events, SessionEnded)
    assert len(ended) == 1
    assert ended[0].energy_kwh == pytest.approx(3.70)
    assert tracker.resets == 0


def test_resume_unplugged_closes_with_saved_energy() -> None:
    saved = SessionTracker(active_state(at(0), 4.2, charging=True)).to_dict()
    tracker = SessionTracker.restore(saved)
    events = tracker.update(Reading(at(600), False, False, 0.0, 0.0))
    events += tracker.tick(at(661))
    ended = of(events, SessionEnded)
    assert len(ended) == 1
    assert ended[0].energy_kwh == pytest.approx(4.2)
    assert ended[0].resumed_gap


def test_resume_replugged_closes_old_starts_new() -> None:
    tracker = SessionTracker.restore(active_state(at(0), 4.2, charging=True))
    events = tracker.update(Reading(at(1800), True, True, 0.3, 3.0))
    ended = of(events, SessionEnded)
    assert len(ended) == 1
    assert ended[0].energy_kwh == pytest.approx(4.2)
    assert ended[0].resumed_gap
    assert len(of(events, SessionStarted)) == 1
    assert events.index(ended[0]) < events.index(of(events, SessionStarted)[0])
    assert tracker.energy_kwh == pytest.approx(0.3)


def test_resume_still_charging_continues() -> None:
    tracker = SessionTracker.restore(active_state(at(0), 4.2, charging=True))
    events = tracker.update(Reading(at(90), True, True, 4.5, 3.0))
    assert not of(events, SessionEnded)
    assert not of(events, SessionStarted)
    assert tracker.energy_kwh == pytest.approx(4.5)


def test_resume_after_short_restart_treats_drop_as_possible_reset() -> None:
    tracker = SessionTracker.restore(active_state(at(0), 4.2, charging=True))
    events = tracker.update(Reading(at(60), True, True, 0.1, 3.0))
    assert not of(events, SessionEnded)
    replay(tracker, [Reading(at(61 + i), True, True, e, 3.0) for i, e in enumerate([0.12, 0.14])])
    assert tracker.resets == 1
    assert tracker.energy_kwh == pytest.approx(4.34)


def test_fresh_start_while_plugged_waits_for_unplug() -> None:
    tracker = SessionTracker()
    events = tracker.update(Reading(at(0), True, True, 6.0, 3.0))
    assert not of(events, SessionStarted)
    assert not tracker.active
    events = tracker.update(Reading(at(100), False, False, 0.0, 0.0))
    events += tracker.update(Reading(at(200), True, False, 0.0, 0.0))
    assert len(of(events, SessionStarted)) == 1


def test_status_sequence() -> None:
    tracker = SessionTracker()
    events = []
    events += tracker.update(Reading(at(0), False, False, 0.0, 0.0))
    events += tracker.update(Reading(at(10), True, False, 0.0, 0.0))
    events += tracker.update(Reading(at(20), True, True, 0.1, 3.0))
    events += tracker.update(Reading(at(30), True, False, 0.5, 0.0))
    events += tracker.update(Reading(at(40), False, False, 0.0, 0.0))
    events += tracker.tick(at(101))
    assert [e.status for e in of(events, StatusChanged)] == [
        "Available",
        "Preparing",
        "Charging",
        "SuspendedEV",
        "Finishing",
        "Available",
    ]


def test_state_round_trip() -> None:
    tracker = SessionTracker(active_state(at(0), 1.0, charging=True))
    tracker.update(Reading(at(5), True, True, 0.5, 3.0))  # a pending drop
    clone = SessionTracker(tracker.to_dict())
    assert clone.to_dict() == tracker.to_dict()


def test_restore_gap_survives_an_unavailable_first_reading() -> None:
    # An all-unavailable reading must not hide the downtime gap.
    tracker = SessionTracker.restore(active_state(at(0), 4.2, charging=True))
    events = tracker.update(Reading(at(1800), None, None, None, None))
    events += tracker.update(Reading(at(1801), True, True, 0.3, 3.0))
    ended = of(events, SessionEnded)
    assert len(ended) == 1 and ended[0].resumed_gap
    assert ended[0].energy_kwh == pytest.approx(4.2)
    assert len(of(events, SessionStarted)) == 1


def test_replug_after_debounce_before_tick_splits_sessions() -> None:
    # Re-plugged after 61 s, before any tick ran.
    tracker = SessionTracker(active_state(at(0), 2.0, charging=True))
    events = tracker.update(Reading(at(10), False, False, None, None))
    events += tracker.update(Reading(at(71), True, False, None, None))
    ended = of(events, SessionEnded)
    assert len(ended) == 1
    assert ended[0].unplugged_at == at(10)
    assert [e.ts for e in of(events, SessionStarted)] == [at(71)]
    assert events.index(ended[0]) < events.index(of(events, SessionStarted)[0])
