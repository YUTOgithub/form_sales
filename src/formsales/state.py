from __future__ import annotations

import json
import os
from datetime import date, datetime
from pathlib import Path

from .config import JST


class State:
    """日次カウント・ドメイン別最終送信・送信禁止ドメインなどを data/state.json に保存。"""

    def __init__(self, path: Path, data: dict | None = None):
        self.path = path
        d = data or {}
        self.first_run: str | None = d.get("first_run")
        self.live_sent: dict[str, int] = d.get("live_sent", {})
        self.domain_last: dict[str, str] = d.get("domain_last", {})
        self.blocked: set[str] = set(d.get("blocked", []))
        self.done: set[str] = set(d.get("done", []))
        self.query_cursor: int = d.get("query_cursor", 0)
        self.sheet_id: str | None = d.get("sheet_id")

    @classmethod
    def load(cls, path: Path) -> "State":
        if path.exists():
            return cls(path, json.loads(path.read_text(encoding="utf-8")))
        return cls(path)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "first_run": self.first_run, "live_sent": self.live_sent,
            "domain_last": self.domain_last, "blocked": sorted(self.blocked),
            "done": sorted(self.done), "query_cursor": self.query_cursor,
            "sheet_id": self.sheet_id,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def ensure_first_run(self, today: date) -> date:
        if not self.first_run:
            self.first_run = today.isoformat()
        return date.fromisoformat(self.first_run)

    def sent_today(self, today: date) -> int:
        return self.live_sent.get(today.isoformat(), 0)

    def domain_last_dt(self) -> dict[str, datetime]:
        return {d: datetime.fromisoformat(v) for d, v in self.domain_last.items()}

    def record_live_send(self, domain: str, now: datetime) -> None:
        key = now.astimezone(JST).date().isoformat()
        self.live_sent[key] = self.live_sent.get(key, 0) + 1
        self.domain_last[domain] = now.isoformat()
        self.done.add(domain)

    def block(self, domain: str) -> None:
        self.blocked.add(domain)
