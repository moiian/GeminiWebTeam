import re
try:
    from os.path import isreserved
except ImportError:
    from pathlib import PureWindowsPath

    def isreserved(name):
        return PureWindowsPath(name).is_reserved()

import yaml

TYPES = {"task_assign", "discussion", "review", "deliverable", "ack", "escalation"}


def parse(text, cfg):
    match = re.fullmatch(r"---[ \t]*\n(.*?)\n---[ \t]*\n(.*?)<!-- EOM -->\s*",
                         text.removeprefix("\ufeff").replace("\r\n", "\n"), re.S)
    if not match:
        raise ValueError("缺少 YAML 边界或末尾 EOM")
    m = yaml.safe_load(match[1])
    if not isinstance(m, dict):
        raise ValueError("YAML 应为映射")
    for k in ("id", "from", "to", "conversation", "type", "reply_to"):
        if k == "reply_to" and m.get(k) is None:
            continue
        if not isinstance(m.get(k), str) or not re.fullmatch(r"[\w.-]{1,128}", m[k]):
            raise ValueError(f"缺失或非法字段 {k}")
    c = m["conversation"]
    if c.endswith(".") or isreserved(c):
        raise ValueError("非法归档目录")
    if not isinstance(m["type"], str) or m["type"] not in TYPES or m.setdefault("delivery", "inline") not in ("inline", "reference"):
        raise ValueError("非法 type 或 delivery")
    for k, default in (("hop_count", 0), ("max_hops", cfg.default_max_hops)):
        v = m.setdefault(k, default)
        if type(v) is not int or not 0 <= v < 2**31:
            raise ValueError(k)
    paths = m.setdefault("attachments", [])
    if not isinstance(paths, list) or not all(isinstance(p, str) and p.strip() and
                                             len(p.splitlines()) == 1 for p in paths):
        raise ValueError("attachments 应为路径列表")
    body = match[2].strip()
    if len(body) > cfg.inline_max_chars or body.count("\n") > cfg.inline_max_lines:
        m["delivery"] = "reference"
    return m, body


def render(m, body, path, bus):
    ref = m["delivery"] == "reference"
    lines = ["[GEMINI-MESH MESSAGE]"]
    for k in ("id", "from", "to", "conversation", "type", "reply_to", "delivery", "hop_count", "max_hops"):
        lines.append(f"{k}: {m.get(k) if m.get(k) is not None else ''}")
    if ref or m["attachments"]:
        lines.append(f"archive_path: {path.resolve()}")
    lines.extend(f"attachment: {p}" for p in m["attachments"])
    lines.extend(["", "摘要（请读取归档全文）\n" + body[:300] if ref else body, "",
                  f"如需回复，请通过 Win_MCP 写入 bus/outbox/（{bus / 'outbox'}）并在 YAML 中填写 reply_to: {m['id']}"])
    return "\n".join(lines)
