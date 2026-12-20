import asyncio
import os
from pathlib import Path
import subprocess
import webbrowser

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import uvicorn

from ..protocol import DEFAULT_REPLY_HINT
from ..store import MANUAL, PENDING
from .messages import GROUPS, routes
from .runtime import Runtime

STATIC = Path(__file__).parent / "static"
HOSTS = ("127.0.0.1", "localhost")


class Endpoint(BaseModel):
    endpoint_id: str = Field(pattern=r"^[\w-]{1,80}$")
    port: int = Field(ge=1, le=65535)
    profile_dir: str = ""
    label: str = ""
    host: str = "127.0.0.1"


class Agent(BaseModel):
    agent_id: str = ""
    name: str
    role: str
    endpoint_id: str | None = None
    conversation_id: str
    prompt: str | None = None
    prompt_template: str | None = None


class Settings(BaseModel):
    reply_hint_template: str


class Prompt(BaseModel):
    prompt: str


def profile(key, e):
    return e.get("profile_dir") or str(Path("D:/AI/ChromeProfiles") / key)


def create_app(store, adapter=None, pool=None):
    rt = Runtime(store, adapter, pool)
    cfg, db = store.cfg, store.db
    app = FastAPI(lifespan=rt.lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.runtime = rt
    app.include_router(routes(rt))
    app.mount("/static", StaticFiles(directory=STATIC))

    @app.middleware("http")
    async def local(request: Request, call_next):
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        if (host.split(":")[0] not in HOSTS or (origin and origin != "http://" + host)
                or request.headers.get("sec-fetch-site") == "cross-site"):
            return JSONResponse({"detail": "只允许本机同源访问"}, 403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.get("/")
    async def home():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/events")
    async def events():
        return StreamingResponse(rt.stream(), media_type="text/event-stream")

    @app.get("/api/settings")
    async def settings():
        return {"reply_hint_template": cfg.reply_hint_template, "default": DEFAULT_REPLY_HINT,
                "outbox_dir": str(cfg.bus_dir / "outbox")}

    @app.put("/api/settings")
    async def update_settings(item: Settings):
        if not item.reply_hint_template.strip():
            raise HTTPException(422, "回复提示不能为空")
        rt.save("runtime", "reply_hint_template", item.reply_hint_template)
        return await settings()

    @app.get("/api/overview")
    async def overview():
        counts = dict(db.execute("SELECT status,count(*) FROM messages GROUP BY status"))
        review = {r[0] for r in db.execute("SELECT DISTINCT to_agent FROM messages WHERE status=?", (MANUAL,))}
        endpoints = {k: dict(e, profile_dir=profile(k, e), connected=rt.connected.get(k, False))
                     for k, e in cfg.endpoints.items()}
        agents = {}
        online = 0
        for k, a in cfg.agents.items():
            info = rt.states.get(k)
            status = info.state if info else "UNKNOWN"
            online += status in ("READY", "ONLINE", "DELIVERING") or status.startswith("BUSY_")
            agents[k] = dict({x: y for x, y in a.items() if x != "prompt"},
                             status=MANUAL if k in review else status,
                             resolved_endpoint=info.endpoint if info else None)
        return dict(paused=rt.engine.paused, failed=rt.failed, endpoints=endpoints, agents=agents,
                    conversations=[r[0] for r in db.execute(
                        "SELECT DISTINCT conversation_id FROM messages ORDER BY conversation_id")],
                    counts=dict(online=online, pending=sum(counts.get(s, 0) for s in PENDING),
                                sent=sum(counts.get(s, 0) for s in GROUPS["sent"]),
                                errors=sum(counts.get(s, 0) for s in GROUPS["error"]) +
                                sum(1 for _ in (cfg.bus_dir / "deadletter").glob("*.md"))))

    @app.post("/api/engine/{action}")
    async def engine(action: str):
        if action not in ("pause", "resume") or rt.failed:
            raise HTTPException(409, "引擎不可用")
        rt.engine.paused = action == "pause"
        rt.wake.set()
        rt.notify("engine_state", rt.engine.paused)
        return {"paused": rt.engine.paused}

    @app.post("/api/endpoints")
    async def endpoint(item: Endpoint):
        key = item.endpoint_id
        old = cfg.endpoints.get(key, {})
        if item.host not in HOSTS:
            raise HTTPException(422, "仅支持本机端点")
        if old and old["port"] != item.port:
            raise HTTPException(409, "已有端点请保留原端口，或新增独立端点")
        path = Path(profile(key, item.model_dump()))
        if not path.is_absolute() or str(path).startswith("\\\\") or '"' in str(path):
            raise HTTPException(422, "请使用本地绝对路径")
        if any(Path(profile(k, e)).resolve() == path.resolve()
               for k, e in cfg.endpoints.items() if k != key):
            raise HTTPException(409, "每个端点必须使用独立目录")
        rt.save("cdp_endpoints", key, dict(old, host=item.host, port=item.port,
                label=item.label or old.get("label", key), profile_dir=str(path)))
        return {"ok": True}

    @app.post("/api/endpoints/{key}/launch")
    async def launch(key: str):
        e = cfg.endpoints.get(key)
        if not e:
            raise HTTPException(404, "端点不存在")
        script = rt.root / "scripts" / "launch_chrome_profile.ps1"
        proc = await asyncio.create_subprocess_exec("powershell.exe", "-NoProfile", "-ExecutionPolicy",
            "Bypass", "-File", str(script), "-ProfileDir", profile(key, e), "-Port", str(e["port"]),
            creationflags=subprocess.CREATE_NO_WINDOW)
        if await proc.wait():
            raise HTTPException(500, "启动失败，请核对 Chrome 路径")
        return {"ok": True}

    @app.post("/api/discover")
    async def discover():
        sessions = await rt.pool.discover_sessions()
        await rt.presence()
        return {"sessions": sessions, "errors": rt.pool.errors}

    def member(key):
        if key not in cfg.agents:
            raise HTTPException(404, "角色不存在")
        return cfg.agents[key]

    @app.post("/api/agents")
    async def add(agent: Agent):
        if agent.agent_id in cfg.agents:
            raise HTTPException(409, "角色 ID 已存在")
        return save_agent(agent.agent_id, agent, {})

    @app.put("/api/agents/{key}")
    async def update(key: str, agent: Agent):
        return save_agent(key, agent, member(key))

    def save_agent(key, agent, old):
        value = dict(old, adapter="gemini_web")
        value.update(agent.model_dump(exclude={"agent_id"}, exclude_unset=True))
        rt.save("agents", key, value)
        return {"agent_id": key}

    @app.delete("/api/agents/{key}")
    async def remove(key: str):
        member(key)
        if db.execute("SELECT 1 FROM messages WHERE to_agent=? AND status NOT IN ('REPLIED','DELIVERED_TO_WEB','DEAD_LETTER') LIMIT 1",
                      (key,)).fetchone():
            raise HTTPException(409, "请先处理该角色未完成的消息")
        rt.save("agents", key, None)
        return {"ok": True}

    @app.post("/api/agents/refresh-status")
    async def refresh(agent_id: str = ""):
        await rt.presence()

        async def check(key):
            member(key)
            generation = rt.generation
            if key in rt.engine.active or key in rt.engine.reserved:
                return
            try:
                state = (await rt.adapter.check_ready(key)).name
            except Exception:
                state = "ERROR"
            if generation == rt.generation and key not in rt.engine.active and key not in rt.engine.reserved:
                rt.state(key, state)
        await asyncio.gather(*(check(k) for k in ([agent_id] if agent_id else cfg.agents)))
        return await overview()

    @app.get("/api/agents/{key}/prompt")
    async def get_prompt(key: str):
        member(key)
        return {"prompt": rt.template(key), "rendered": rt.render(key)}

    @app.put("/api/agents/{key}/prompt")
    async def set_prompt(key: str, item: Prompt):
        rt.save("agents", key, dict(member(key), prompt=item.prompt))
        return await get_prompt(key)

    @app.post("/api/agents/{key}/send-prompt")
    async def send(key: str):
        member(key)
        return {key: await rt.send_prompt(key)}

    @app.post("/api/agents/send-all-prompts")
    async def send_all():
        keys = list(cfg.agents)
        return dict(zip(keys, await asyncio.gather(*(rt.send_prompt(k) for k in keys))))

    return app


def serve(store, host="127.0.0.1", port=8765):
    if host not in HOSTS:
        raise ValueError("只允许环回地址")
    server = uvicorn.Server(uvicorn.Config(create_app(store), host=host, port=port,
                                            access_log=False, ws="none", timeout_graceful_shutdown=3))

    async def run():
        async def open_when_ready():
            while not server.started:
                await asyncio.sleep(.1)
            await asyncio.to_thread(webbrowser.open, f"http://{host}:{port}/")
        if os.environ.get("MESH_OPEN_UI") == "1":
            opener = asyncio.create_task(open_when_ready())
        else:
            opener = None
        try:
            await server.serve()
        finally:
            if opener:
                opener.cancel()
                await asyncio.gather(opener, return_exceptions=True)

    asyncio.run(run())
