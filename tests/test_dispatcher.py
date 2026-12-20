import asyncio
import pytest
from conftest import message, raw
from gemini_mesh.dispatcher import Dispatcher
from gemini_mesh.adapters.base import DeliveryResult, ReadyStatus as R
from gemini_mesh.store import Store, SENT, DEAD


class MockAdapter:
    def __init__(self):
        self.state = R.READY
        self.calls = []
        self.release = asyncio.Event()
        self.release.set()
        self.both = asyncio.Event()
        self.finished = asyncio.Event()

    async def deliver(self, agent, text):
        self.calls.append(agent)
        if len(self.calls) == 2:
            self.both.set()
        await self.release.wait()
        if len(self.calls) == 3:
            self.finished.set()
        if self.state is None:
            raise RuntimeError("error")
        return DeliveryResult(self.state == R.READY, self.state)


def add(s, mid, to="A1", **kw):
    p = s.cfg.bus_dir / (mid+".md")
    p.write_text(raw(mid).replace("to: A1", "to: "+to), "utf8")
    s.enqueue_message(message(mid, to=to, **kw), p)


async def test_parallel_fifo(cfg):
    s, mock = Store(cfg), MockAdapter()
    for mid, agent in [("a","A1"), ("b","A1"), ("c","Z")]:
        add(s, mid, agent)
    mock.release.clear()
    d = Dispatcher(s, mock, asyncio.Event())
    task = asyncio.create_task(d.run())
    try:
        await asyncio.wait_for(mock.both.wait(), 2)
        assert sorted(mock.calls) == ["A1", "Z"]
        assert s.get("b")["status"] == "QUEUED"
        mock.release.set()
        await asyncio.wait_for(mock.finished.wait(), 2)
        assert s.get("b")["status"] == SENT
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        s.db.close()


@pytest.mark.parametrize("state,status", [(R.BUSY_GENERATING,"DEFERRED_BUSY"),
                                           (R.INSTANCE_OFFLINE,"DEFERRED_OFFLINE")])
async def test_retry(cfg, state, status):
    s, mock = Store(cfg), MockAdapter()
    add(s, "a")
    d = Dispatcher(s, mock, asyncio.Event())
    mock.state = state
    await d.send(s.get("a"))
    assert s.get("a")["status"] == status and s.get("a")["next_retry_at"]
    mock.state = R.READY
    await d.send(s.get("a"))
    assert s.get("a")["status"] == SENT
    s.db.close()


async def test_limits(cfg):
    s, mock = Store(cfg), MockAdapter()
    add(s, "a", hop_count=13)
    assert s.get("a")["status"] == DEAD
    add(s, "b")
    mock.state = None
    d = Dispatcher(s, mock, asyncio.Event())
    for i in range(5):
        await d.send(s.get("b"))
    assert s.get("b")["status"] == DEAD
    assert len(mock.calls) == 5
    s.db.close()
