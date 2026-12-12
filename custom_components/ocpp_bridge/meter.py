"""The bridge's own lifetime energy register. It only ever goes up."""

from __future__ import annotations


def kwh_to_wh(kwh: float) -> int:
    return round(kwh * 1000)


class MeterRegister:
    """The value CircleLink sees as the charger's Energy.Active.Import.Register."""

    def __init__(self, value_wh: int) -> None:
        self.value_wh = int(value_wh)

    def start_value(self) -> int:
        """meterStart for a session that begins now."""
        return self.value_wh

    def reading(self, session_kwh: float) -> int:
        """The register while a session is open, as sent in MeterValues and meterStop."""
        return self.value_wh + kwh_to_wh(session_kwh)

    def commit(self, session_kwh: float) -> int:
        """Advance past a finished session, once CircleLink has acknowledged its stop."""
        if session_kwh < 0:
            raise ValueError("session energy cannot be negative")
        self.value_wh = self.reading(session_kwh)
        return self.value_wh

    def set(self, new_wh: int, *, session_active: bool) -> None:
        """Align with CircleLink's last "Meter end": only upwards, only between sessions."""
        if session_active:
            raise ValueError("the register cannot be changed while a session is open")
        if new_wh < self.value_wh:
            raise ValueError("the register cannot go down")
        self.value_wh = int(new_wh)
