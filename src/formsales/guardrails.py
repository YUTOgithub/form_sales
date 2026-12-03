from __future__ import annotations

import re

CAPTCHA_RE = re.compile(
    r"g-recaptcha|recaptcha|h-captcha|hcaptcha|cf-turnstile|turnstile|captcha|data-sitekey",
    re.I,
)
OPTOUT_WORDS = ("停止", "お断り", "断り", "拒否", "不要")


class StopRun(Exception):
    """全体停止の条件（HTTPエラー率超過など）。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text)


def find_refusal(text: str, phrases: list[str]) -> str | None:
    """営業お断り等の文言があれば、その文言を返す。"""
    norm = _norm(text)
    for p in phrases:
        if _norm(p) in norm:
            return p
    return None


def detect_captcha(html: str) -> bool:
    return bool(CAPTCHA_RE.search(html))


def is_optout_reply(value: str) -> bool:
    """シートの「返信有無」列の手入力が、配信停止・お断りの依頼を意味するか。"""
    return any(w in (value or "") for w in OPTOUT_WORDS)


class ErrorRateMonitor:
    """HTTPエラー率を監視。最小サンプル数以上で閾値超過なら StopRun。"""

    def __init__(self, threshold: float = 0.10, min_samples: int = 10):
        self.threshold = threshold
        self.min_samples = min_samples
        self.total = 0
        self.errors = 0

    @property
    def rate(self) -> float:
        return self.errors / self.total if self.total else 0.0

    def record(self, ok: bool) -> None:
        self.total += 1
        if not ok:
            self.errors += 1
        if self.total >= self.min_samples and self.rate > self.threshold:
            raise StopRun(
                f"http_error_rate_over_10pct（{self.errors}/{self.total} = {self.rate:.0%}）"
            )
