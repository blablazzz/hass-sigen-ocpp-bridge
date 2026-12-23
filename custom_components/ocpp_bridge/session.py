"""Turn Sigenergy AC charger readings into charging sessions.

Pure logic, no Home Assistant imports. The charger has no per-session counter,
only a lifetime meter, so a session's energy is the lifetime meter now minus
the lifetime meter just before the car was plugged in.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

AVAILABLE = "Available"
PREPARING = "Preparing"
CHARGING = "Charging"
SUSPENDED_EV = "SuspendedEV"
FINISHING = "Finishing"

DEFAULT_DEBOUNCE = timedelta(seconds=60)
DEFAULT_NOISE_KWH = 0.02
DEFAULT_CONFIRM = 2
# A resume after a longer gap than this means HA was down, not just restarting.
RESUME_GAP = timedelta(seconds=120)
# If the meter was last seen longer ago than this when a session starts, what it
# counted in between may belong to charges nobody watched: leave it out.
STALE_METER = timedelta(minutes=15)
# The meter cannot rise faster than the charger can charge (22 kW, with margin).
# Anything above that is a bad reading, not energy.
MAX_POWER_KW = 25.0
JUMP_ALLOWANCE_KWH = 1.0


@dataclass(frozen=True, slots=True)
class Reading:
    """One snapshot of the source entities. None means unavailable or unknown."""

    ts: datetime
    connected: bool | None
    charging: bool | None
    meter_kwh: float | None  # the lifetime meter
    power_kw: float | None
    # False when the meter value is a repeat, not a new state of its sensor.
    # Repeats never count as confirming a meter reset.
    meter_is_new: bool = True


@dataclass(frozen=True, slots=True)
class SessionStarted:
    ts: datetime


@dataclass(frozen=True, slots=True)
class SessionEnded:
    ts: datetime
    energy_kwh: float
    unplugged_at: datetime | None
    # The unplug happened while HA was down: the energy is right (it comes from
    # the lifetime meter), but the end time is when HA came back.
    resumed_gap: bool


@dataclass(frozen=True, slots=True)
class StatusChanged:
    status: str
    ts: datetime


Event = SessionStarted | SessionEnded | StatusChanged


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


class SessionTracker:
    """Plug-in to unplug sessions, with noise, reset and restart handling."""

    def __init__(
        self,
        state: dict[str, Any] | None = None,
        *,
        debounce: timedelta = DEFAULT_DEBOUNCE,
        noise_kwh: float = DEFAULT_NOISE_KWH,
        confirm: int = DEFAULT_CONFIRM,
    ) -> None:
        self._debounce = debounce
        self._noise = noise_kwh
        self._confirm = confirm
        s = state or {}
        self._active: bool = s.get("active", False)
        self._started_at = _dt(s.get("started_at"))
        self._meter: float | None = s.get("meter_kwh")
        self._meter_at = _dt(s.get("meter_at"))
        self._baseline: float | None = s.get("baseline_kwh")
        self._pending: list[float] = list(s.get("pending", []))
        self._unplugged_since = _dt(s.get("unplugged_since"))
        self._connected: bool | None = s.get("connected")
        self._charging: bool | None = s.get("charging")
        self._has_charged: bool = s.get("has_charged", False)
        self._resets: int = s.get("resets", 0)
        self._status: str | None = s.get("status")
        self._last_reading_at = _dt(s.get("last_reading_at"))
        self._resuming = False
        self._restored_from: datetime | None = None
        self._end_gap = False

    @classmethod
    def restore(cls, state: dict[str, Any] | None, **kwargs: Any) -> SessionTracker:
        """Rebuild the tracker after an HA restart; the first readings get checked
        against what may have happened while HA was not watching."""
        tracker = cls(state, **kwargs)
        tracker._resuming = tracker._active
        # Measure downtime from the last reading saved before the restart,
        # whatever (even all-unavailable) readings arrive first.
        tracker._restored_from = tracker._last_reading_at
        return tracker

    @property
    def active(self) -> bool:
        return self._active

    @property
    def started_at(self) -> datetime | None:
        return self._started_at

    @property
    def energy_kwh(self) -> float:
        """Energy of the open session; it never goes down."""
        if not self._active or self._meter is None or self._baseline is None:
            return 0.0
        return round(self._meter - self._baseline, 3)

    @property
    def meter_kwh(self) -> float | None:
        """The charger's lifetime meter, bad readings left out."""
        return self._meter

    @property
    def resets(self) -> int:
        return self._resets

    @property
    def status(self) -> str | None:
        return self._status

    def to_dict(self) -> dict[str, Any]:
        return {
            "active": self._active,
            "started_at": _iso(self._started_at),
            "meter_kwh": self._meter,
            "meter_at": _iso(self._meter_at),
            "baseline_kwh": self._baseline,
            "pending": list(self._pending),
            "unplugged_since": _iso(self._unplugged_since),
            "connected": self._connected,
            "charging": self._charging,
            "has_charged": self._has_charged,
            "resets": self._resets,
            "status": self._status,
            "last_reading_at": _iso(self._last_reading_at),
        }

    def update(self, r: Reading) -> list[Event]:
        events: list[Event] = []
        gap = (
            self._resuming
            and self._restored_from is not None
            and r.ts - self._restored_from > RESUME_GAP
        )
        self._last_reading_at = r.ts
        if r.charging is not None:
            self._charging = r.charging
        # A debounce that ran out before this reading ends the session first,
        # so a re-plug now starts a new one instead of continuing the old one.
        events += self._check_end(r.ts)

        meter_before = self._meter
        stale = self._meter_at is None or r.ts - self._meter_at > STALE_METER
        # Read in every state: the last energy of a session arrives just after
        # the charger has already reported the unplug.
        if r.meter_kwh is not None:
            self._observe_meter(r.meter_kwh, r.ts, r.meter_is_new)

        if r.connected is True:
            self._unplugged_since = None
            self._resuming = False
            if not self._active and self._connected is False:
                if stale:
                    meter_before = self._meter if r.meter_kwh is not None else None
                events.append(self._start(r.ts, meter_before))
        elif r.connected is False:
            if self._unplugged_since is None:
                self._unplugged_since = r.ts
            if self._resuming:
                self._resuming = False
                self._end_gap = gap
        if r.connected is not None:
            self._connected = r.connected

        if self._active and self._connected and self._charging:
            self._has_charged = True
        events += self._check_end(r.ts)
        events += self._update_status(r.ts)
        return events

    def tick(self, now: datetime) -> list[Event]:
        """Close a session whose unplug debounce ran out with no new reading."""
        return self._check_end(now) + self._update_status(now)

    def _observe_meter(self, value: float, ts: datetime, is_new: bool) -> None:
        if self._meter is None or self._meter_at is None:
            self._accept_meter(value, ts)
            return
        hours = max((ts - self._meter_at).total_seconds(), 0.0) / 3600
        highest = self._meter + JUMP_ALLOWANCE_KWH + MAX_POWER_KW * hours
        if self._meter - self._noise <= value <= highest:
            self._pending.clear()
            if value <= self._meter and self._active and self._charging:
                # Charging, yet the meter stands still: it may be frozen. Keep
                # the time it last moved, so a later catch-up is believed.
                return
            self._accept_meter(max(value, self._meter), ts)
            return
        if not is_new:
            return
        if self._pending and not 0 <= value - self._pending[-1] <= JUMP_ALLOWANCE_KWH:
            self._pending.clear()  # does not continue the previous odd reading
        self._pending.append(value)
        if len(self._pending) > self._confirm:
            # The meter really counts from somewhere else now (reset, or a
            # replaced charger). Go on from there; the step itself is not energy.
            step = self._pending[0] - self._meter
            if self._baseline is not None:
                self._baseline += step
            self._pending.clear()
            self._resets += 1
            self._accept_meter(value, ts)

    def _accept_meter(self, value: float, ts: datetime) -> None:
        self._meter = value
        self._meter_at = ts
        if self._active and self._baseline is None:
            self._baseline = value

    def _start(self, ts: datetime, baseline: float | None) -> SessionStarted:
        self._active = True
        self._started_at = ts
        self._baseline = baseline
        self._unplugged_since = None
        self._has_charged = False
        self._resets = 0
        self._end_gap = False
        return SessionStarted(ts)

    def _end(self, ts: datetime, *, unplugged_at: datetime | None, gap: bool) -> SessionEnded:
        event = SessionEnded(ts, self.energy_kwh, unplugged_at, gap)
        self._active = False
        self._started_at = None
        self._baseline = None
        self._has_charged = False
        self._end_gap = False
        return event

    def _check_end(self, now: datetime) -> list[Event]:
        if (
            self._active
            and self._unplugged_since is not None
            and now - self._unplugged_since >= self._debounce
        ):
            return [self._end(now, unplugged_at=self._unplugged_since, gap=self._end_gap)]
        return []

    def _update_status(self, ts: datetime) -> list[Event]:
        if self._connected is None:
            return []
        if not self._connected:
            status = FINISHING if self._active else AVAILABLE
        elif not self._active:
            status = PREPARING
        elif self._charging:
            status = CHARGING
        elif self._has_charged:
            status = SUSPENDED_EV
        else:
            status = PREPARING
        if status == self._status:
            return []
        self._status = status
        return [StatusChanged(status, ts)]
