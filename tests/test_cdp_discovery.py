from types import SimpleNamespace
from unittest.mock import AsyncMock
from gemini_mesh.cdp_pool import Pool, R


async def test_discovery(cfg):
    pool = Pool(cfg)
    def page(host, cid):
        return SimpleNamespace(url=f"https://{host}/app/{cid}?x=1", title=AsyncMock(return_value=cid))
    target = page("gemini.google.com", "abc")
    groups = {"acct_1":[page("gemini.google.com", "abcd"), page("gemini.google.com.fake", "abc")],
              "acct_2":[target]}
    pool.pages = AsyncMock(side_effect=groups.get)
    cfg.agents["Z"] = {"conversation_id":"abc"}
    assert [r["conversation_id"] for r in await pool.discover_sessions()] == ["abcd", "abc"]
    assert await pool.locate("Z") == (R.READY, target)
    groups["acct_2"] = []
    assert (await pool.locate("Z"))[0] == R.SESSION_OFFLINE
