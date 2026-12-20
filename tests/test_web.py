from unittest.mock import AsyncMock, Mock
import pytest
from gemini_mesh.adapters.gemini_web import GeminiWeb, R, Unconfirmed, validate_injection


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
    web.busy = AsyncMock(side_effect=[None, busy])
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
    ("id: MSG-TEST-0001", None, "有效长度不足"),
    (PAYLOAD.replace("0001", "00011"), None, "消息 ID 不一致"),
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
    assert reason in caplog.text and "actual_head=" in caplog.text and "actual_tail=" in caplog.text


async def test_draft_after_focus_is_untouched(cfg):
    web, page, node, button = editor(cfg, PAYLOAD, draft="我的草稿")
    assert (await web.deliver("Z", PAYLOAD)).status == R.BUSY_INPUT_NOT_EMPTY
    page.keyboard.insert_text.assert_not_awaited()
    node.fill.assert_not_awaited()
    button.click.assert_not_awaited()
    node.press.assert_not_awaited()


def test_loose_check_invisible_and_threshold():
    prefix = "[GEMINI-MESH MESSAGE]\nid: M1\n"
    n = len("".join(prefix.split()))
    expected = prefix + "a" * (100-n)
    actual = prefix.replace("M1", "M\u200b\u200c\u200d\ufeff1") + "\r\xa0 \n" + "b" * (85-n)
    validate_injection("A1", expected, actual, None)
    with pytest.raises(Unconfirmed, match="85%"):
        validate_injection("A1", expected, actual[:-1], None)
    validate_injection("A1", PAYLOAD, PAYLOAD.replace("第一行", "第七行").replace("a b", "ab"), None)
    validate_injection("A1", "身份词", "身份词", None)


async def test_clear_draft(cfg):
    web, page, node, button = editor(cfg, "", draft="残留")
    web.probe = AsyncMock(return_value=(R.READY, node))
    assert (await web.clear_draft("Z")).ok
    node.fill.assert_awaited_once_with("", timeout=2500)
    button.click.assert_not_awaited()


@pytest.mark.parametrize("busy", [R.BUSY_GENERATING, R.BUSY_MCP_PENDING])
async def test_no_draft_actions_when_busy(cfg, busy):
    web, page, node, button = editor(cfg, "", draft="保留")
    web.busy = AsyncMock(return_value=busy)
    for mode in ("clear_and_resend", "append_and_send", "submit_existing"):
        assert (await web.force_send("Z", PAYLOAD, mode)).status == busy
    node.fill.assert_not_awaited()
    page.keyboard.insert_text.assert_not_awaited()
    button.click.assert_not_awaited()


@pytest.mark.parametrize("automatic", [False, True])
async def test_preserve_prefix(cfg, automatic):
    cfg.inject_strategy = "fill"
    web, page, node, button = editor(cfg, "", draft="工具")
    node.evaluate.side_effect = ["工具", None, "工具\n"+PAYLOAD, ""]
    if automatic:
        cfg.agents["Z"]["allow_append_to_draft"] = True
        result = await web.deliver("Z", PAYLOAD)
    else:
        result = await web.force_send("Z", PAYLOAD, "append_and_send")
    assert result.ok
    assert "collapse(false)" in node.evaluate.await_args_list[1].args[0]
    page.keyboard.insert_text.assert_awaited_once_with("\n"+PAYLOAD)
    node.fill.assert_not_awaited()
    button.click.assert_awaited_once()


async def test_submit_does_not_inject(cfg):
    web, page, node, button = editor(cfg, PAYLOAD, draft=PAYLOAD)
    assert (await web.force_send("Z", "", "submit_existing")).ok
    page.keyboard.insert_text.assert_not_awaited()
    node.fill.assert_not_awaited()
    button.click.assert_awaited_once()


async def test_empty_submit_rejected(cfg):
    web, page, node, button = editor(cfg, "")
    assert not (await web.force_send("Z", "", "submit_existing")).ok
    button.click.assert_not_awaited()


async def test_clear_then_resend(cfg):
    web, page, node, button = editor(cfg, PAYLOAD)
    web.probe = AsyncMock(return_value=(R.READY,node))
    web.busy = AsyncMock(return_value=None)
    node.evaluate.side_effect = ["old", "", PAYLOAD, ""]
    assert (await web.force_send("Z", PAYLOAD, "clear_and_resend")).ok
    node.fill.assert_awaited_once_with("", timeout=2500)
    page.keyboard.insert_text.assert_awaited_once_with(PAYLOAD)
    button.click.assert_awaited_once()
