from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from .config import AppConfig
from .guardrails import ErrorRateMonitor


class RobotsDisallowed(Exception):
    pass


@dataclass
class Page:
    url: str
    status: int  # 0 = 通信エラー
    text: str


class SiteFetcher:
    """robots.txt を尊重し、HTTP結果をエラー率モニターへ記録する。"""

    def __init__(self, cfg: AppConfig, monitor: ErrorRateMonitor, client: httpx.Client | None = None):
        self.cfg = cfg
        self.monitor = monitor
        self.client = client or httpx.Client(
            headers={"User-Agent": cfg.http.user_agent},
            timeout=cfg.http.timeout_sec, follow_redirects=True,
        )
        self._robots: dict[str, RobotFileParser | None] = {}

    def allowed(self, url: str) -> bool:
        p = urlparse(url)
        origin = f"{p.scheme}://{p.netloc}"
        if origin not in self._robots:
            rp: RobotFileParser | None = RobotFileParser()
            try:
                r = self.client.get(origin + "/robots.txt")
                if r.status_code == 200:
                    rp.parse(r.text.splitlines())
                else:
                    rp = None  # robots.txt なし → 許可
            except httpx.HTTPError:
                rp = None
            self._robots[origin] = rp
        rp = self._robots[origin]
        return True if rp is None else rp.can_fetch(self.cfg.http.user_agent, url)

    def get(self, url: str) -> Page:
        if not self.allowed(url):
            raise RobotsDisallowed(url)
        try:
            r = self.client.get(url)
            page = Page(url=str(r.url), status=r.status_code, text=r.text)
            self.monitor.record(r.status_code < 400)
            return page
        except httpx.HTTPError:
            self.monitor.record(False)
            return Page(url=url, status=0, text="")
