from __future__ import annotations

import csv
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .config import AppConfig
from .state import State

PREFECTURES = [
    "北海道", "青森県", "岩手県", "宮城県", "秋田県", "山形県", "福島県", "茨城県", "栃木県",
    "群馬県", "埼玉県", "千葉県", "東京都", "神奈川県", "新潟県", "富山県", "石川県", "福井県",
    "山梨県", "長野県", "岐阜県", "静岡県", "愛知県", "三重県", "滋賀県", "京都府", "大阪府",
    "兵庫県", "奈良県", "和歌山県", "鳥取県", "島根県", "岡山県", "広島県", "山口県", "徳島県",
    "香川県", "愛媛県", "高知県", "福岡県", "佐賀県", "長崎県", "熊本県", "大分県", "宮崎県",
    "鹿児島県", "沖縄県",
]
CSE_URL = "https://www.googleapis.com/customsearch/v1"


class SearchError(Exception):
    pass


@dataclass
class Lead:
    name: str
    site_url: str  # ルートURL
    domain: str
    snippet: str = ""


def normalize_site(url: str) -> tuple[str, str]:
    p = urlparse(url if "://" in url else "https://" + url)
    host = p.netloc.lower()
    domain = host[4:] if host.startswith("www.") else host
    return f"{p.scheme}://{host}/", domain


def make_lead(name: str, url: str, snippet: str = "") -> Lead:
    root, domain = normalize_site(url)
    return Lead(name=name.strip(), site_url=root, domain=domain, snippet=snippet)


def _excluded(domain: str, excl: list[str]) -> bool:
    return any(domain == e or domain.endswith("." + e) for e in excl)


def load_leads_file(path: Path) -> list[Lead]:
    """CSV（列: 事務所名/name, サイトURL/site_url）からリードを読み込む。"""
    leads: dict[str, Lead] = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            name = row.get("事務所名") or row.get("name") or ""
            url = row.get("サイトURL") or row.get("site_url") or ""
            if url:
                lead = make_lead(name, url)
                leads.setdefault(lead.domain, lead)
    return list(leads.values())


def build_queries(cfg: AppConfig, state: State) -> list[str]:
    n = cfg.search.queries_per_run
    start = state.query_cursor % len(PREFECTURES)
    prefs = [PREFECTURES[(start + i) % len(PREFECTURES)] for i in range(n)]
    return [f"{p} 税理士事務所 個人 お問い合わせ" for p in prefs]


def search_leads(cfg: AppConfig, state: State, client: httpx.Client | None = None) -> list[Lead]:
    key = os.environ.get("GOOGLE_CSE_API_KEY")
    cx = os.environ.get("GOOGLE_CSE_ID")
    if not key or not cx:
        raise SearchError("GOOGLE_CSE_API_KEY / GOOGLE_CSE_ID が未設定です（--leads-file でも実行できます）")
    client = client or httpx.Client(timeout=cfg.http.timeout_sec)
    leads: dict[str, Lead] = {}
    for q in build_queries(cfg, state):
        for page in range(cfg.search.pages_per_query):
            r = client.get(CSE_URL, params={
                "key": key, "cx": cx, "q": q, "num": 10, "start": page * 10 + 1,
                "lr": "lang_ja", "gl": "jp",
            })
            if r.status_code != 200:
                raise SearchError(f"Google CSE エラー HTTP {r.status_code}: {r.text[:200]}")
            for it in r.json().get("items", []):
                title, link = it.get("title", ""), it.get("link", "")
                snippet = it.get("snippet", "")
                if not any(k in title + snippet for k in ("税理士", "会計事務所")):
                    continue
                lead = make_lead(title, link, snippet)
                if _excluded(lead.domain, cfg.search.exclude_domains):
                    continue
                leads.setdefault(lead.domain, lead)
    return list(leads.values())
