import asyncio
import logging
import re
from playwright.async_api import Error, TimeoutError as BrowserTimeout

from .base import BaseAgentAdapter, DeliveryResult, ReadyStatus as R


class Unconfirmed(Exception):
    """Submission may have occurred. Automatic replay is unsafe."""


async def visible(page, selectors):
    for selector in selectors:
        for node in await page.locator(selector).all():
            if await node.is_visible():
                return node


async def content(node):
    return await node.evaluate("""el => {
        const text = el.value ?? el.innerText ?? el.textContent ?? '';
        if (text.trim() || !el.isContentEditable) return text;
        const walk = document.createTreeWalker(el, NodeFilter.SHOW_ELEMENT);
        while (walk.nextNode()) {
            if (walk.currentNode.contentEditable === 'false') return '\\uFFFC';
        }
        return text;
    }""", timeout=2000)


INVISIBLE = str.maketrans("", "", "\u200b\u200c\u200d\ufeff\r")
MESSAGE_ID = re.compile(r"(?m)^\s*id:\s*([\w.-]+)")


def effective(text):
    return "".join(text.translate(INVISIBLE).split())


def validate_injection(agent, expected, actual, busy):
    wanted, observed = effective(expected), effective(actual)
    reasons = []
    if busy:
        reasons.append(f"页面变忙 {busy.name}")
    if not observed:
        reasons.append("输入框读回为空")
    elif len(observed) * 100 < len(wanted) * 85:
        reasons.append("有效长度不足 85%")
    # Identity prompts have no envelope. Only mesh envelopes carry a required ID.
    if expected.startswith("[GEMINI-MESH MESSAGE]"):
        match = MESSAGE_ID.search(expected.translate(INVISIBLE))
        if not match or not re.search(r"(?<![\w.-])id\s*:\s*" + re.escape(match[1]) +
                                      r"(?![\w.-])", actual.translate(INVISIBLE)):
            reasons.append("消息 ID 不一致")
    if reasons:
        detail = "，".join(reasons)
        logging.warning("注入校验失败 agent=%s expected_len=%d actual_len=%d "
                        "effective_expected=%d effective_actual=%d reason=%s "
                        "expected_head=%r expected_tail=%r actual_head=%r actual_tail=%r",
                        agent, len(expected), len(actual), len(wanted), len(observed), detail,
                        expected[:32], expected[-32:], actual[:32], actual[-32:])
        raise Unconfirmed(f"{detail}，请检查草稿")


class GeminiWeb(BaseAgentAdapter):
    def __init__(self, pool):
        self.pool, self.cfg = pool, pool.cfg
        self.s = self.cfg.selectors

    def identity(self, page, agent):
        if page.is_closed():
            return R.SESSION_OFFLINE
        if self.pool.login(page):
            return R.AUTH_REQUIRED
        if self.pool.identify(page) != self.cfg.agents[agent]["conversation_id"]:
            return R.SESSION_OFFLINE
        return R.READY

    async def busy(self, page):
        if await visible(page, self.s["busy_mcp_pending_selectors"]):
            return R.BUSY_MCP_PENDING
        if await visible(page, self.s["busy_generating_selectors"]):
            return R.BUSY_GENERATING

    async def probe(self, page, agent, allow_draft=False):
        state = self.identity(page, agent)
        if state != R.READY:
            return state, None
        ready = await asyncio.wait_for(page.evaluate("() => document.readyState"), 3)
        if ready not in ("interactive", "complete"):
            return R.SESSION_UNRESPONSIVE, None
        busy = await self.busy(page)
        if busy:
            return busy, None
        node = await visible(page, self.s["input_selectors"])
        if node is None or not await node.is_editable(timeout=2000):
            return R.SESSION_UNRESPONSIVE, None
        if not allow_draft and (await content(node)).strip():
            return R.BUSY_INPUT_NOT_EMPTY, None
        return self.identity(page, agent), node

    async def checked(self, agent, allow_draft=False):
        status, page = await self.pool.locate(agent)
        if page is None:
            return status, None, None
        try:
            async with asyncio.timeout(12 + self.cfg.ready_double_check_delay_sec):
                status, node = await self.probe(page, agent, allow_draft)
                if status == R.READY:
                    await asyncio.sleep(self.cfg.ready_double_check_delay_sec)
                    status, node = await self.probe(page, agent, allow_draft)
                return status, page, node
        except (TimeoutError, BrowserTimeout):
            return R.SESSION_UNRESPONSIVE, page, None
        except Error:
            if page.is_closed():
                return R.SESSION_OFFLINE, page, None
            raise

    async def check_ready(self, agent_id):
        return (await self.checked(agent_id))[0]

    async def _focus(self, agent, allow_draft):
        state, page, node = await self.checked(agent, allow_draft=allow_draft)
        if state != R.READY:
            return state, page, node, ""
        await node.focus(timeout=2000)
        draft = await content(node)
        state = self.identity(page, agent)
        if state == R.READY:
            state = await self.busy(page) or R.READY
        if state == R.READY and not allow_draft and draft.strip():
            state = R.BUSY_INPUT_NOT_EMPTY
        return state, page, node, draft

    async def clear_draft(self, agent):
        state, page, node, draft = await self._focus(agent, True)
        if state != R.READY:
            return DeliveryResult(False, state)
        if draft:
            await node.fill("", timeout=2500)
        state, _ = await self.probe(page, agent)
        return DeliveryResult(state == R.READY, state)

    async def _inject(self, page, node, text, append):
        if append:
            # Collapse without selecting/replacing the existing rich-text prefix.
            await node.evaluate("""el => {
                el.focus();
                if (typeof el.setSelectionRange === 'function') {
                    el.setSelectionRange(el.value.length, el.value.length);
                } else {
                    const range = document.createRange();
                    range.selectNodeContents(el);
                    range.collapse(false);
                    const sel = window.getSelection();
                    sel.removeAllRanges();
                    sel.addRange(range);
                }
            }""", timeout=2000)
            await page.keyboard.insert_text("\n" + text)
        elif self.cfg.inject_strategy == "fill":
            await node.fill(text, timeout=2500)
        elif self.cfg.inject_strategy == "clipboard_paste":
            await node.evaluate("""(el, text) => {
                const data = new DataTransfer()
                data.setData('text/plain', text)
                el.dispatchEvent(new ClipboardEvent('paste',
                    {clipboardData:data, bubbles:true, cancelable:true}))
            }""", text, timeout=2500)
        else:
            await page.keyboard.insert_text(text)

    async def deliver(self, agent_id, payload_text):
        append = self.cfg.agents[agent_id].get("allow_append_to_draft", False)
        return await self._send(agent_id, payload_text, append=append)

    async def force_send(self, agent, text, mode):
        if mode == "clear_and_resend":
            cleared = await self.clear_draft(agent)
            if not cleared.ok:
                return cleared
            return await self._send(agent, text)
        if mode == "append_and_send":
            return await self._send(agent, text, append=True)
        if mode == "submit_existing":
            return await self._send(agent, "", submit=True)
        raise ValueError("未知发送模式")

    async def _send(self, agent, text, *, append=False, submit=False):
        state, page, node, draft = await self._focus(agent, append or submit)
        if state != R.READY:
            return DeliveryResult(False, state)
        if submit and not effective(draft).strip("\ufffc"):
            return DeliveryResult(False, R.ERROR, "输入框没有可发送的草稿")
        try:
            async with asyncio.timeout(12):
                if not submit:
                    await self._inject(page, node, text, append and bool(draft))
                button = await visible(page, self.s["send_selectors"])
                busy = await self.busy(page)
                actual = await content(node)
                if submit:
                    if busy or not effective(actual) or draft != actual:
                        raise Unconfirmed("页面变忙或草稿已变化，未提交")
                else:
                    validate_injection(agent, text, actual, busy)
                if self.identity(page, agent) != R.READY:
                    raise Unconfirmed("目标会话已变化")
                if button:
                    await button.click(timeout=2500)
                else:
                    await node.press("Enter", timeout=2500)
                for _ in range(20):
                    await asyncio.sleep(.2)
                    if self.identity(page, agent) != R.READY:
                        break
                    if (await visible(page, self.s["busy_generating_selectors"])
                            or not effective(await content(node)).strip("\ufffc")):
                        return DeliveryResult(True, R.READY)
        except Unconfirmed:
            raise
        except Exception as exc:
            raise Unconfirmed("注入或提交期间失去确认") from exc
        raise Unconfirmed("未观察到已提交状态")
