"""Lifetime register and the persisted outbox."""

from __future__ import annotations

import pytest

from custom_components.ocpp_bridge.meter import MeterRegister, kwh_to_wh
from custom_components.ocpp_bridge.outbox import Outbox


def test_kwh_to_wh_rounds_to_integer_wh() -> None:
    assert kwh_to_wh(17.25) == 17250
    assert kwh_to_wh(1234.567) == 1234567
    assert kwh_to_wh(0.07 + 17.18) == 17250


def test_register_readings_and_commit() -> None:
    register = MeterRegister(1234567)
    assert register.start_value() == 1234567
    assert register.reading(1.5) == 1236067
    assert register.commit(17.25) == 1251817
    assert register.value_wh == 1251817


def test_register_never_goes_down() -> None:
    register = MeterRegister(1234567)
    with pytest.raises(ValueError):
        register.set(1234566, session_active=False)
    with pytest.raises(ValueError):
        register.commit(-0.01)
    register.set(1238795, session_active=False)
    assert register.value_wh == 1238795


def test_register_set_refused_during_session() -> None:
    register = MeterRegister(1234567)
    with pytest.raises(ValueError):
        register.set(1238795, session_active=True)


def test_outbox_is_fifo_and_keeps_ids_across_retries() -> None:
    outbox = Outbox()
    first = outbox.put("StartTransaction", {"meter_start": 1}, "s1")
    outbox.put("MeterValues", {"connector_id": 1}, "s1")
    assert outbox.peek() == first
    assert not outbox.fail(first)
    assert outbox.peek().id == first.id
    assert outbox.peek().attempts == 1


def test_placeholder_resolved_after_start_ack() -> None:
    outbox = Outbox()
    start = outbox.put("StartTransaction", {"meter_start": 1}, "s1")
    meter = outbox.put("MeterValues", {"connector_id": 1, "meter_value": []}, "s1")
    stop = outbox.put("StopTransaction", {"meter_stop": 2}, "s1")
    assert outbox.resolve(start) == {"meter_start": 1}
    outbox.ack(start, transaction_id=4242)
    assert outbox.resolve(meter)["transaction_id"] == 4242
    outbox.ack(meter)
    assert outbox.resolve(stop) == {"meter_stop": 2, "transaction_id": 4242}
    outbox.ack(stop)
    assert len(outbox) == 0
    assert "s1" not in outbox.to_dict()["tx_ids"]  # forgotten once the session is done


def test_set_aside_start_cascades_to_its_session_only() -> None:
    outbox = Outbox(max_attempts=5)
    start = outbox.put("StartTransaction", {"meter_start": 1}, "s1")
    outbox.put("StopTransaction", {"meter_stop": 2}, "s1")
    later = outbox.put("StartTransaction", {"meter_start": 2}, "s2")
    results = [outbox.fail(start) for _ in range(5)]
    assert results == [False, False, False, False, True]
    assert [m.session_ref for m in outbox.set_aside] == ["s1", "s1"]
    assert outbox.peek() == later


def test_round_trip() -> None:
    outbox = Outbox()
    start = outbox.put("StartTransaction", {"meter_start": 1}, "s1")
    outbox.ack(start, transaction_id=7)
    outbox.put("StopTransaction", {"meter_stop": 2}, "s1")
    clone = Outbox(outbox.to_dict())
    assert clone.to_dict() == outbox.to_dict()
    assert clone.resolve(clone.peek())["transaction_id"] == 7


def test_discard_all() -> None:
    outbox = Outbox()
    outbox.put("StartTransaction", {"meter_start": 1}, "s1")
    outbox.discard_all()
    assert len(outbox) == 0
    assert outbox.set_aside == []


def test_thin_never_removes_the_message_in_flight() -> None:
    outbox = Outbox()
    head = outbox.put("MeterValues", {"connector_id": 1}, "s1")
    for _ in range(5):
        outbox.put("MeterValues", {"connector_id": 1}, "s1")
    outbox.thin_meter_values(keep=2)
    assert outbox.peek() is head
    assert len(outbox) == 3


def test_ack_and_fail_tolerate_a_removed_message() -> None:
    outbox = Outbox()
    start = outbox.put("StartTransaction", {"meter_start": 1}, "s1")
    outbox.discard_all()
    outbox.ack(start, transaction_id=9)
    assert outbox.fail(start) is False
    assert len(outbox) == 0
    assert outbox.transaction_id("s1") is None


def test_dead_session_drops_meter_values_and_keeps_start_and_stop() -> None:
    # No flood of set-aside MeterValues, Start never evicted.
    outbox = Outbox(max_attempts=1)
    start = outbox.put("StartTransaction", {"meter_start": 1}, "s1")
    assert outbox.fail(start) is True
    for _ in range(150):
        assert outbox.put("MeterValues", {"connector_id": 1}, "s1") is None
    outbox.put("StopTransaction", {"meter_stop": 2}, "s1")
    assert [m.action for m in outbox.set_aside] == ["StartTransaction", "StopTransaction"]
    assert len(outbox) == 0
    later = outbox.put("StartTransaction", {"meter_start": 2}, "s2")
    assert outbox.peek() is later
