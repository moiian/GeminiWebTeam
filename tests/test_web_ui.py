import asyncio
import json
from pathlib import Path
from shutil import copytree
from unittest.mock import Mock, AsyncMock

from httpx import ASGITransport, AsyncClient
import pytest
import yaml

from conftest import message, raw
from gemini_mesh.adapters.base import DeliveryResult, ReadyStatus as R
from gemini_mesh.store import Store, PENDING, MANUAL, DEAD, SENT
from gemini_mesh.web.api import create_app, serve


class MockAdapter:
    status = R.READY

    def __init__(self):
        self.deliveries = []

    async def check_ready(self, key):
        return self.status

    async def deliver(self, key, text):
        if self.status == R.READY:
            self.deliveries.append((key, text))
        return DeliveryResult(self.status == R.READY, self.status)


class MockPool:
    errors = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def collect(self, endpoints):
        return {key: [] for key in endpoints}

    async def discover_sessions(self):
        return []


@pytest.fixture
async def ui(cfg, tmp_path):
    copytree("prompts", tmp_path / "prompts")
    store = Store(cfg)
    app = create_app(store, MockAdapter(), MockPool())
    try:
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8765") as client:
                await client.post("/api/engine/pause")
                yield client, app.state.runtime
    finally:
        store.db.close()


def add(rt, mid="sample"):
    folder = rt.cfg.bus_dir / "archive" / "2026-01-01" / "T"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (mid + ".md")
    path.write_text(raw(mid), "utf8")
    rt.store.enqueue_message(message(mid), path)


async def test_board(ui):
    c, rt = ui
    add(rt)
    assert (await c.get("/")).status_code == 200
    assert (await c.get("/api/overview")).json()["counts"]["pending"] == 1
    assert (await c.get("/api/messages?agent=A1&conversation=T")).json()[0]["preview"] == "正文"
    assert (await c.get("/api/messages?status=sent")).json() == []
    full = (await c.get("/api/messages/sample")).json()
    assert full["body"] == "正文" and full["events"][0]["to_status"] == "QUEUED"
    assert (await c.get("/api/messages/missing")).status_code == 404


async def test_hot_config(ui):
    c, rt = ui
    data = dict(endpoint_id="extra", port=9444)
    assert (await c.post("/api/endpoints", json=data)).is_success
    agent = dict(agent_id="A2", name="顾问", role="分析", endpoint_id="extra", conversation_id="abc")
    assert (await c.post("/api/agents", json=agent)).is_success
    assert (await c.post("/api/agents", json=dict(agent, agent_id="dup"))).status_code == 422
    agent.update(name="成员", conversation_id="def")
    assert (await c.put("/api/agents/A2", json=agent)).is_success
    assert yaml.safe_load(rt.cfg.config_path.read_bytes())["agents"]["A2"]["conversation_id"] == "def"
    roster = json.loads((rt.cfg.bus_dir / "roster.json").read_text("utf8"))
    assert roster[-1] == {"agent_id":"A2", "name":"成员", "role":"分析"}
    assert (await c.delete("/api/agents/A2")).is_success
    assert "A2" not in rt.cfg.agents


async def test_prompt(ui):
    c, rt = ui
    assert (await c.get("/api/agents/Z/prompt")).is_success
    fields = "agent_id agent_name agent_role outbox_dir roster_path peers_summary".split()
    text = " ".join("{{"+f+"}}" for f in fields)
    assert (await c.put("/api/agents/Z/prompt", json={"prompt": text})).is_success
    assert "已发送" in (await c.post("/api/agents/Z/send-prompt")).json()["Z"]
    k, payload = rt.adapter.deliveries[0]
    assert k == "Z" and all(v in payload for v in ("A1","产品大脑 Z","需求分析","outbox","roster.json"))
    assert "{{" not in payload
    rt.adapter.status = R.BUSY_INPUT_NOT_EMPTY
    assert "忙碌" in (await c.post("/api/agents/Z/send-prompt")).json()["Z"]
    assert len(rt.adapter.deliveries) == 1


async def test_pause_ingest_and_resume(ui):
    c, rt = ui
    letter = {"from":"Z","to":"A1","conversation":"TEST","body":"只发一次"}
    mid = (await c.post("/api/messages/send", json=letter)).json()["id"]
    async with asyncio.timeout(5):
        while not rt.store.get(mid):
            await asyncio.sleep(.04)
    assert rt.store.get(mid)["status"] == "QUEUED" and not rt.adapter.deliveries
    assert not (await c.post("/api/engine/resume")).json()["paused"]
    async with asyncio.timeout(2):
        while rt.store.get(mid)["status"] != SENT:
            await asyncio.sleep(.02)
    assert len(rt.adapter.deliveries) == 1


async def test_manual_and_events(ui):
    c, rt = ui
    stream = rt.stream()
    await anext(stream)
    add(rt)
    assert "message_created" in await anext(stream)
    rt.store.change("sample", PENDING, MANUAL)
    assert "message_updated" in await anext(stream)
    await stream.aclose()
    assert (await c.post("/api/messages/sample/requeue")).json()["status"] == "QUEUED"
    rt.store.change("sample", PENDING, DEAD)
    assert (await c.post("/api/messages/sample/mark-delivered")).json()["status"] == SENT
    assert rt.store.get("sample")["status"] == SENT


async def test_presence_no_dom(ui):
    c, rt = ui
    page = Mock()
    page.is_closed.return_value = False
    rt.pool.collect = AsyncMock(return_value={"acct_1":[page],"acct_2":None})
    rt.pool.identify = Mock(return_value=rt.cfg.agents["Z"]["conversation_id"])
    await rt.presence()
    assert rt.states["Z"].state == "ONLINE"
    page.evaluate.assert_not_called()
    page.locator.assert_not_called()


async def test_local_only(ui):
    c, rt = ui
    for host in ("0.0.0.0", "192.168.1.1", "example.org"):
        with pytest.raises(ValueError):
            serve(rt.store, host)
    assert (await c.post("/api/engine/resume", headers={"origin":"https://outside.invalid"})).status_code == 403
    assert (await c.get("/api/overview", headers={"host":"outside.invalid"})).status_code == 403
    assert (await c.post("/api/endpoints", json={"endpoint_id":"abc", "port":9999, "host":"0.0.0.0"})).status_code == 422


async def test_reply_settings_live(ui):
    from gemini_mesh.protocol import DEFAULT_REPLY_HINT

    c, rt = ui
    add(rt)
    row = rt.store.get("sample")
    settings = (await c.get("/api/settings")).json()
    assert settings["reply_hint_template"] == DEFAULT_REPLY_HINT
    text = rt.engine.payload(row)
    assert "Win-MCP / Win_MCP 的 write_file 工具" in text
    assert "reply_to: sample" in text and settings["outbox_dir"] in text
    custom = "写入 {outbox_dir}\nreply_to: {message_id}"
    assert (await c.put("/api/settings", json={"reply_hint_template":custom})).is_success
    assert rt.engine.payload(row).endswith(f"写入 {rt.cfg.bus_dir / 'outbox'}\nreply_to: sample")
    assert yaml.safe_load(rt.cfg.config_path.read_bytes())["runtime"]["reply_hint_template"] == custom
    assert (await c.put("/api/settings", json={"reply_hint_template":" "})).status_code == 422
    assert rt.cfg.reply_hint_template == custom


@pytest.mark.parametrize("mode", ["directive", "ask_reply"])
async def test_producer_batch(ui, mode):
    c, rt = ui
    result = await c.post("/api/messages/send", json={"from":"Z", "to":["Z","A1","Z"],
        "body":"消息测试", "conversation":"TASK-2", "producer_mode":mode})
    ids = result.json()["ids"]
    assert len(ids) == 2
    async with asyncio.timeout(4):
        while not all(rt.store.get(mid) for mid in ids):
            await asyncio.sleep(.03)
    for mid in ids:
        row = rt.store.get(mid)
        assert row["from_agent"] == "PRODUCER" and row["hop_count"] == 0 and not row["reply_to"]
        payload = rt.engine.payload(row)
        if mode == "ask_reply":
            assert "to: PRODUCER" in payload and f"reply_to: {mid}" in payload and "write_file" in payload
        else:
            assert "无需单独回复制作人" in payload and "write_file" not in payload
    bubbles = (await c.get("/api/messages?grouped=true&limit=1")).json()
    assert len(bubbles) == 1 and {t["to_agent"] for t in bubbles[0]["targets"]} == {"A1","Z"}
    assert (await c.get("/api/messages?grouped=true&limit=1&offset=1")).json() == []
    assert (await c.post("/api/messages/send", json={"to":[], "conversation":"T", "body":"x"})).status_code == 422


async def test_ui_delivery(ui):
    from gemini_mesh.protocol import parse
    c, rt = ui
    m, _ = parse(raw("p").replace("from: Z", "from: PRODUCER\nhop_count: 50\nproducer_mode: ask_reply"), rt.cfg)
    assert m["hop_count"] == 0
    rt.store.enqueue_message(m, "producer.md")
    rt.store.change("p", PENDING, SENT)
    reply = raw("reply").replace("from: Z", "from: A1\nreply_to: p").replace("to: A1", "to: PRODUCER")
    (rt.cfg.bus_dir / "outbox" / "reply.md").write_text(reply, "utf8")
    async with asyncio.timeout(4):
        while not rt.store.get("reply"):
            await asyncio.sleep(.04)
    assert rt.store.get("reply")["status"] == "DELIVERED_TO_UI"
    assert rt.store.get("p")["status"] == "REPLIED"
    assert not rt.adapter.deliveries and not rt.store.heads()
    assert (await c.get("/api/overview")).json()["counts"]["sent"] == 2


async def test_clear_only_dead(ui):
    c, rt = ui
    keep = (*PENDING, MANUAL, "DELIVERING", SENT)
    for status in (*keep, DEAD):
        add(rt, status)
        rt.store.change(status, PENDING, status)
    folder = rt.cfg.bus_dir / "deadletter"
    for name in ("bad.md", "bad.error.txt", "unrelated.txt"):
        (folder / name).write_text("example")
    result = (await c.post("/api/deadletters/clear")).json()
    assert result == {"files":2, "cleared":1}
    assert (folder / "unrelated.txt").exists()
    assert all(rt.store.get(status)["status"] == status for status in keep)
    assert rt.store.get(DEAD)["status"] == "CLEARED"
    assert (await c.get("/api/overview")).json()["counts"]["errors"] == 2
    assert not (await c.get("/api/messages?status=DEAD_LETTER")).json()


async def test_templates_and_url(ui):
    c, rt = ui
    assert (await c.delete("/api/agents/A1")).is_success
    for i in range(1,4):
        data = {"conversation_id":f"https://gemini.google.com/app/abc{i}?pli=1"}
        res = await c.post("/api/agents", json=data)
        assert res.json()["agent_id"] == f"A{i}"
        assert rt.cfg.agents[f"A{i}"]["conversation_id"] == f"abc{i}"
        assert rt.cfg.agents[f"A{i}"]["endpoint_id"] is None
    roster = json.loads((rt.cfg.bus_dir/"roster.json").read_bytes())
    assert [r["agent_id"] for r in roster] == ["Z","A1","A2","A3"]
    assert (await c.post("/api/agents",json={"conversation_id":"https://bad.example/app/q"})).status_code == 422
    page = Mock()
    page.is_closed.return_value = False
    rt.pool.collect = AsyncMock(return_value={"acct_2":[page]})
    rt.pool.identify = Mock(return_value="someid")
    data = {"template":"brain","conversation_id":"someid"}
    brain = (await c.post("/api/agents",json=data)).json()
    assert brain["agent_id"] == "Z2" and brain["endpoint_id"] == "acct_2"
    assert brain["prompt_template"] == "brain_z.md"
    assert (await c.post("/api/agents",json=dict(data,agent_id="PRODUCER"))).status_code == 409


async def test_auto_account(ui):
    c, rt = ui
    e = (await c.post("/api/endpoints",json={"label":"账户 3"})).json()
    assert e["endpoint_id"].startswith("acct_") and e["port"] > 9223
    assert Path(e["profile_dir"]).name.startswith("mesh")
    assert rt.cfg.endpoints[e["endpoint_id"]]["label"] == "账户 3"


async def test_draft_options_and_clear(ui):
    c, rt = ui
    agent = rt.cfg.agents["A1"]
    result = await c.put("/api/agents/A1",json=dict(agent,allow_append_to_draft=True))
    assert result.is_success
    assert yaml.safe_load(rt.cfg.config_path.read_bytes())["agents"]["A1"]["allow_append_to_draft"]
    rt.adapter.clear_draft = AsyncMock(return_value=DeliveryResult(True, R.READY))
    with rt.reserve("A1"):
        assert (await c.post("/api/agents/A1/clear-draft")).status_code == 409
    assert (await c.post("/api/agents/A1/clear-draft")).json()["status"] == "READY"
    rt.adapter.clear_draft.assert_awaited_once_with("A1")


@pytest.mark.parametrize("mode", ["clear_and_resend","append_and_send","submit_existing"])
async def test_force_send_once(ui, mode):
    c, rt = ui
    add(rt)
    rt.store.change("sample", PENDING, "DEFERRED_BUSY", "busy_input_not_empty")
    rt.adapter.force_send = AsyncMock(return_value=DeliveryResult(True, R.READY))
    path = "/api/messages/sample/force-send"
    result = await c.post(path,json={"mode":mode})
    assert result.json()["status"] == SENT
    assert rt.store.get("sample")["delivered_at"]
    assert (await c.post(path,json={"mode":mode})).status_code == 409
    rt.adapter.force_send.assert_awaited_once()
    assert ("id: sample" in rt.adapter.force_send.await_args.args[1]) == (mode!="submit_existing")


async def test_failed_manual_send_keeps_review(ui):
    c, rt = ui
    add(rt)
    path = "/api/messages/sample/force-send"
    rt.adapter.force_send = AsyncMock(return_value=DeliveryResult(False, R.BUSY_MCP_PENDING))
    assert (await c.post(path,json={"mode":"clear_and_resend"})).status_code == 409
    rt.adapter.force_send.assert_not_awaited()
    rt.store.change("sample", PENDING, MANUAL)
    assert (await c.post(path,json={"mode":"clear_and_resend"})).status_code == 409
    assert rt.store.get("sample")["status"] == MANUAL
    assert not rt.engine.reserved


async def test_mark_draft_blocked(ui):
    c, rt = ui
    add(rt)
    rt.store.change("sample", PENDING, "DEFERRED_BUSY", "busy_input_not_empty")
    assert (await c.post("/api/messages/sample/mark-delivered")).json()["status"] == SENT


async def test_automatic_conversation(ui):
    from gemini_mesh.protocol import parse

    c, rt = ui

    async def send(targets, expected, **opts):
        result = await c.post("/api/messages/send", json={"to": targets, "body": "指示", **opts})
        assert result.is_success and result.json()["conversation"] == expected
        for mid in result.json()["ids"]:
            path = rt.cfg.bus_dir / "outbox" / f"{mid}.md"
            m, _ = parse(path.read_text("utf8"), rt.cfg)
            assert m["conversation"] == expected and m["producer_mode"] == "directive"
            path.unlink()

    await send("A1", "GENERAL")
    rt.store.enqueue_message(message("m1", conversation="FIRST", to="Z"), "one.md")
    await send("A1", "FIRST", conversation=None)
    rt.store.enqueue_message(message("m2", conversation="RECEIVED", to="A1"), "two.md")
    rt.store.enqueue_message(message("m3", conversation="SENT", to="PRODUCER",
                                     **{"from":"A1"}), "three.md")
    rt.store.enqueue_message(message("m4", conversation="LATEST", to="PRODUCER"), "four.md")
    await send(["A1", "Z"], "SENT", conversation="")
    await send(["Z", "A1"], "LATEST", conversation="  ")
    await send(["Z", "A1"], "FILTER", conversation="FILTER")
    rt.store.enqueue_message(message("m5", conversation="INBOUND", to="A1",
                                     **{"from":"PRODUCER"}), "five.md")
    await send("A1", "INBOUND")


async def test_group_recovery_per_recipient(ui):
    c, rt = ui
    for target in ("Z", "A1"):
        rt.store.enqueue_message(message(target, to=target, batch_id="batch",
            **{"from":"PRODUCER"}), "group.md")
    rt.store.change("Z", PENDING, SENT)
    rt.store.change("A1", PENDING, "DEFERRED_BUSY", "busy_input_not_empty")
    items = (await c.get("/api/messages?grouped=true")).json()
    assert len(items) == 1
    targets = {m["to_agent"]:m for m in items[0]["targets"]}
    assert not targets["Z"]["can_recover"]
    assert targets["A1"]["can_recover"] and targets["A1"]["last_error"] == "busy_input_not_empty"
    assert (await c.post("/api/messages/A1/mark-delivered")).is_success
    assert (await c.post("/api/messages/Z/mark-delivered")).status_code == 409


async def test_recovery_matrix(ui):
    c, rt = ui
    rt.adapter.force_send = AsyncMock(return_value=DeliveryResult(True, R.READY))
    for i, (status, reason, allowed) in enumerate([
            ("QUEUED", None, False), ("DELIVERING", None, False), (SENT, None, False),
            ("REPLIED", None, False), ("DEFERRED_OFFLINE", "session_offline", False),
            ("DEFERRED_BUSY","busy_generating", False), ("DEFERRED_BUSY","busy_mcp_pending", False),
            (DEAD, "耗尽", True), ("FAILED_RETRYABLE", "超时", True),
            (MANUAL, "未确认", True), ("DEFERRED_BUSY","busy_input_not_empty", True)]):
        mid = f"matrix{i}"
        add(rt, mid)
        rt.store.change(mid, PENDING, status, reason)
        path = "/api/messages/" + mid
        assert (await c.get(path)).json()["can_recover"] is allowed
        for mode in ("clear_and_resend", "append_and_send"):
            result = await c.post(path+"/force-send",json={"mode":mode})
            assert result.is_success is allowed
            if allowed:
                assert rt.store.get(mid)["status"] == SENT
                rt.store.change(mid, (SENT,), status, reason)
        assert (await c.post(path+"/mark-delivered")).is_success is allowed
    assert rt.adapter.force_send.await_count == 8
