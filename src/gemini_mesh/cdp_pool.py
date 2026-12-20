import asyncio
import re
from collections import defaultdict
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, Error
from .adapters.base import ReadyStatus as R


class Pool:
    def __init__(self, cfg):
        self.cfg = cfg
        self.browsers = {}
        self.locks = defaultdict(asyncio.Lock)
        self.errors = {}

    async def __aenter__(self):
        self.driver = await async_playwright().start()
        return self

    async def __aexit__(self, *args):
        await self.driver.stop()
        self.browsers.clear()

    async def pages(self, key):
        async with self.locks[key]:
            browser = self.browsers.get(key)
            if not browser or not browser.is_connected():
                e = self.cfg.endpoints[key]
                try:
                    browser = await self.driver.chromium.connect_over_cdp(
                        f"http://{e['host']}:{e['port']}", timeout=4000)
                except (Error, OSError) as exc:
                    self.errors[key] = str(exc).splitlines()[0]
                    return None
                self.errors.pop(key, None)
                self.browsers[key] = browser
            return [p for ctx in browser.contexts for p in ctx.pages if not p.is_closed()]

    def identify(self, page):
        url = urlsplit(page.url)
        if url.scheme == "https" and url.hostname in self.cfg.selectors["url_host_hints"]:
            match = re.fullmatch(r"/(?:u/\d+/)?app/([\w-]+)/?", url.path)
            if match:
                return match[1]

    def login(self, page):
        return urlsplit(page.url).hostname in self.cfg.selectors["login_url_hints"]

    async def collect(self, keys):
        keys = list(keys)
        return dict(zip(keys, await asyncio.gather(*(self.pages(k) for k in keys))))

    async def discover_sessions(self):
        results = []
        for key, pages in (await self.collect(self.cfg.endpoints)).items():
            for p in pages or []:
                cid = self.identify(p)
                if cid:
                    try:
                        title = await asyncio.wait_for(p.title(), 3)
                    except (TimeoutError, Error):
                        title = ""
                    results.append(dict(endpoint_id=key, conversation_id=cid, url=p.url, title=title))
        return results

    async def locate(self, agent):
        a = self.cfg.agents[agent]
        keys = [a["endpoint_id"]] if a.get("endpoint_id") else self.cfg.endpoints
        groups = await self.collect(keys)
        pages = [p for group in groups.values() for p in group or []]
        matches = [p for p in pages if self.identify(p) == a["conversation_id"]]
        if len(matches) == 1:
            return R.READY, matches[0]
        if not matches and any(map(self.login, pages)):
            return R.AUTH_REQUIRED, None
        if all(g is None for g in groups.values()):
            return R.INSTANCE_OFFLINE, None
        return R.SESSION_OFFLINE, None
