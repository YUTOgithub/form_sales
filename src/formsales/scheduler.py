from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Optional


class Pacer:
    """送信ごとのランダム待機（min〜max秒）と、同一ドメイン最短間隔を両立させる。"""

    def __init__(self, domain_interval: int, delay_min: int, delay_max: int,
                 rng: random.Random | None = None):
        self.domain_interval = domain_interval
        self.delay_min = delay_min
        self.delay_max = delay_max
        self.rng = rng or random.Random()

    def delay(self, domain: str, now: datetime, domain_last: dict[str, datetime]) -> float:
        """次の送信までの待機秒数。"""
        base = self.rng.uniform(self.delay_min, self.delay_max)
        last = domain_last.get(domain)
        if last is None:
            return base
        remaining = (last + timedelta(seconds=self.domain_interval) - now).total_seconds()
        return max(base, remaining)

    def plan(self, domains: list[str], start: datetime, domain_last: dict[str, datetime],
             limit: int) -> list[Optional[datetime]]:
        """各件の送信予定時刻。日次上限を超える分は None（本日は対象外）。"""
        last = dict(domain_last)
        t = start
        out: list[Optional[datetime]] = []
        for i, d in enumerate(domains):
            if i >= max(limit, 0):
                out.append(None)
                continue
            t = t + timedelta(seconds=self.delay(d, t, last))
            last[d] = t
            out.append(t)
        return out
