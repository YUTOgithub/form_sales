from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[2]
JST = timezone(timedelta(hours=9))
PLACEHOLDER_MARKERS = ("TBD", "ダミー", "DUMMY")


class DailyLimit(BaseModel):
    initial: int = 50
    max: int = 100
    current: Optional[int] = None  # 手動で引き上げる値。ramp_days 経過前は initial に制限される
    ramp_days: int = 7


class SendDelay(BaseModel):
    min: int = 60
    max: int = 180


class Target(BaseModel):
    industry: str = "税理士事務所"
    size: str = ""
    region: str = "全国"
    max_employees: int = 5


class Search(BaseModel):
    queries_per_run: int = 5
    pages_per_query: int = 2
    exclude_domains: list[str] = Field(default_factory=list)


class Message(BaseModel):
    personalization: str = "ai"
    max_length: int = 800
    base_template: str = "config/template.txt"
    personalize_from: list[str] = Field(default_factory=list)


class Sender(BaseModel):
    company: str = "TBD"
    name: str = "TBD"
    email: str = "TBD"
    phone: str = "TBD"
    url: str = "TBD"
    name_kana: str = ""

    def is_placeholder(self) -> bool:
        vals = [self.company, self.name, self.email, self.phone, self.url]
        return any((not v) or any(m in v for m in PLACEHOLDER_MARKERS) for v in vals)


class Guardrails(BaseModel):
    skip_if_page_contains: list[str] = Field(default_factory=list)
    stop_conditions: list[str] = Field(default_factory=list)
    terms_check: str = "manual_column"
    captcha_action: str = "stop_item"  # stop_item: その事務所のみ停止 / stop_run: 全体停止


class Http(BaseModel):
    timeout_sec: float = 15
    user_agent: str = "form-sales-research-bot/1.0"
    error_rate_threshold: float = 0.10
    error_rate_min_samples: int = 10


class Log(BaseModel):
    storage: str = "google_sheets"
    title: str = "form-sales-log"
    fields: list[str] = Field(default_factory=list)


class AppConfig(BaseModel):
    project: str = ""
    version: str = "1.0"
    mode: str = "dry_run"
    send_mode: str = "auto_with_guardrails"
    daily_limit: DailyLimit = DailyLimit()
    min_interval_sec_per_domain: int = 300
    send_delay_sec: SendDelay = SendDelay()
    target: Target = Target()
    lead_source: str = "web_search"
    lead_fields: list[str] = Field(default_factory=list)
    search: Search = Search()
    message: Message = Message()
    sender: Sender = Sender()
    guardrails: Guardrails = Guardrails()
    http: Http = Http()
    log: Log = Log()


def load_dotenv(path: Path | None = None) -> None:
    """依存を増やさない簡易 .env ローダー（既存の環境変数は上書きしない）。"""
    path = path or ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def load_config(path: Path | str) -> AppConfig:
    load_dotenv()
    cfg = AppConfig(**json.loads(Path(path).read_text(encoding="utf-8")))
    env_map = {
        "company": "SENDER_COMPANY", "name": "SENDER_NAME", "email": "SENDER_EMAIL",
        "phone": "SENDER_PHONE", "url": "SENDER_URL", "name_kana": "SENDER_NAME_KANA",
    }
    for attr, env in env_map.items():
        if os.environ.get(env):
            setattr(cfg.sender, attr, os.environ[env])
    if cfg.mode not in ("dry_run", "live"):
        raise ValueError(f"mode は dry_run か live のみ: {cfg.mode}")
    return cfg


def effective_daily_limit(cfg: AppConfig, first_run: date, today: date) -> int:
    """初回実行から ramp_days 経過前は initial に固定。経過後は current（最大 max）まで。"""
    dl = cfg.daily_limit
    requested = dl.current if dl.current is not None else dl.initial
    if (today - first_run).days < dl.ramp_days:
        return min(requested, dl.initial)
    return min(requested, dl.max)


def dummy_sender() -> Sender:
    return Sender(
        company="【ダミー】サンプル株式会社", name="【ダミー】山田 太郎",
        email="dummy@example.com", phone="000-0000-0000",
        url="https://example.com/", name_kana="ダミー タロウ",
    )


def template_path(cfg: AppConfig) -> Path:
    return ROOT / cfg.message.base_template


def load_template(cfg: AppConfig) -> tuple[str, bool]:
    """(本文, ダミーか)。本番用が無い/TBDを含む場合は dry_run 用ダミーを返す。"""
    p = template_path(cfg)
    if p.exists():
        text = p.read_text(encoding="utf-8")
        if not any(m in text for m in PLACEHOLDER_MARKERS):
            return text, False
    return (ROOT / "config" / "template.dummy.txt").read_text(encoding="utf-8"), True


def live_blockers(cfg: AppConfig) -> list[str]:
    """本番送信を妨げる未充足条件を返す。空なら live 可能。"""
    problems = []
    if os.environ.get("ALLOW_LIVE", "").lower() != "yes":
        problems.append("環境変数 ALLOW_LIVE=yes が未設定")
    if cfg.sender.is_placeholder():
        problems.append("送信者情報（会社名・氏名・メール・電話・会社サイトURL）が TBD/未設定")
    _, is_dummy = load_template(cfg)
    if is_dummy:
        problems.append(f"本番用ベース文面 {cfg.message.base_template} が未作成、または TBD/ダミーを含む")
    return problems


def now_jst() -> datetime:
    return datetime.now(JST)
