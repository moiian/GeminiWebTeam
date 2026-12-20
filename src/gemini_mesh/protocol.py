import re
try:
    from os.path import isreserved
except ImportError:
    from pathlib import PureWindowsPath

    def isreserved(name):
        return PureWindowsPath(name).is_reserved()

import yaml

DEFAULT_REPLY_HINT = "如需回复，请直接调用已挂载的本地文件工具（@Win-MCP / Win_MCP 的 write_file 工具）将完整消息写入 {outbox_dir}，并在 YAML 中填写 reply_to: {message_id}。请直接调用工具，不要未经尝试就声称未挂载 Win_MCP。"


def reply_hint(template, bus, message_id):
    values = {"outbox_dir": str(bus / "outbox"), "message_id": message_id}
    return re.sub(r"{(outbox_dir|message_id)}", lambda m: values[m[1]], template)


PRODUCER = "PRODUCER"
DIRECTIVE = "这是制作人的最新指示，请纳入当前思考并继续按原任务协作流程推进（继续与搭档讨论或向产品大脑交付），无需单独回复制作人。"
ASK_REPLY = ("制作人要求你直接回复此消息，请调用已挂载的本地文件工具（@Win-MCP / Win_MCP 的 write_file 工具）"
             "将回复写入 {outbox_dir}，在 YAML 中填写 to: PRODUCER 与 reply_to: {message_id}。")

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
    if m["from"] == PRODUCER:
        m["hop_count"] = 0
        if m["to"] == PRODUCER or m.setdefault("producer_mode", "directive") not in ("directive", "ask_reply"):
            raise ValueError("制作人模式或收件人无效")
        if "batch_id" in m and (not isinstance(m["batch_id"], str) or
                                not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", m["batch_id"])):
            raise ValueError("batch_id 无效")
    paths = m.setdefault("attachments", [])
    if not isinstance(paths, list) or not all(isinstance(p, str) and p.strip() and
                                             len(p.splitlines()) == 1 for p in paths):
        raise ValueError("attachments 应为路径列表")
    body = match[2].strip()
    if len(body) > cfg.inline_max_chars or body.count("\n") > cfg.inline_max_lines:
        m["delivery"] = "reference"
    return m, body


def render(m, body, path, bus, reply_hint_template=DEFAULT_REPLY_HINT):
    ref = m["delivery"] == "reference"
    lines = ["[GEMINI-MESH MESSAGE]"]
    for k in ("id", "from", "to", "conversation", "type", "reply_to", "delivery", "hop_count", "max_hops"):
        lines.append(f"{k}: {m.get(k) if m.get(k) is not None else ''}")
    if m["from"] == PRODUCER:
        mode = m.get("producer_mode", "directive")
        lines.append(f"producer_mode: {mode}")
        reply_hint_template = ASK_REPLY if mode == "ask_reply" else DIRECTIVE
    if ref or m["attachments"]:
        lines.append(f"archive_path: {path.resolve()}")
    lines.extend(f"attachment: {p}" for p in m["attachments"])
    lines.extend(["", "摘要（请读取归档全文）\n" + body[:300] if ref else body, "",
                  reply_hint(reply_hint_template, bus, m["id"])])
    return "\n".join(lines)
