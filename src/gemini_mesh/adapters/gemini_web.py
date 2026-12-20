import asyncio
import logging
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
    return await node.evaluate("el => el.value ?? el.innerText ?? el.textContent", timeout=2000)


def normalized_lines(text):
    """Ignore Quill paragraph spacing without merging distinct content lines."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    return [line.strip() for line in text.split("\n") if line.strip()]


def validate_injection(agent, expected, actual, busy):
    wanted, observed = normalized_lines(expected), normalized_lines(actual)
    reasons = []
    if busy:
        reasons.append(f"页面变忙 {busy.name}")
    if not observed:
        reasons.append("输入框读回为空")
    elif len(wanted) != len(observed):
        reasons.append(f"非空行数不一致 {len(wanted)} -> {len(observed)}")
    for number, (left, right) in enumerate(zip(wanted, observed), 1):
        if left != right:
            reason = "消息 ID 不一致" if left.startswith("id:") else "内容不一致"
            reasons.append(f"第 {number} 个非空行{reason}")
            break
    if reasons:
        detail = "，".join(reasons)
        logging.warning("注入校验失败 agent=%s expected_len=%d actual_len=%d reason=%s",
                        agent, len(expected), len(actual), detail)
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

    async def probe(self, page, agent):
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
        if (await content(node)).strip():
            return R.BUSY_INPUT_NOT_EMPTY, None
        return self.identity(page, agent), node

    async def checked(self, agent):
        status, page = await self.pool.locate(agent)
        if page is None:
            return status, None, None
        try:
            async with asyncio.timeout(12 + self.cfg.ready_double_check_delay_sec):
                status, node = await self.probe(page, agent)
                if status == R.READY:
                    await asyncio.sleep(self.cfg.ready_double_check_delay_sec)
                    status, node = await self.probe(page, agent)
                return status, page, node
        except (TimeoutError, BrowserTimeout):
            return R.SESSION_UNRESPONSIVE, page, None
        except Error:
            if page.is_closed():
                return R.SESSION_OFFLINE, page, None
            raise

    async def check_ready(self, agent_id):
        return (await self.checked(agent_id))[0]

    async def deliver(self, agent_id, payload_text):
        status, page, node = await self.checked(agent_id)
        if status != R.READY:
            return DeliveryResult(False, status)
        await node.focus(timeout=2000)
        if (await content(node)).strip():
            return DeliveryResult(False, R.BUSY_INPUT_NOT_EMPTY)
        state = self.identity(page, agent_id)
        if state != R.READY:
            return DeliveryResult(False, state)
        try:
            async with asyncio.timeout(12):
                if self.cfg.inject_strategy == "fill":
                    await node.fill(payload_text, timeout=2500)
                elif self.cfg.inject_strategy == "clipboard_paste":
                    await node.evaluate("""(el, text) => {
                        const data = new DataTransfer()
                        data.setData('text/plain', text)
                        el.dispatchEvent(new ClipboardEvent('paste',
                            {clipboardData:data, bubbles:true, cancelable:true}))
                    }""", payload_text, timeout=2500)
                else:
                    await page.keyboard.insert_text(payload_text)
                button = await visible(page, self.s["send_selectors"])
                busy = await self.busy(page)
                actual = await content(node)
                validate_injection(agent_id, payload_text, actual, busy)
                if self.identity(page, agent_id) != R.READY:
                    raise Unconfirmed("目标会话已变化")
                if button:
                    await button.click(timeout=2500)
                else:
                    await node.press("Enter", timeout=2500)
                for _ in range(20):
                    await asyncio.sleep(.2)
                    if self.identity(page, agent_id) != R.READY:
                        break
                    if (await visible(page, self.s["busy_generating_selectors"])
                            or not (await content(node)).strip()):
                        return DeliveryResult(True, R.READY)
        except Unconfirmed:
            raise
        except Exception as exc:
            raise Unconfirmed("注入或提交期间失去确认") from exc
        raise Unconfirmed("未观察到已提交状态")
