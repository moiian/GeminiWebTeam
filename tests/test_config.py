import json
import pytest
from gemini_mesh.config import load
from pathlib import Path


def test_config(cfg, tmp_path):
    assert set(json.loads((cfg.bus_dir / "roster.json").read_text("utf8"))[0]) == {"agent_id", "name", "role"}
    path = tmp_path / "bad.yaml"
    path.write_text(Path("config/mesh.example.yaml").read_text("utf8").replace("127.0.0.1", "0.0.0.0"), "utf8")
    with pytest.raises(ValueError):
        load(path)
