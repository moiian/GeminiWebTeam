import asyncio
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import yaml
from fastapi import HTTPException

from ..adapters.gemini_web import GeminiWeb, R, Unconfirmed
from ..cdp_pool import Pool
from ..config import load, prepare
from ..dispatcher import Dispatcher
from ..watcher import Watcher


@dataclass
class AgentRuntimeStatus:
    state: str = "UNKNOWN"
    endpoint: str | None = None


class Runtime:
    def __init__(self, store, adapter=None, pool=None):
        self.store, self.cfg = store, store.cfg
        self.root = self.cfg.config_path.parent.parent
        self.pool = pool or Pool(self.cfg)
        self.adapter = adapter or GeminiWeb(self.pool)
        self.wake = asyncio.Event()
        self.engine = Dispatcher(store, self, self.wake)
        self.listeners = set()
        self.states, self.connected = {}, {}
        self.generation = 0
        self.failed = False

    def notify(self, kind, value=None):
        for q in self.listeners:
            if q.full():
                q.get_nowait()
            q.put_nowait((kind, value))

    async def stream(self):
        q = asyncio.Queue(64)
        self.listeners.add(q)
        try:
            yield "event: status_update\ndata: null\n\n"
            while True:
                try:
                    kind, value = await asyncio.wait_for(q.get(), 15)
                    yield f"event: {kind}\ndata: {json.dumps(value)}\n\n"
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            self.listeners.discard(q)

    def state(self, key, value):
        item = self.states.setdefault(key, AgentRuntimeStatus())
        item.state = value
        self.notify("status_update", {"agent": key, "state": value})

    async def deliver(self, key, text):
        self.state(key, "DELIVERING")
        try:
            result = await self.adapter.deliver(key, text)
            self.state(key, "ONLINE" if result.ok else result.status.name)
            return result
        except BaseException:
            self.state(key, "ERROR")
            raise

    async def presence(self):
        generation = self.generation
        groups = await self.pool.collect(self.cfg.endpoints)
        if generation != self.generation:
            return
        connected = {key: pages is not None for key, pages in groups.items()}
        changed = connected != self.connected
        self.connected = connected
        for key, agent in self.cfg.agents.items():
            old = self.states.get(key, AgentRuntimeStatus())
            if old.state == "DELIVERING":
                continue
            ep = agent.get("endpoint_id")
            pages = [(k, p) for k, group in groups.items() if not ep or k == ep
                     for p in group or [] if not p.is_closed()]
            matches = [k for k, page in pages if self.pool.identify(page) == agent["conversation_id"]]
            if len(matches) == 1:
                status = old.state if old.state.startswith("BUSY_") or old.state == "READY" else "ONLINE"
                ep = matches[0]
            elif ep and not connected.get(ep):
                status = "INSTANCE_OFFLINE"
            elif any(self.pool.login(p) for _, p in pages):
                status = "AUTH_REQUIRED"
            else:
                status = "SESSION_OFFLINE"
            current = AgentRuntimeStatus(status, ep)
            changed |= old != current
            self.states[key] = current
        if changed:
            self.notify("status_update")

    async def heartbeat(self):
        while True:
            try:
                await self.presence()
            except Exception:
                logging.exception("端点在位检查失败")
            await asyncio.sleep(30)

    def monitor(self, task):
        if not task.cancelled() and task.exception():
            self.failed = self.engine.paused = True
            logging.error("引擎任务退出", exc_info=task.exception())
            self.notify("toast", "引擎异常，请检查日志并重启")

    @asynccontextmanager
    async def lifespan(self, app):
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(self.pool)
            prepare(self.cfg)
            self.store.notify = self.notify
            self.store.recover_on_startup()
            tasks = [asyncio.create_task(coro) for coro in
                     (Watcher(self.store, self.wake).run(), self.engine.run(), self.heartbeat())]
            for task in tasks:
                task.add_done_callback(self.monitor)
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                self.store.notify = lambda *args: None

    def save(self, section, key, value):
        if not re.fullmatch(r"[\w-]{1,80}", key):
            raise HTTPException(422, "ID 只能包含字母、数字、下划线和短横线")
        if key in self.engine.active or key in self.engine.reserved:
            raise HTTPException(409, "角色正在投递，请稍后再保存")
        path = self.cfg.config_path
        original = path.read_bytes()
        data = yaml.safe_load(original)
        if data["agents"] != self.cfg.agents or data["cdp_endpoints"] != self.cfg.endpoints:
            raise HTTPException(409, "配置已在外部修改，请重启后再编辑")
        if value is None:
            del data[section][key]
        else:
            data[section][key] = value
        with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as f:
            tmp = Path(f.name)
            f.write(yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode())
        try:
            fresh = load(tmp)
            # The running watcher owns the effective bus until restart.
            fresh.bus_dir = self.cfg.bus_dir
            tmp.replace(path)
            try:
                prepare(fresh)
            except OSError:
                tmp.write_bytes(original)
                tmp.replace(path)
                raise
        except (ValueError, TypeError, KeyError) as exc:
            raise HTTPException(422, f"检查端口、角色 ID 或重复会话绑定（{exc}）") from exc
        finally:
            tmp.unlink(missing_ok=True)
        self.cfg.agents, self.cfg.endpoints = fresh.agents, fresh.endpoints
        self.cfg.reply_hint_template = fresh.reply_hint_template
        self.generation += 1
        if section == "agents":
            self.states.pop(key, None)
        self.notify("status_update")
        self.wake.set()

    def template(self, key):
        a = self.cfg.agents[key]
        if a.get("prompt"):
            return a["prompt"]
        name = a.get("prompt_template") or ("brain_z.md" if key == "Z" else "advisor.md")
        base = (self.root / "prompts").resolve()
        file = (base / name.removeprefix("prompts/")).resolve()
        if not file.is_relative_to(base) or file.suffix != ".md" or not file.is_file():
            raise HTTPException(422, "找不到 prompts 内的身份词模板")
        return file.read_text("utf-8-sig")

    def render(self, key):
        a = self.cfg.agents[key]
        peers = "、".join(f"{k}（{p['name']} · {p['role']}）"
                         for k, p in self.cfg.agents.items() if k != key) or "暂无搭档"
        fields = dict(agent_id=key, agent_name=a["name"], agent_role=a["role"],
                      outbox_dir=str(self.cfg.bus_dir / "outbox"),
                      roster_path=str(self.cfg.bus_dir / "roster.json"), peers_summary=peers)
        return re.sub(r"{{(\w+)}}", lambda m: fields.get(m[1], m[0]), self.template(key))

    @contextmanager
    def reserve(self, key):
        if key not in self.cfg.agents:
            raise HTTPException(404, "目标成员不存在")
        if key in self.engine.active or key in self.engine.reserved:
            raise HTTPException(409, "该成员正在投递，请稍后操作")
        self.engine.reserved.add(key)
        try:
            yield
        finally:
            self.engine.reserved.discard(key)
            self.wake.set()

    async def send_prompt(self, key):
        if key in self.engine.active or key in self.engine.reserved:
            return "当前忙碌，未发送"
        self.engine.reserved.add(key)
        try:
            result = await self.deliver(key, self.render(key))
            if result.ok:
                return "身份词已发送"
            if result.status.name.startswith("BUSY_"):
                return "当前忙碌，未发送"
            if result.status == R.ERROR:
                return "投递失败，请检查页面"
            return "会话离线，未发送"
        except Unconfirmed as exc:
            return f"请人工核对：{exc}"
        except HTTPException as exc:
            return exc.detail
        except Exception:
            logging.exception("身份词投递失败 %s", key)
            return "投递异常，请核对草稿"
        finally:
            self.engine.reserved.discard(key)
            self.wake.set()
