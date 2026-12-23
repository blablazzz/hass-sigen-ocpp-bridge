"""OCPP 1.6J charge-point side of the bridge, over an aiohttp WebSocket.

No Home Assistant imports. Commands from the backend are answered here and
never reach the charger.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
import logging
from typing import Any

import aiohttp
from ocpp.exceptions import OCPPError
from ocpp.routing import after, on
from ocpp.v16 import ChargePoint, call, call_result
from ocpp.v16.enums import (
    Action,
    AvailabilityStatus,
    ChargePointErrorCode,
    ChargingProfileStatus,
    ClearChargingProfileStatus,
    ConfigurationStatus,
    DataTransferStatus,
    MessageTrigger,
    RegistrationStatus,
    RemoteStartStopStatus,
    ResetStatus,
    TriggerMessageStatus,
    UnlockStatus,
)

from .outbox import START, Outbox, QueuedMessage

_LOGGER = logging.getLogger(__name__)
# The ocpp library logs every frame here; a filter redacts the secrets.
_FRAMES_LOGGER = logging.getLogger(f"{__name__}.frames")
REDACTED = "**REDACTED**"

SUBPROTOCOL = "ocpp1.6"
DEFAULT_CONFIG = {"HeartbeatInterval": 300, "MeterValueSampleInterval": 60}
WRITABLE_KEYS = frozenset(DEFAULT_CONFIG)


class _RedactFilter(logging.Filter):
    def __init__(self, secrets: tuple[str, ...]) -> None:
        super().__init__()
        self._secrets = secrets

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        for secret in self._secrets:
            message = message.replace(secret, REDACTED)
        record.msg, record.args = message, None
        return True


class ConnectionClosed(Exception):
    """The WebSocket went away."""


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class _Connection:
    """The send/recv interface the ocpp library expects, over aiohttp."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        self._ws = ws

    async def send(self, message: str) -> None:
        await self._ws.send_str(message)

    async def recv(self) -> str:
        msg = await self._ws.receive()
        if msg.type is aiohttp.WSMsgType.TEXT:
            return msg.data
        raise ConnectionClosed(f"websocket {msg.type.name.lower()}")


class _ChargePoint(ChargePoint):
    def __init__(self, link: OcppLink, connection: _Connection, response_timeout: float) -> None:
        # The library only uses the id in its log lines; the real Charger ID
        # is the only credential, so it never goes there.
        super().__init__("bridge", connection, response_timeout=response_timeout, logger=_FRAMES_LOGGER)
        self._link = link
        # The library validates before it queues a call, so two quick status
        # changes could swap places. This keeps them in order.
        self.status_lock = asyncio.Lock()

    @on(Action.get_configuration)
    def on_get_configuration(self, key: list[str] | None = None, **_: Any) -> call_result.GetConfiguration:
        known = self._link.configuration_keys()
        wanted = key or list(known)
        return call_result.GetConfiguration(
            configuration_key=[known[k] for k in wanted if k in known],
            unknown_key=[k for k in wanted if k not in known] or None,
        )

    @on(Action.change_configuration)
    def on_change_configuration(self, key: str, value: str, **_: Any) -> call_result.ChangeConfiguration:
        if key not in WRITABLE_KEYS:
            status = ConfigurationStatus.rejected if key in self._link.configuration_keys() else ConfigurationStatus.not_supported
            return call_result.ChangeConfiguration(status=status)
        try:
            seconds = int(value)
        except ValueError:
            return call_result.ChangeConfiguration(status=ConfigurationStatus.rejected)
        if seconds <= 0:
            return call_result.ChangeConfiguration(status=ConfigurationStatus.rejected)
        self._link.config[key] = seconds
        self._link.notify()
        return call_result.ChangeConfiguration(status=ConfigurationStatus.accepted)

    @on(Action.trigger_message)
    def on_trigger_message(self, requested_message: str, **_: Any) -> call_result.TriggerMessage:
        supported = {
            MessageTrigger.boot_notification,
            MessageTrigger.heartbeat,
            MessageTrigger.status_notification,
            MessageTrigger.meter_values,
        }
        status = TriggerMessageStatus.accepted if requested_message in supported else TriggerMessageStatus.not_implemented
        return call_result.TriggerMessage(status=status)

    @after(Action.trigger_message)
    async def after_trigger_message(self, requested_message: str, **_: Any) -> None:
        self._link.spawn(self._link.send_triggered(self, requested_message))

    @on(Action.reset)
    def on_reset(self, **_: Any) -> call_result.Reset:
        return call_result.Reset(status=ResetStatus.accepted)

    @after(Action.reset)
    async def after_reset(self, **_: Any) -> None:
        # Only the bridge "reboots": it reconnects and boots again.
        self._link.spawn(self._link.drop_connection())

    @on(Action.remote_start_transaction)
    def on_remote_start(
        self, id_tag: str, connector_id: int | None = None, **_: Any
    ) -> call_result.RemoteStartTransaction:
        # Accepted only while a plugged-in session waits for its start.
        accepted = connector_id in (None, 1) and self._link.can_remote_start()
        status = RemoteStartStopStatus.accepted if accepted else RemoteStartStopStatus.rejected
        return call_result.RemoteStartTransaction(status=status)

    @after(Action.remote_start_transaction)
    def after_remote_start(self, id_tag: str, connector_id: int | None = None, **_: Any) -> None:
        # After the reply, so StartTransaction follows it as on a real charger.
        if connector_id in (None, 1) and self._link.can_remote_start():
            self._link.on_remote_start(id_tag)

    @on(Action.remote_stop_transaction)
    def on_remote_stop(self, **_: Any) -> call_result.RemoteStopTransaction:
        return call_result.RemoteStopTransaction(status=RemoteStartStopStatus.rejected)

    @on(Action.change_availability)
    def on_change_availability(self, **_: Any) -> call_result.ChangeAvailability:
        return call_result.ChangeAvailability(status=AvailabilityStatus.rejected)

    @on(Action.set_charging_profile)
    def on_set_charging_profile(self, **_: Any) -> call_result.SetChargingProfile:
        return call_result.SetChargingProfile(status=ChargingProfileStatus.rejected)

    @on(Action.clear_charging_profile)
    def on_clear_charging_profile(self, **_: Any) -> call_result.ClearChargingProfile:
        return call_result.ClearChargingProfile(status=ClearChargingProfileStatus.unknown)

    @on(Action.unlock_connector)
    def on_unlock_connector(self, **_: Any) -> call_result.UnlockConnector:
        return call_result.UnlockConnector(status=UnlockStatus.not_supported)

    @on(Action.data_transfer)
    def on_data_transfer(self, **_: Any) -> call_result.DataTransfer:
        return call_result.DataTransfer(status=DataTransferStatus.unknown_vendor_id)


class OcppLink:
    """Keeps one connection to the backend and drains the outbox through it."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        url: str,
        charge_point_id: str,
        boot: dict[str, Any],
        outbox: Outbox,
        *,
        get_status: Callable[[], str | None],
        get_meter_sample: Callable[[], tuple[str, dict[str, Any]] | None],
        on_change: Callable[[], None],
        on_ack: Callable[[QueuedMessage, Any], None],
        on_set_aside: Callable[[QueuedMessage], None],
        can_remote_start: Callable[[], bool] = lambda: False,
        on_remote_start: Callable[[str], None] = lambda id_tag: None,
        config: dict[str, int] | None = None,
        secrets: tuple[str | None, ...] = (),
        response_timeout: float = 30,
        retry_interval: float = 10,
        backoff_min: float = 5,
        backoff_max: float = 300,
    ) -> None:
        self._session = session
        self._url = url.rstrip("/") + "/" + charge_point_id
        self.charge_point_id = charge_point_id
        # Longest first, so a secret containing another is redacted whole.
        self._secrets = tuple(sorted({v for v in (charge_point_id, *secrets) if v}, key=len, reverse=True))
        self._log_filter = _RedactFilter(self._secrets)
        self._boot = boot
        self._outbox = outbox
        self._get_status = get_status
        self._get_meter_sample = get_meter_sample
        self._on_change = on_change
        self._on_ack = on_ack
        self._on_set_aside = on_set_aside
        self.can_remote_start = can_remote_start
        self.on_remote_start = on_remote_start
        self.config: dict[str, int] = {**DEFAULT_CONFIG, **(config or {})}
        self._response_timeout = response_timeout
        self._retry_interval = retry_interval
        self._backoff_min = backoff_min
        self._backoff_max = backoff_max
        self.connected = False
        self.last_error: str | None = None
        self.offline_since: datetime | None = datetime.now(UTC)
        self._cp: _ChargePoint | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._wake = asyncio.Event()
        self._boot_accepted = asyncio.Event()
        self._was_accepted = False
        self._task: asyncio.Task | None = None
        self._side_tasks: set[asyncio.Task] = set()

    # Lifecycle

    def start(self) -> None:
        _FRAMES_LOGGER.addFilter(self._log_filter)
        if not self.connected:
            self.offline_since = datetime.now(UTC)  # a restart begins its own offline count
        self._task = asyncio.get_running_loop().create_task(self._run(), name="ocpp_bridge link")

    async def stop(self) -> None:
        tasks = [t for t in (self._task, *self._side_tasks) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._task = None
        self._cp = None
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        _FRAMES_LOGGER.removeFilter(self._log_filter)
        self._set_connected(False)

    def kick(self) -> None:
        """New messages are in the outbox."""
        self._wake.set()

    def redact(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, REDACTED)
        return text

    def notify(self) -> None:
        self._on_change()

    def spawn(self, coro: Any) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._side_tasks.add(task)
        task.add_done_callback(self._side_tasks.discard)

    async def drop_connection(self) -> None:
        if self._ws is not None:
            await self._ws.close()

    def configuration_keys(self) -> dict[str, dict[str, Any]]:
        def entry(key: str, value: Any, readonly: bool) -> dict[str, Any]:
            return {"key": key, "readonly": readonly, "value": str(value)}

        return {
            "HeartbeatInterval": entry("HeartbeatInterval", self.config["HeartbeatInterval"], False),
            "MeterValueSampleInterval": entry("MeterValueSampleInterval", self.config["MeterValueSampleInterval"], False),
            "MeterValuesSampledData": entry("MeterValuesSampledData", "Energy.Active.Import.Register,Power.Active.Import", True),
            "NumberOfConnectors": entry("NumberOfConnectors", 1, True),
            "TransactionMessageAttempts": entry("TransactionMessageAttempts", 5, True),
            "TransactionMessageRetryInterval": entry("TransactionMessageRetryInterval", int(self._retry_interval), True),
            "StopTransactionOnEVSideDisconnect": entry("StopTransactionOnEVSideDisconnect", "true", True),
        }

    # Messages outside the outbox (not transaction-related, so not queued)

    async def send_status(self, status: str) -> None:
        cp = self._cp
        if not self.connected or cp is None:
            return  # sent again after the next BootNotification
        try:
            async with cp.status_lock:
                await cp.call(
                    call.StatusNotification(
                        connector_id=1,
                        error_code=ChargePointErrorCode.no_error,
                        status=status,
                        timestamp=utc_now(),
                    )
                )
        except (TimeoutError, OCPPError, ConnectionError, aiohttp.ClientError) as err:
            _LOGGER.debug("StatusNotification not delivered: %s", self.redact(str(err)))

    async def send_triggered(self, cp: _ChargePoint, requested: str) -> None:
        # The connection that was asked, even before boot is accepted:
        # CircleLink answers the first boot Pending, then triggers another.
        try:
            if requested == MessageTrigger.boot_notification:
                self._boot_result(await cp.call(call.BootNotification(**self._boot)))
            elif requested == MessageTrigger.heartbeat:
                await cp.call(call.Heartbeat())
            elif requested == MessageTrigger.status_notification:
                if status := self._get_status():
                    await self.send_status(status)
            elif requested == MessageTrigger.meter_values:
                sample = self._get_meter_sample()
                if sample is not None:
                    session_ref, payload = sample
                    transaction_id = self._outbox.transaction_id(session_ref)
                    if transaction_id is not None:
                        payload = {**payload, "transaction_id": transaction_id}
                    await cp.call(call.MeterValues(**payload))
        except (TimeoutError, OCPPError, ConnectionError, aiohttp.ClientError) as err:
            _LOGGER.debug("Triggered %s not delivered: %s", requested, self.redact(str(err)))

    # Connection loop

    def _set_connected(self, connected: bool) -> None:
        if connected == self.connected:
            return
        self.connected = connected
        if connected:
            self.offline_since = None
            self.last_error = None
        elif self.offline_since is None:
            self.offline_since = datetime.now(UTC)
        self._on_change()

    async def _run(self) -> None:
        backoff = self._backoff_min
        while True:
            self._was_accepted = False
            try:
                await self._connect_once()
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - any failure means "reconnect later"
                self.last_error = self.redact(f"{type(err).__name__}: {err}")
                _LOGGER.debug("OCPP connection failed: %s", self.last_error)
            if self._was_accepted:
                backoff = self._backoff_min
            self._cp = None
            self._set_connected(False)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, self._backoff_max)

    async def _connect_once(self) -> None:
        async with self._session.ws_connect(self._url, protocols=(SUBPROTOCOL,), autoping=True) as ws:
            self._ws = ws
            cp = _ChargePoint(self, _Connection(ws), self._response_timeout)
            reader = asyncio.create_task(cp.start())
            workers: list[asyncio.Task] = []
            try:
                await self._boot_until_accepted(cp, reader)
                self._was_accepted = True
                self._cp = cp
                self._set_connected(True)
                if status := self._get_status():
                    await self.send_status(status)
                workers = [asyncio.create_task(self._heartbeat(cp)), asyncio.create_task(self._drain(cp))]
                done, _ = await asyncio.wait([reader, *workers], return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()  # re-raise why the connection ended
            finally:
                for task in (reader, *workers):
                    task.cancel()
                await asyncio.gather(reader, *workers, return_exceptions=True)
                self._ws = None

    def _boot_result(self, result: Any) -> bool:
        """Apply a BootNotification reply. True if it was accepted."""
        if result is None or result.status != RegistrationStatus.accepted:
            return False  # a Pending reply's interval is a retry delay, not the heartbeat
        if result.interval and result.interval > 0:
            self.config["HeartbeatInterval"] = result.interval
        self._boot_accepted.set()
        return True

    async def _boot_until_accepted(self, cp: _ChargePoint, reader: asyncio.Task) -> None:
        self._boot_accepted.clear()
        while True:
            boot = asyncio.create_task(cp.call(call.BootNotification(**self._boot), suppress=False))
            try:
                await asyncio.wait([boot, reader], return_when=asyncio.FIRST_COMPLETED)
            finally:
                if not boot.done():
                    boot.cancel()
                    await asyncio.gather(boot, return_exceptions=True)
            if reader.done():
                reader.result()
                raise ConnectionClosed("closed during boot")
            result = boot.result()
            if self._boot_result(result):
                return
            # Pending or Rejected: try again after the interval the backend asked
            # for, unless a boot it triggers in the meantime is accepted.
            try:
                await asyncio.wait_for(self._boot_accepted.wait(), result.interval or 60)
                return
            except TimeoutError:
                pass

    async def _heartbeat(self, cp: _ChargePoint) -> None:
        while True:
            await asyncio.sleep(self.config["HeartbeatInterval"])
            await cp.call(call.Heartbeat())  # a timeout here ends the connection

    async def _drain(self, cp: _ChargePoint) -> None:
        while True:
            message = self._outbox.peek()
            if message is None:
                self._wake.clear()
                await self._wake.wait()
                continue
            payload = self._outbox.resolve(message)
            if payload is None:
                # Its StartTransaction never got a transactionId.
                self._outbox.set_aside_session(message.session_ref)
                self._on_set_aside(message)
                continue
            try:
                result = await cp.call(
                    getattr(call, message.action)(**payload), suppress=False, unique_id=message.id
                )
            except (TimeoutError, OCPPError) as err:
                _LOGGER.warning(
                    "%s not accepted (attempt %s): %s",
                    message.action,
                    message.attempts + 1,
                    self.redact(f"{type(err).__name__}: {err}"),
                )
                if self._outbox.fail(message):
                    self._on_set_aside(message)
                else:
                    self._on_change()
                await asyncio.sleep(self._retry_interval)
                continue
            transaction_id = getattr(result, "transaction_id", None) if message.action == START else None
            self._outbox.ack(message, transaction_id)
            self._on_ack(message, result)
