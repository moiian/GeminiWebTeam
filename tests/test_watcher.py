import asyncio
from conftest import raw
from gemini_mesh.store import Store
from gemini_mesh.watcher import Watcher


async def test_import(cfg):
    s = Store(cfg)
    w = Watcher(s, asyncio.Event())
    p = w.outbox / "m.md"
    p.write_text("---", "utf8")
    task = asyncio.create_task(w.run())
    await asyncio.sleep(.1)
    p.write_text(raw(), "utf8")
    await asyncio.sleep(.25)
    assert p.exists()
    await asyncio.wait_for(w.wake.wait(), 3)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert not p.exists() and w.wake.is_set()
    assert list((cfg.bus_dir / "archive").glob("*/T/m.md"))
    p.write_text("---", "utf8")
    await w.process(p, timeout=0)
    assert (cfg.bus_dir / "deadletter/m.error.txt").exists()
    assert (cfg.bus_dir / "deadletter/m.md").exists()
    s.db.close()
