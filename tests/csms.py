"""A small local OCPP 1.6J central system for tests. Never CircleLink."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from aiohttp import WSMsgType, web
from ocpp.exceptions import InternalError
from ocpp.routing import after, on
from ocpp.v16 import ChargePoint, call, call_result
from ocpp.v16.enums import Action


# Like the 20-character hex idTag CircleLink sent in its RemoteStartTransaction.
REMOTE_TAG = "a1b2c3d4e5f60718293a"


class _Closed(Exception):
    pass


class _ServerConnection:
    def __init__(self, ws: web.WebSocketResponse) -> None:
        self._ws = ws

    async def send(self, message: str) -> None:
        await self._ws.send_str(message)

    async def recv(self) -> str:
        msg = await self._ws.receive()
        if msg.type is WSMsgType.TEXT:
            return msg.data
        raise _Closed


def _now() -> str:
    return datetime.now(UTC).isoformat()


class CentralChargePoint(ChargePoint):
    def __init__(self, cp_id: str, connection: _ServerConnection, csms: Csms) -> None:
        super().__init__(cp_id, connection, response_timeout=5)
        self.csms = csms

    @on(Action.boot_notification)
    async def on_boot(self, **payload: Any) -> call_result.BootNotification:
        self.csms.record("BootNotification", payload)
        await asyncio.sleep(self.csms.boot_delay)
        if self.csms.boot_replies:
            status, interval = self.csms.boot_replies.pop(0)
        else:
            status, interval = self.csms.boot_status, self.csms.heartbeat_interval
        return call_result.BootNotification(current_time=_now(), interval=interval, status=status)

    @on(Action.heartbeat)
    def on_heartbeat(self, **payload: Any) -> call_result.Heartbeat:
        self.csms.record("Heartbeat", payload)
        return call_result.Heartbeat(current_time=_now())

    @on(Action.status_notification)
    def on_status(self, **payload: Any) -> call_result.StatusNotification:
        self.csms.record("StatusNotification", payload)
        return call_result.StatusNotification()

    @after(Action.status_notification)
    def after_status(self, status: str, **_: Any) -> None:
        # CircleLink answers a Preparing connector with a remote start of its own.
        if status == "Preparing" and self.csms.remote_start_tag:
            self.csms.spawn(self.remote_start(self.csms.remote_start_tag))

    async def remote_start(self, id_tag: str, connector_id: int = 1) -> str:
        try:
            result = await self.call(call.RemoteStartTransaction(id_tag=id_tag, connector_id=connector_id))
        except ConnectionError:
            return "Disconnected"  # the test ended meanwhile
        self.csms.remote_start_results.append(result.status)
        return result.status

    @on(Action.start_transaction)
    async def on_start(self, **payload: Any) -> call_result.StartTransaction:
        self.csms.maybe_fail("StartTransaction")
        self.csms.record("StartTransaction", payload)
        await asyncio.sleep(self.csms.start_delay)
        self.csms.last_tx += 1
        return call_result.StartTransaction(
            transaction_id=self.csms.last_tx, id_tag_info={"status": self.csms.id_tag_status}
        )

    @on(Action.meter_values)
    def on_meter_values(self, **payload: Any) -> call_result.MeterValues:
        self.csms.maybe_fail("MeterValues")
        self.csms.record("MeterValues", payload)
        return call_result.MeterValues()

    @on(Action.stop_transaction)
    def on_stop(self, **payload: Any) -> call_result.StopTransaction:
        self.csms.maybe_fail("StopTransaction")
        self.csms.record("StopTransaction", payload)
        return call_result.StopTransaction()


class Csms:
    def __init__(self) -> None:
        self.messages: list[tuple[str, dict[str, Any]]] = []
        self.cp: CentralChargePoint | None = None
        self.path_id: str | None = None
        self.protocol: str | None = None
        self.connections = 0
        self.fail: dict[str, int] = {}
        self.heartbeat_interval = 300
        self.boot_delay = 0.0
        self.start_delay = 0.0
        self.boot_status = "Accepted"
        self.boot_replies: list[tuple[str, int]] = []  # (status, interval) for the next boots, then boot_status
        self.id_tag_status = "Accepted"
        self.remote_start_tag: str | None = REMOTE_TAG  # None: no remote start after Preparing
        self.remote_start_results: list[str] = []
        self._tasks: set[asyncio.Task] = set()
        self.last_tx = 0
        self._ws: web.WebSocketResponse | None = None
        self._runner: web.AppRunner | None = None

    async def start(self) -> str:
        app = web.Application()
        app.router.add_get("/{cp_id}", self._handle)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # noqa: SLF001
        return f"ws://127.0.0.1:{port}"

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._runner is not None:
            await self._runner.cleanup()

    async def _handle(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(protocols=("ocpp1.6",))
        await ws.prepare(request)
        self._ws = ws
        self.path_id = request.match_info["cp_id"]
        self.protocol = ws.ws_protocol
        self.connections += 1
        self.cp = CentralChargePoint(self.path_id, _ServerConnection(ws), self)
        try:
            await self.cp.start()
        except _Closed:
            pass
        finally:
            self.cp = None
        return ws

    async def drop(self) -> None:
        if self._ws is not None:
            await self._ws.close()

    def spawn(self, coro: Any) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def record(self, action: str, payload: dict[str, Any]) -> None:
        self.messages.append((action, payload))

    def maybe_fail(self, action: str) -> None:
        if self.fail.get(action, 0) > 0:
            self.fail[action] -= 1
            raise InternalError(description="test failure")

    def of(self, action: str) -> list[dict[str, Any]]:
        return [p for a, p in self.messages if a == action]

    async def wait_for(self, predicate: Callable[[], bool], timeout: float = 5) -> None:
        async with asyncio.timeout(timeout):
            while not predicate():
                await asyncio.sleep(0.01)
