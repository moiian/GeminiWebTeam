import json
import math
import re
from pathlib import Path
from types import SimpleNamespace
from tempfile import NamedTemporaryFile
import yaml

from .protocol import DEFAULT_REPLY_HINT


def require(condition, field):
    if not condition:
        raise ValueError(f"配置无效 {field}")


def load(path="config/mesh.yaml"):
    path = Path(path).resolve()
    root = path.parent.parent
    cfg = yaml.safe_load(path.read_text("utf-8-sig"))
    r = SimpleNamespace(**cfg["runtime"])
    r.config_path = path
    r.reply_hint_template = getattr(r, "reply_hint_template", DEFAULT_REPLY_HINT)
    require(isinstance(r.reply_hint_template, str) and r.reply_hint_template.strip(), "reply_hint_template")
    for field in ("bus_dir", "db_path", "log_path", "selectors_path"):
        value = getattr(r, field)
        require(isinstance(value, str) and value.strip(), field)
        setattr(r, field, (root / value).resolve())
    for field in ("log_max_bytes", "log_backup_count", "inline_max_chars",
                  "inline_max_lines", "default_max_hops", "fallback_scan_interval_sec"):
        val = getattr(r, field)
        require(type(val) is int and val > 0, field)
    require(r.fallback_scan_interval_sec >= 30, "fallback_scan_interval_sec")
    delay = r.ready_double_check_delay_sec
    require(type(delay) in (float, int) and math.isfinite(delay) and delay > 0, "delay")
    require(r.inject_strategy in ("insert_text", "fill", "clipboard_paste"), "inject_strategy")
    r.endpoints, r.agents = cfg["cdp_endpoints"], cfg["agents"]
    require(r.endpoints and isinstance(r.agents, dict), "endpoints/agents")
    require("PRODUCER" not in r.agents, "PRODUCER 为制作人保留")
    ports = set()
    for key, e in r.endpoints.items():
        require(e["host"] in ("localhost", "127.0.0.1"), key)
        port = e["port"]
        require(type(port) is int and 0 < port < 65536 and port not in ports, key)
        ports.add(port)
    bound = []
    for key, a in r.agents.items():
        require(type(a.get("allow_append_to_draft", False)) is bool, "allow_append_to_draft")
        ep, cid = a.get("endpoint_id"), a["conversation_id"]
        require(isinstance(key, str) and key.strip() and a["adapter"] == "gemini_web", key)
        require(ep is None or ep in r.endpoints, key)
        require(all(isinstance(a[k], str) and a[k].strip() for k in ("name", "role")), key)
        require(isinstance(cid, str) and re.fullmatch(r"[\w-]+", cid), key)
        require(all(c != cid or (ep and p and ep != p) for p, c in bound), key)
        bound.append((ep, cid))
    r.selectors = json.loads(r.selectors_path.read_text("utf-8-sig"))["gemini"]
    for k in ("url_host_hints", "login_url_hints", "input_selectors", "send_selectors",
              "busy_generating_selectors", "busy_mcp_pending_selectors"):
        values = r.selectors[k]
        require(isinstance(values, list) and values and
                all(isinstance(v, str) and v.strip() for v in values), k)
    return r


def prepare(r):
    for name in ("outbox", "archive", "deadletter"):
        (r.bus_dir / name).mkdir(parents=True, exist_ok=True)
    roster = [dict(agent_id=k, name=a["name"], role=a["role"]) for k, a in r.agents.items()]
    with NamedTemporaryFile("w", dir=r.bus_dir, encoding="utf8", delete=False) as f:
        json.dump(roster, f, ensure_ascii=False, indent=2)
    Path(f.name).replace(r.bus_dir / "roster.json")
