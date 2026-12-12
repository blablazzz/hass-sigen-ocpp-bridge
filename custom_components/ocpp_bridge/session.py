"""Turn V2C readings into charging sessions.

Pure logic, no Home Assistant imports. See the design doc §4.2 for the rules.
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


@dataclass(frozen=True, slots=True)
class Reading:
    """One snapshot of the source entities. None means unavailable or unknown."""

    ts: datetime
    connected: bool | None
    charging: bool | None
    energy_kwh: float | None
    power_kw: float | None


@dataclass(frozen=True, slots=True)
class SessionStarted:
    ts: datetime


@dataclass(frozen=True, slots=True)
class SessionEnded:
    ts: datetime
    energy_kwh: float
    unplugged_at: datetime | None
    # The session was closed from state seen after HA had been down,
    # so energy charged while it was down may be missing.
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
        self._closed: float = s.get("closed_kwh", 0.0)
        self._max: float = s.get("segment_max_kwh", 0.0)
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
        return round(self._closed + self._max, 3) if self._active else 0.0

    @property
    def closed_kwh(self) -> float:
        return self._closed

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
            "closed_kwh": self._closed,
            "segment_max_kwh": self._max,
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

        if r.connected is True:
            self._unplugged_since = None
            if not self._active and self._connected is False:
                events.append(self._start(r.ts))
        elif r.connected is False:
            if self._unplugged_since is None:
                self._unplugged_since = r.ts
            # A drop to 0.0 at unplug is not a mid-session reset.
            self._pending.clear()
            if self._resuming:
                self._resuming = False
                self._end_gap = gap
        if r.connected is not None:
            self._connected = r.connected

        if self._active and self._connected and r.energy_kwh is not None:
            if self._resuming:
                self._resuming = False
                if gap and r.energy_kwh < self._max - self._noise:
                    # Unplugged and plugged in again while HA was down.
                    events.append(self._end(r.ts, unplugged_at=None, gap=True))
                    events.append(self._start(r.ts))
            self._observe_energy(r.energy_kwh)

        if self._active and self._connected and self._charging:
            self._has_charged = True
        events += self._check_end(r.ts)
        events += self._update_status(r.ts)
        return events

    def tick(self, now: datetime) -> list[Event]:
        """Close a session whose unplug debounce ran out with no new reading."""
        return self._check_end(now) + self._update_status(now)

    def _observe_energy(self, value: float) -> None:
        if self._pending:
            if value >= self._max - self._noise:
                # Back near the old maximum: the drop was a glitch.
                self._pending.clear()
                self._max = max(self._max, value)
                return
            self._pending.append(value)
            if len(self._pending) > self._confirm:
                self._closed = round(self._closed + self._max, 3)
                self._max = max(self._pending)
                self._pending.clear()
                self._resets += 1
            return
        if value >= self._max - self._noise:
            self._max = max(self._max, value)
        else:
            self._pending = [value]

    def _start(self, ts: datetime) -> SessionStarted:
        self._active = True
        self._started_at = ts
        self._closed = 0.0
        self._max = 0.0
        self._pending = []
        self._unplugged_since = None
        self._has_charged = False
        self._resets = 0
        self._end_gap = False
        return SessionStarted(ts)

    def _end(self, ts: datetime, *, unplugged_at: datetime | None, gap: bool) -> SessionEnded:
        event = SessionEnded(ts, self.energy_kwh, unplugged_at, gap)
        self._active = False
        self._started_at = None
        self._closed = 0.0
        self._max = 0.0
        self._pending = []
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
