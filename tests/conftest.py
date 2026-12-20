import pytest
from pathlib import Path
from gemini_mesh.config import load, prepare


@pytest.fixture
def cfg(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    for kind, suffix in (("mesh", "yaml"), ("selectors", "json")):
        (config / f"{kind}.{suffix}").write_bytes(Path(f"config/{kind}.example.{suffix}").read_bytes())
    r = load(config / "mesh.yaml")
    r.bus_dir = tmp_path / "bus"
    r.db_path = tmp_path / "db.sqlite"
    prepare(r)
    return r


def message(mid="m", **fields):
    return dict({"id": mid, "from": "Z", "to": "A1", "conversation": "T",
                 "type": "discussion", "hop_count": 0, "max_hops": 12, "delivery": "inline"}, **fields)


def raw(mid="m"):
    return f"---\nid: {mid}\nfrom: Z\nto: A1\nconversation: T\ntype: discussion\n---\n正文\n<!-- EOM -->"
