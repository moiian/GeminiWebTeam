import argparse
import asyncio
from contextlib import contextmanager, closing
import json
import logging
from logging.handlers import RotatingFileHandler
import signal

import yaml
from .adapters.gemini_web import GeminiWeb
from .cdp_pool import Pool
from .config import load, prepare
from .dispatcher import Dispatcher
from .store import Store, MANUAL, DEAD, SENT, PENDING
from .watcher import Watcher


def show(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


@contextmanager
def exclusive(cfg):
    import msvcrt
    lock = cfg.db_path.with_suffix(".lock")
    with lock.open("a+b") as f:
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise SystemExit("此数据库已有运行中的 mesh")
        yield


async def daemon(store, pool):
    cfg = store.cfg
    stop, wake = asyncio.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()
    old = {sig: signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
           for sig in (signal.SIGINT, signal.SIGTERM)}
    tasks = []
    try:
        store.recover_on_startup()
        print("正在监听", cfg.bus_dir / "outbox", flush=True)
        tasks = [asyncio.create_task(coro) for coro in
                 (Watcher(store, wake).run(), Dispatcher(store, GeminiWeb(pool), wake).run(), stop.wait())]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for sig, handler in old.items():
            signal.signal(sig, handler)


async def online(cfg, cmd, store=None):
    async with Pool(cfg) as pool:
        if cmd == "run":
            await daemon(store, pool)
        elif cmd == "discover":
            sessions = await pool.discover_sessions()
            show(dict(sessions=sessions, errors=pool.errors))
        else:
            web = GeminiWeb(pool)
            for agent in cfg.agents:
                status, page, _ = await web.checked(agent)
                hits = {}
                if page and pool.identify(page) == cfg.agents[agent]["conversation_id"]:
                    for key, selectors in cfg.selectors.items():
                        if key.endswith("_selectors"):
                            hits[key] = {}
                            for selector in selectors:
                                try:
                                    async with asyncio.timeout(3):
                                        nodes = await page.locator(selector).all()
                                        hits[key][selector] = sum([await n.is_visible() for n in nodes])
                                except Exception as e:
                                    hits[key][selector] = type(e).__name__
                show(dict(agent=agent, status=status.name, visible=hits, errors=pool.errors))


def main():
    parser = argparse.ArgumentParser(prog="mesh")
    parser.add_argument("--config", default="config/mesh.yaml")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("ui", "run", "discover", "doctor", "status", "queue", "requeue", "mark-delivered"):
        command = sub.add_parser(name)
        if name in ("requeue", "mark-delivered"):
            command.add_argument("id")
    args = parser.parse_args()
    try:
        cfg = load(args.config)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, yaml.YAMLError) as exc:
        parser.error(f"请检查配置 {exc}")
    cmd = args.cmd
    if cmd in ("discover", "doctor"):
        asyncio.run(online(cfg, cmd))
        return
    s = Store(cfg)
    with closing(s.db):
        if cmd in ("run", "ui"):
            if cmd == "run" and any(a["conversation_id"].startswith("REPLACE_WITH") for a in cfg.agents.values()):
                parser.error("请先运行 mesh discover 并填写所有 conversation_id")
            with exclusive(cfg):
                prepare(cfg)
                cfg.log_path.parent.mkdir(parents=True, exist_ok=True)
                logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    handlers=[RotatingFileHandler(cfg.log_path, maxBytes=cfg.log_max_bytes,
                        backupCount=cfg.log_backup_count, encoding="utf8")])
                if cmd == "ui":
                    from .web.api import serve
                    serve(s)
                else:
                    asyncio.run(online(cfg, cmd, s))
        elif cmd == "status":
            show(dict(s.db.execute("SELECT status,count(*) FROM messages GROUP BY status")))
        elif cmd == "queue":
            show([dict(row) for row in s.db.execute("""SELECT message_id,to_agent,conversation_id,status,
                attempt_count,next_retry_at,last_error,file_path FROM messages
                WHERE status NOT IN ('DELIVERED_TO_WEB','DELIVERED_TO_UI','REPLIED','CLEARED') ORDER BY rowid""")])
        else:
            target = SENT if cmd == "mark-delivered" else "QUEUED"
            row = s.get(args.id)
            if not row or row["status"] not in (MANUAL, DEAD, *PENDING):
                parser.error("消息不存在或状态不允许修改")
            if target == "QUEUED" and (row["hop_count"] > row["max_hops"] or
                    row["last_error"] in ("未知 reply_to", "回复任务或发件人不匹配") or
                    row["to_agent"] not in cfg.agents or (row["from_agent"] != "PRODUCER" and row["from_agent"] not in cfg.agents)):
                parser.error("请修正消息后使用新 ID")
            if not s.change(args.id, (row["status"],), target, "人工操作"):
                parser.error("状态已变化，请重新查看队列")
            prepare(cfg)
            (cfg.bus_dir / "outbox" / ".wake").touch()
            print(args.id, target)


if __name__ == "__main__":
    main()
