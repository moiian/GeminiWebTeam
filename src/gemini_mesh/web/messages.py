import os
from pathlib import Path
import uuid

import yaml
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..protocol import parse
from ..store import DEAD, MANUAL, PENDING, SENT

GROUPS = {"pending": (*PENDING, "DELIVERING"), "sent": (SENT, "REPLIED"),
          "error": (MANUAL, DEAD, "FAILED_RETRYABLE"), "queue": (*PENDING, MANUAL, DEAD)}


class Letter(BaseModel):
    sender: str = Field(alias="from")
    to: str
    conversation: str
    body: str
    type: str = "task_assign"


def routes(rt):
    router = APIRouter(prefix="/api")
    store, cfg = rt.store, rt.cfg
    db = store.db

    def archive(row, full=False):
        item = dict(row)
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
                item["preview"] = "\n".join(body.split("\n", 3)[:3])[:360]
        except (OSError, ValueError, yaml.YAMLError):
            item["body" if full else "preview"] = "归档缺失或格式不符"
            item["attachments"] = []
        if full:
            item["events"] = [dict(e) for e in db.execute(
                "SELECT * FROM delivery_events WHERE message_id=? ORDER BY event_id", (row["message_id"],))]
        return item

    @router.get("/messages")
    async def messages(conversation: str = "", agent: str = "", status: str = "",
                       limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0)):
        clauses, args = ["1"], []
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
        rows = db.execute("SELECT * FROM messages WHERE " + " AND ".join(clauses) +
                          " ORDER BY rowid DESC LIMIT ? OFFSET ?", [*args, limit, offset])
        return [archive(r) for r in rows]

    @router.post("/messages/send")
    async def compose(letter: Letter):
        if not letter.body.strip() or letter.sender not in cfg.agents or letter.to not in cfg.agents:
            raise HTTPException(422, "请选择有效成员并填写正文")
        mid = "MSG-" + uuid.uuid4().hex
        data = letter.model_dump(by_alias=True, exclude={"body"})
        data["id"] = mid
        text = "---\n" + yaml.safe_dump(data, allow_unicode=True) + "---\n" + letter.body + "\n<!-- EOM -->"
        try:
            parse(text, cfg)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        dest = cfg.bus_dir / "outbox" / (mid + ".md")
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf8")
        tmp.replace(dest)
        return {"id": mid}

    def find(mid):
        row = store.get(mid)
        if not row:
            raise HTTPException(404, "找不到消息")
        return row

    @router.get("/messages/{mid}")
    async def detail(mid: str):
        return archive(find(mid), True)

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
                row["to_agent"] not in cfg.agents or row["from_agent"] not in cfg.agents):
            raise HTTPException(409, "请修正消息并使用新 ID")
        if not store.change(mid, (MANUAL, DEAD), target, "控制台人工操作"):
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
