import asyncio
import logging
import time
from pathlib import Path

from .adapters.base import ReadyStatus as R
from .adapters.gemini_web import Unconfirmed
from .protocol import parse, render
from .store import PENDING, SENT, DEAD, MANUAL


class Dispatcher:
    def __init__(self, store, adapter, wake):
        self.store, self.adapter, self.wake = store, adapter, wake
        self.active = {}
        self.paused = False
        self.reserved = set()

    def payload(self, row):
        cfg = self.store.cfg
        path = Path(row["file_path"])
        m, body = parse(path.read_text("utf-8-sig"), cfg)
        if (m["id"], m["to"], m["from"], m["conversation"]) != (
                row["message_id"], row["to_agent"], row["from_agent"], row["conversation_id"]):
            raise Unconfirmed("归档与数据库不一致")
        m.update(hop_count=row["hop_count"], max_hops=row["max_hops"])
        if row["delivery_mode"] == "reference":
            m["delivery"] = "reference"
        return render(m, body, path, cfg.bus_dir, cfg.reply_hint_template)

    async def send(self, row):
        mid, agent = row["message_id"], row["to_agent"]
        if self.paused or agent in self.reserved:
            return
        if row["hop_count"] > row["max_hops"] or agent not in self.store.cfg.agents:
            self.store.change(mid, PENDING, DEAD, "跳数或目标无效")
            return
        if not self.store.change(mid, PENDING, "DELIVERING"):
            return
        try:
            result = await self.adapter.deliver(agent, self.payload(row))
            detail = result.detail or result.status.value
            if result.ok:
                status = SENT
            elif result.status.name.startswith("BUSY_"):
                status = "DEFERRED_BUSY"
            elif result.status in (R.INSTANCE_OFFLINE, R.SESSION_OFFLINE, R.AUTH_REQUIRED, R.SESSION_UNRESPONSIVE):
                status = "DEFERRED_OFFLINE"
            else:
                status = "FAILED_RETRYABLE"
        except asyncio.CancelledError:
            self.store.change(mid, ("DELIVERING",), MANUAL, "停止时投递未确认")
            raise
        except Unconfirmed as exc:
            status, detail = MANUAL, str(exc)
        except Exception as exc:
            status, detail = "FAILED_RETRYABLE", str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        self.store.change(mid, ("DELIVERING",), status, detail)
        logging.info("%s %s %s", mid, agent, self.store.get(mid)["status"])

    async def run(self):
        try:
            while True:
                self.wake.clear()
                for agent, task in list(self.active.items()):
                    if task.done():
                        del self.active[agent]
                        task.result()
                next_at = None
                for row in ([] if self.paused else self.store.heads()):
                    agent = row["to_agent"]
                    if agent in self.active or agent in self.reserved:
                        continue
                    due = row["next_retry_at"] or 0
                    if due > time.time():
                        next_at = min(next_at or due, due)
                        continue
                    task = asyncio.create_task(self.send(row))
                    self.active[agent] = task
                    task.add_done_callback(lambda _: self.wake.set())
                timeout = None if next_at is None else max(0, next_at - time.time())
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout)
                except TimeoutError:
                    pass
        finally:
            for task in self.active.values():
                task.cancel()
            await asyncio.gather(*self.active.values(), return_exceptions=True)
