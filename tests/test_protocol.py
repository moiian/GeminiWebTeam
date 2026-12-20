import pytest
from conftest import raw
from gemini_mesh.protocol import parse, render


@pytest.mark.parametrize("bad", ["id: m", "<!-- EOM -->"])
def test_invalid(cfg, bad):
    with pytest.raises(ValueError):
        parse(raw().replace(bad, ""), cfg)


@pytest.mark.parametrize("body,mode", [("正文", "inline"), ("字"*3001, "reference"), ("x\n"*42, "reference")])
def test_envelope(cfg, body, mode):
    m, b = parse(raw().replace("正文", body), cfg)
    assert m["delivery"] == mode
    text = render(m, b, cfg.bus_dir / "m.md", cfg.bus_dir)
    assert "reply_to: m" in text and b[:300] in text and "字"*301 not in text
    assert ("archive_path:" in text) == (mode == "reference")
