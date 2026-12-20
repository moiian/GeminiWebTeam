from itertools import chain
from pathlib import Path
import re
import socket
from urllib.parse import urlsplit

from fastapi import HTTPException


def profile(key, e):
    return e.get("profile_dir") or str(Path("D:/AI/ChromeProfiles") / key)


def next_account(endpoints):
    paths = {Path(profile(k, e)).resolve() for k, e in endpoints.items()}
    number = 1
    while True:
        key = f"acct_{number}"
        path = Path(f"D:/AI/ChromeProfiles/mesh{number}")
        if key not in endpoints and path.resolve() not in paths and not path.exists():
            break
        number += 1
    used = {e["port"] for e in endpoints.values()}
    start = max([9221] + [p for p in used if p < 65535]) + 1
    for port in chain(range(start, 65536), range(9222, start)):
        if port in used:
            continue
        try:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", port))
        except OSError:
            continue
        return dict(endpoint_id=key, port=port, profile_dir=str(path))
    raise HTTPException(409, "没有可用端口")


def conversation_id(value):
    value = value.strip()
    if re.fullmatch(r"[\w-]+", value):
        return value
    try:
        url = urlsplit(value)
        match = re.fullmatch(r"/(?:u/\d+/)?app/([\w-]+)/?", url.path)
        if url.scheme == "https" and url.hostname == "gemini.google.com" and match:
            return match[1]
    except ValueError:
        pass
    raise HTTPException(422, "请粘贴 Gemini 会话网址或会话 ID")


def defaults(agents, template):
    brain = template == "brain"
    n = 1
    while True:
        key = ("Z" if n == 1 else f"Z{n}") if brain else f"A{n}"
        if key not in agents:
            break
        n += 1
    return dict(agent_id=key, name="产品大脑" if brain else f"顾问 {n}",
                role="需求分析、任务拆分、动态派单与整合决策" if brain else "通用研究顾问（独立研究、交叉质疑与方案交付）",
                badge="产品大脑" if brain else "研究顾问",
                prompt_template="brain_z.md" if brain else "advisor.md")


async def match_endpoint(rt, cid):
    groups = await rt.pool.collect(rt.cfg.endpoints)
    matches = {key for key, pages in groups.items() for p in pages or []
               if not p.is_closed() and rt.pool.identify(p) == cid}
    if len(matches) > 1:
        raise HTTPException(409, "多个账号打开了同一会话，请从列表中选择")
    return next(iter(matches), None)
