import asyncio
import os
from typing import Literal
from pathlib import Path
import uuid

import yaml
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from ..adapters.gemini_web import Unconfirmed
from ..protocol import PRODUCER, parse
from ..store import UI_SENT, DEAD, MANUAL, PENDING, SENT

GROUPS = {"pending": (*PENDING, "DELIVERING"), "sent": (SENT, UI_SENT, "REPLIED"),
          "error": (MANUAL, DEAD, "FAILED_RETRYABLE"), "queue": (*PENDING, MANUAL, DEAD)}


class ForceRequest(BaseModel):
    mode: Literal["clear_and_resend", "append_and_send", "submit_existing"]


def draft_blocked(row):
    return row["status"] == "DEFERRED_BUSY" and (row["last_error"] or "").lower() == "busy_input_not_empty"


def can_recover(row):
    return row["status"] in (MANUAL, DEAD, "FAILED_RETRYABLE") or draft_blocked(row)


def infer_conversation(db, first_target):
    recent = db.execute("""SELECT conversation_id FROM messages
        WHERE status != 'CLEARED' AND (from_agent=? OR to_agent=?)
        ORDER BY created_at DESC, rowid DESC LIMIT 1""", (first_target, first_target)).fetchone()
    if not recent:
        recent = db.execute("""SELECT conversation_id FROM messages WHERE status != 'CLEARED'
            ORDER BY created_at DESC, rowid DESC LIMIT 1""").fetchone()
    return recent[0] if recent else "GENERAL"


class Letter(BaseModel):
    to: str | list[str]
    producer_mode: str = "directive"
    conversation: str | None = None
    body: str
    type: str = "task_assign"


def routes(rt):
    router = APIRouter(prefix="/api")
    store, cfg = rt.store, rt.cfg
    db = store.db

    def archive(row, full=False):
        item = dict(row, can_recover=can_recover(row))
        path = Path(item.pop("file_path")).resolve()
        try:
            if not path.is_relative_to((cfg.bus_dir / "archive").resolve()) or path.suffix.lower() != ".md":
                raise ValueError
            m, body = parse(path.read_text("utf-8-sig"), cfg)
            if m["id"] != row["message_id"]:
                raise ValueError
            if full:
                item.update(body=body, attachments=m["attachments"])
            else:
                item["preview"] = "\n".join(body.split("\n", 4)[:4])[:800]
                item["truncated"] = len(item["preview"]) < len(body)
        except (OSError, ValueError, yaml.YAMLError):
            item["body" if full else "preview"] = "归档缺失或格式不符"
            item["attachments"] = []
        if full:
            item["events"] = [dict(e) for e in db.execute(
                "SELECT * FROM delivery_events WHERE message_id=? ORDER BY event_id", (row["message_id"],))]
        return item

    @router.get("/messages")
    async def messages(conversation: str = "", agent: str = "", status: str = "",
                       grouped: bool = False, limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0)):
        clauses, args = ["status != 'CLEARED'"], []
        if conversation:
            clauses.append("conversation_id=?")
            args.append(conversation)
        if agent:
            clauses.append("(from_agent=? OR to_agent=?)")
            args.extend([agent, agent])
        if status:
            states = GROUPS.get(status, (status,))
            clauses.append("status IN (" + ",".join("?" for _ in states) + ")")
            args.extend(states)
        where = " AND ".join(clauses)
        if grouped and status != "queue":
            # Page by bubbles so a batch cannot split across two pages.
            rows = db.execute(f"""SELECT * FROM messages WHERE rowid IN (
                SELECT max(rowid) FROM messages WHERE {where}
                GROUP BY batch_id, CASE WHEN batch_id IS NULL THEN message_id END
                ORDER BY max(rowid) DESC LIMIT ? OFFSET ?) ORDER BY rowid DESC""", [*args, limit, offset])
            items = [archive(r) for r in rows]
            for item in items:
                if item["batch_id"]:
                    item["targets"] = [dict(r, can_recover=can_recover(r)) for r in db.execute(
                        """SELECT message_id,to_agent,status,last_error FROM messages WHERE batch_id=?
                        AND status!='CLEARED' ORDER BY rowid""", (item["batch_id"],))]
            return items
        rows = db.execute("SELECT * FROM messages WHERE " + where +
                          " ORDER BY rowid DESC LIMIT ? OFFSET ?", [*args, limit, offset])
        return [archive(r) for r in rows]

    @router.post("/messages/send")
    async def compose(letter: Letter):
        targets = list(dict.fromkeys([letter.to] if isinstance(letter.to, str) else letter.to))
        if not letter.body.strip() or not targets or any(k not in cfg.agents for k in targets):
            raise HTTPException(422, "请至少选择一名有效成员并填写正文")
        conversation = (letter.conversation or "").strip() or infer_conversation(db, targets[0])
        batch = "B-" + uuid.uuid4().hex
        ids = []
        for target in targets:
            mid = "MSG-" + uuid.uuid4().hex
            data = {"id": mid, "from": PRODUCER, "to": target, "batch_id": batch,
                    "type": letter.type, "conversation": conversation,
                    "producer_mode": letter.producer_mode, "hop_count": 0}
            text = "---\n" + yaml.safe_dump(data, allow_unicode=True) + "---\n" + letter.body + "\n<!-- EOM -->"
            try:
                parse(text, cfg)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            dest = cfg.bus_dir / "outbox" / (mid + ".md")
            tmp = dest.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf8")
            tmp.replace(dest)
            ids.append(mid)
        return {"id": ids[0], "ids": ids, "batch_id": batch, "conversation": conversation}

    @router.post("/deadletters/clear")
    async def clear():
        folder = cfg.bus_dir / "deadletter"
        if folder.is_symlink() or folder.resolve().parent != cfg.bus_dir.resolve():
            raise HTTPException(409, "死信目录无效")
        removed = 0
        for file in folder.iterdir():
            if file.is_file() and file.name.lower().endswith((".md", ".error.txt")):
                file.unlink()
                removed += 1
        with db:
            changed = db.execute("UPDATE messages SET status='CLEARED' WHERE status=?", (DEAD,)).rowcount
        rt.notify("message_updated")
        return {"files": removed, "cleared": changed}

    def find(mid):
        row = store.get(mid)
        if not row:
            raise HTTPException(404, "找不到消息")
        return row

    @router.get("/messages/{mid}")
    async def detail(mid: str):
        return archive(find(mid), True)

    @router.post("/messages/{mid}/force-send")
    async def force_send(mid: str, request: ForceRequest):
        row = find(mid)
        agent = row["to_agent"]
        if not can_recover(row):
            raise HTTPException(409, "状态已经变化，当前消息无需重试")
        if request.mode == "submit_existing" and row["status"] != MANUAL and not draft_blocked(row):
            raise HTTPException(409, "当前消息不可直接提交草稿")
        with rt.reserve(agent):
            if not store.change(mid, (row["status"],), "DELIVERING", request.mode):
                raise HTTPException(409, "消息状态已经变化")
            rt.state(agent, "DELIVERING")
            try:
                text = "" if request.mode == "submit_existing" else rt.engine.payload(row)
                result = await rt.adapter.force_send(agent, text, request.mode)
            except (Exception, asyncio.CancelledError) as exc:
                detail = str(exc) if isinstance(exc, Unconfirmed) else "人工操作未确认，请核对草稿"
                store.change(mid, ("DELIVERING",), MANUAL, detail)
                rt.state(agent, "ERROR")
                if isinstance(exc, asyncio.CancelledError):
                    raise
                raise HTTPException(409, detail) from exc
            rt.state(agent, "ONLINE" if result.ok else result.status.name)
            if not result.ok:
                detail = result.detail or f"当前状态 {result.status.name}，未发送"
                store.change(mid, ("DELIVERING",), MANUAL, detail)
                raise HTTPException(409, detail)
            store.change(mid, ("DELIVERING",), SENT, request.mode)
            return {"status": find(mid)["status"]}

    @router.post("/messages/{mid}/requeue")
    async def requeue(mid: str):
        return handle(mid, "QUEUED")

    @router.post("/messages/{mid}/mark-delivered")
    async def mark(mid: str):
        return handle(mid, SENT)

    def handle(mid, target):
        row = find(mid)
        if target == "QUEUED" and (row["hop_count"] > row["max_hops"] or
                row["last_error"] in ("未知 reply_to", "回复任务或发件人不匹配") or
                row["to_agent"] not in cfg.agents or (row["from_agent"] != "PRODUCER" and row["from_agent"] not in cfg.agents)):
            raise HTTPException(409, "请修正消息并使用新 ID")
        allowed = (row["status"],) if target == SENT and can_recover(row) else (MANUAL, DEAD)
        if not store.change(mid, allowed, target, "控制台人工操作"):
            raise HTTPException(409, "状态已经变化，请刷新")
        rt.wake.set()
        return {"status": target}

    @router.get("/deadletters")
    async def deadletters():
        values = []
        for path in (cfg.bus_dir / "deadletter").glob("*.md"):
            error = path.with_suffix(".error.txt")
            values.append({"name": path.name, "reason": error.read_text("utf8", errors="replace")
                           if error.is_file() and not error.is_symlink() else "未找到诊断文件"})
        return values

    @router.post("/system/open-archive")
    async def folder():
        os.startfile(cfg.bus_dir / "archive")
        return {"ok": True}

    return router
