"""OCPP link against the local test central system."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import aiohttp
from ocpp.v16 import call
import pytest

from custom_components.ocpp_bridge.ocpp_link import OcppLink
from custom_components.ocpp_bridge.outbox import Outbox, QueuedMessage

from .csms import Csms

# Only the local test backend on 127.0.0.1 is used.
pytestmark = pytest.mark.usefixtures("socket_enabled")

BOOT = {"charge_point_vendor": "Sigenergy", "charge_point_model": "AC Charger", "firmware_version": "2.5.1"}
TS = "2026-01-15T09:42:27Z"


@dataclass
class Harness:
    csms: Csms
    link: OcppLink
    outbox: Outbox
    acks: list[QueuedMessage] = field(default_factory=list)
    set_aside: list[QueuedMessage] = field(default_factory=list)
    status: dict[str, Any] = field(default_factory=lambda: {"value": "Available"})


@pytest.fixture
async def harness() -> AsyncIterator[Harness]:
    csms = Csms()
    url = await csms.start()
    outbox = Outbox()
    async with aiohttp.ClientSession() as session:
        h: Harness
        link = OcppLink(
            session,
            url,
            "CP-TEST",
            BOOT,
            outbox,
            get_status=lambda: h.status["value"],
            get_meter_sample=lambda: None,
            on_change=lambda: None,
            on_ack=lambda message, result: h.acks.append(message),
            on_set_aside=lambda message: h.set_aside.append(message),
            response_timeout=2,
            retry_interval=0.02,
            backoff_min=0.05,
            backoff_max=0.2,
        )
        h = Harness(csms, link, outbox)
        link.start()
        await csms.wait_for(lambda: link.connected)
        yield h
        await link.stop()
    await csms.stop()


def start_payload(meter_start: int = 1234567) -> dict[str, Any]:
    return {"connector_id": 1, "id_tag": "TAG", "meter_start": meter_start, "timestamp": TS}


async def test_boot_and_status(harness: Harness) -> None:
    csms = harness.csms
    await csms.wait_for(lambda: csms.of("StatusNotification"))
    assert csms.path_id == "CP-TEST"
    assert csms.protocol == "ocpp1.6"
    boot = csms.of("BootNotification")[0]
    assert (boot["charge_point_vendor"], boot["charge_point_model"], boot["firmware_version"]) == (
        "Sigenergy",
        "AC Charger",
        "2.5.1",
    )
    status = csms.of("StatusNotification")[0]
    assert (status["connector_id"], status["status"], status["error_code"]) == (1, "Available", "NoError")


async def test_transaction_flow_uses_real_transaction_id(harness: Harness) -> None:
    outbox, csms = harness.outbox, harness.csms
    outbox.put("StartTransaction", start_payload(), "s1")
    outbox.put(
        "MeterValues",
        {
            "connector_id": 1,
            "meter_value": [
                {
                    "timestamp": TS,
                    "sampled_value": [
                        {"value": "1234795", "measurand": "Energy.Active.Import.Register", "unit": "Wh"},
                        {"value": "3200", "measurand": "Power.Active.Import", "unit": "W"},
                    ],
                }
            ],
        },
        "s1",
    )
    outbox.put("StopTransaction", {"meter_stop": 1251817, "timestamp": TS, "reason": "EVDisconnected"}, "s1")
    harness.link.kick()
    await csms.wait_for(lambda: csms.of("StopTransaction"))

    assert csms.of("StartTransaction")[0]["meter_start"] == 1234567
    meter = csms.of("MeterValues")[0]
    assert meter["transaction_id"] == 1
    assert meter["meter_value"][0]["sampled_value"][0]["value"] == "1234795"
    stop = csms.of("StopTransaction")[0]
    assert (stop["transaction_id"], stop["meter_stop"], stop["reason"]) == (1, 1251817, "EVDisconnected")
    await csms.wait_for(lambda: len(outbox) == 0)  # the reply to the stop
    assert [m.action for m in harness.acks] == ["StartTransaction", "MeterValues", "StopTransaction"]


async def test_remote_commands_rejected(harness: Harness) -> None:
    cp = harness.csms.cp
    assert (await cp.call(call.RemoteStartTransaction(id_tag="x"))).status == "Rejected"
    assert (await cp.call(call.RemoteStopTransaction(transaction_id=1))).status == "Rejected"
    assert (await cp.call(call.ChangeAvailability(connector_id=1, type="Inoperative"))).status == "Rejected"
    assert (await cp.call(call.UnlockConnector(connector_id=1))).status == "NotSupported"
    profile = {
        "charging_profile_id": 1,
        "stack_level": 0,
        "charging_profile_purpose": "TxDefaultProfile",
        "charging_profile_kind": "Absolute",
        "charging_schedule": {"charging_rate_unit": "A", "charging_schedule_period": [{"start_period": 0, "limit": 6}]},
    }
    result = await cp.call(call.SetChargingProfile(connector_id=1, cs_charging_profiles=profile))
    assert result.status == "Rejected"
    assert (await cp.call(call.DataTransfer(vendor_id="sigenergy"))).status == "UnknownVendorId"


async def test_remote_start_accepted_while_a_start_waits() -> None:
    # CircleLink starts the transaction itself: RemoteStartTransaction with its own idTag.
    csms = Csms()
    csms.remote_start_tag = None
    url = await csms.start()
    waiting = {"value": False}
    started: list[str] = []
    async with aiohttp.ClientSession() as session:
        link = OcppLink(
            session,
            url,
            "CP-TEST",
            BOOT,
            Outbox(),
            get_status=lambda: "Available",
            get_meter_sample=lambda: None,
            on_change=lambda: None,
            on_ack=lambda message, result: None,
            on_set_aside=lambda message: None,
            can_remote_start=lambda: waiting["value"],
            on_remote_start=started.append,
            response_timeout=2,
        )
        link.start()
        try:
            await csms.wait_for(lambda: link.connected)
            assert await csms.cp.remote_start("EARLY") == "Rejected"  # nothing waits to start
            waiting["value"] = True
            assert await csms.cp.remote_start("OTHER", connector_id=2) == "Rejected"  # one connector only
            assert await csms.cp.remote_start("CL-TAG") == "Accepted"
            await csms.wait_for(lambda: started)
            assert started == ["CL-TAG"]
        finally:
            await link.stop()
    await csms.stop()


async def test_configuration(harness: Harness) -> None:
    cp, link = harness.csms.cp, harness.link
    result = await cp.call(call.GetConfiguration(key=["MeterValueSampleInterval", "Nope"]))
    assert result.configuration_key == [{"key": "MeterValueSampleInterval", "readonly": False, "value": "60"}]
    assert result.unknown_key == ["Nope"]
    assert (await cp.call(call.ChangeConfiguration(key="MeterValueSampleInterval", value="30"))).status == "Accepted"
    assert link.config["MeterValueSampleInterval"] == 30
    assert (await cp.call(call.ChangeConfiguration(key="NumberOfConnectors", value="2"))).status == "Rejected"
    assert (await cp.call(call.ChangeConfiguration(key="Foo", value="1"))).status == "NotSupported"


async def test_trigger_status_notification(harness: Harness) -> None:
    csms = harness.csms
    await csms.wait_for(lambda: len(csms.of("StatusNotification")) == 1)
    harness.status["value"] = "Charging"
    result = await csms.cp.call(call.TriggerMessage(requested_message="StatusNotification"))
    assert result.status == "Accepted"
    await csms.wait_for(lambda: len(csms.of("StatusNotification")) == 2)
    assert csms.of("StatusNotification")[1]["status"] == "Charging"


async def test_call_errors_set_aside_after_five_attempts(harness: Harness) -> None:
    outbox, csms = harness.outbox, harness.csms
    csms.fail["StartTransaction"] = 5
    outbox.put("StartTransaction", start_payload(), "s1")
    outbox.put("StopTransaction", {"meter_stop": 1234795, "timestamp": TS}, "s1")
    outbox.put("StartTransaction", start_payload(1234795), "s2")
    harness.link.kick()
    await csms.wait_for(lambda: csms.of("StartTransaction"))

    assert [m.session_ref for m in outbox.set_aside] == ["s1", "s1"]
    assert [p["meter_start"] for p in csms.of("StartTransaction")] == [1234795]
    assert not csms.of("StopTransaction")
    assert harness.set_aside


async def test_reconnects_and_boots_again_after_drop(harness: Harness) -> None:
    csms, link = harness.csms, harness.link
    await csms.drop()
    await csms.wait_for(lambda: csms.connections == 2 and link.connected)
    assert len(csms.of("BootNotification")) == 2


async def test_charger_id_never_in_logs_or_errors(harness: Harness, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")
    await harness.csms.cp.call(call.GetConfiguration())
    await harness.csms.drop()
    await harness.csms.wait_for(lambda: harness.csms.connections == 2 and harness.link.connected)
    # The test backend logs through "ocpp" and "aiohttp.access"; the bridge through its own logger.
    bridge_lines = [r.getMessage() for r in caplog.records if r.name.startswith("custom_components.ocpp_bridge")]
    assert bridge_lines
    assert not [line for line in bridge_lines if "CP-TEST" in line]
    assert harness.link.redact("failed for ws://x/CP-TEST") == "failed for ws://x/**REDACTED**"


async def test_queued_while_offline_then_delivered(harness: Harness) -> None:
    csms, link, outbox = harness.csms, harness.link, harness.outbox
    csms.fail["StartTransaction"] = 2  # backend hiccups, then recovers
    outbox.put("StartTransaction", start_payload(), "s1")
    link.kick()
    await csms.wait_for(lambda: csms.of("StartTransaction"))
    await csms.wait_for(lambda: outbox.transaction_id("s1") == 1)
    assert outbox.set_aside == []


async def test_quick_status_changes_stay_in_order(harness: Harness) -> None:
    wanted = ["Preparing", "Charging", "Finishing", "Available"] * 5
    before = len(harness.csms.of("StatusNotification"))
    await asyncio.gather(*(harness.link.send_status(status) for status in wanted))
    assert [p["status"] for p in harness.csms.of("StatusNotification")][before:] == wanted


def bare_link(session: aiohttp.ClientSession, url: str, outbox: Outbox, **kwargs: Any) -> OcppLink:
    return OcppLink(
        session,
        url,
        "CP-TEST",
        BOOT,
        outbox,
        get_status=lambda: "Available",
        get_meter_sample=lambda: None,
        on_change=lambda: None,
        on_ack=lambda message, result: None,
        on_set_aside=lambda message: None,
        retry_interval=0.02,
        backoff_min=0.05,
        backoff_max=0.2,
        **kwargs,
    )


async def test_stop_during_boot_leaves_no_task() -> None:
    csms = Csms()
    csms.boot_delay = 1
    url = await csms.start()
    async with aiohttp.ClientSession() as session:
        link = bare_link(session, url, Outbox(), response_timeout=5)
        link.start()
        await csms.wait_for(lambda: csms.of("BootNotification"))
        await link.stop()
        lingering = [t for t in asyncio.all_tasks() if "ChargePoint.call" in repr(t.get_coro()) and not t.done()]
        assert lingering == []
    await csms.stop()


async def test_pending_boot_accepted_through_triggered_boot() -> None:
    # CircleLink answers the first boot with Pending, then sends
    # TriggerMessage(BootNotification) and accepts that one.
    csms = Csms()
    csms.boot_replies = [("Pending", 30)]
    url = await csms.start()
    async with aiohttp.ClientSession() as session:
        link = bare_link(session, url, Outbox())
        link.start()
        await csms.wait_for(lambda: csms.of("BootNotification"))
        result = await csms.cp.call(call.TriggerMessage(requested_message="BootNotification"))
        assert result.status == "Accepted"
        await csms.wait_for(lambda: link.connected, timeout=2)  # well before the 30 s Pending interval
        assert len(csms.of("BootNotification")) == 2  # the first and the triggered one, no third
        assert link.config["HeartbeatInterval"] == 300  # from the Accepted reply, not Pending's retry interval
        await link.stop()
    await csms.stop()


async def test_timeouts_and_frames_never_log_secrets(caplog: pytest.LogCaptureFixture) -> None:
    # The idTag (here a secret too) and Charger ID stay out of every log line.
    caplog.set_level("DEBUG")
    csms = Csms()
    csms.start_delay = 0.5
    url = await csms.start()
    outbox = Outbox()
    async with aiohttp.ClientSession() as session:
        link = bare_link(session, url, outbox, response_timeout=0.2, secrets=("SECRET-TAG",))
        link.start()
        await csms.wait_for(lambda: link.connected)
        outbox.put("StartTransaction", {**start_payload(), "id_tag": "SECRET-TAG"}, "s1")
        link.kick()
        await csms.wait_for(lambda: outbox.transaction_id("s1") is not None, timeout=10)
        await link.stop()
    await csms.stop()
    lines = [r.getMessage() for r in caplog.records if r.name.startswith("custom_components.ocpp_bridge")]
    assert any("not accepted" in line for line in lines)  # the timeout warning was logged
    assert any("StartTransaction" in line for line in lines)  # frames were logged
    assert not [line for line in lines if "SECRET-TAG" in line or "CP-TEST" in line]
