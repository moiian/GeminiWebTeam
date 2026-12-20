from unittest.mock import AsyncMock, Mock
import pytest
from gemini_mesh.adapters.gemini_web import GeminiWeb, R, Unconfirmed


@pytest.mark.parametrize("second", [R.BUSY_INPUT_NOT_EMPTY, R.BUSY_GENERATING, R.BUSY_MCP_PENDING])
async def test_second_gate(cfg, second):
    cfg.ready_double_check_delay_sec = .001
    page = Mock()
    pool = Mock(cfg=cfg, locate=AsyncMock(return_value=(R.READY, page)))
    web = GeminiWeb(pool)
    web.probe = AsyncMock(side_effect=[(R.READY, Mock()), (second, None)])
    assert (await web.deliver("Z", "text")).status == second
    page.keyboard.insert_text.assert_not_called()


PAYLOAD = "[GEMINI-MESH MESSAGE]\nid: MSG-TEST-0001\n\n第一行\n第二行 a b"


def editor(cfg, actual, busy=None, draft=""):
    page, node, button = Mock(), AsyncMock(), AsyncMock()
    page.keyboard.insert_text = AsyncMock()
    page.locator.return_value.all = AsyncMock(side_effect=[[button], [], []])
    node.evaluate.side_effect = [draft, actual, ""]
    web = GeminiWeb(Mock(cfg=cfg))
    web.checked = AsyncMock(return_value=(R.READY, page, node))
    web.identity = Mock(return_value=R.READY)
    web.busy = AsyncMock(return_value=busy)
    return web, page, node, button


async def test_quill_formatting_clicks_send(cfg):
    actual = "  [GEMINI-MESH MESSAGE]\r\n\r\n id: MSG-TEST-0001 \r第一行\n\n  \n第二行 a\xa0b  \n"
    web, page, node, button = editor(cfg, actual)
    assert (await web.deliver("Z", PAYLOAD)).ok
    page.keyboard.insert_text.assert_awaited_once_with(PAYLOAD)
    button.click.assert_awaited_once()
    node.press.assert_not_awaited()


@pytest.mark.parametrize("actual,busy,reason", [
    (PAYLOAD.replace("0001", "0002"), None, "消息 ID 不一致"),
    (PAYLOAD.replace("第一行", "第七行"), None, "第 3 个非空行内容不一致"),
    (PAYLOAD.replace("a b", "ab"), None, "内容不一致"),
    (PAYLOAD + "\n额外草稿", None, "非空行数不一致"),
    ("\r\n ", None, "输入框读回为空"),
    (PAYLOAD, R.BUSY_MCP_PENDING, "BUSY_MCP_PENDING"),
    (PAYLOAD, R.BUSY_GENERATING, "BUSY_GENERATING"),
])
async def test_reject_injection(cfg, caplog, actual, busy, reason):
    web, _, node, button = editor(cfg, actual, busy)
    with pytest.raises(Unconfirmed, match=reason):
        await web.deliver("Z", PAYLOAD)
    button.click.assert_not_awaited()
    node.press.assert_not_awaited()
    assert f"expected_len={len(PAYLOAD)} actual_len={len(actual)}" in caplog.text
    assert reason in caplog.text and "第二行" not in caplog.text


async def test_draft_after_focus_is_untouched(cfg):
    web, page, node, button = editor(cfg, PAYLOAD, draft="我的草稿")
    assert (await web.deliver("Z", PAYLOAD)).status == R.BUSY_INPUT_NOT_EMPTY
    page.keyboard.insert_text.assert_not_awaited()
    node.fill.assert_not_awaited()
    button.click.assert_not_awaited()
    node.press.assert_not_awaited()
