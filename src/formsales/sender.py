"""フォーム入力・送信。dry_run では送信処理に一切到達しない（先頭で例外）。"""
from __future__ import annotations

import re

from .config import Sender
from .form_finder import FormInfo
from .guardrails import detect_captcha


class LiveNotAllowed(Exception):
    pass


class CaptchaDetected(Exception):
    pass


def build_values(form: FormInfo, sender: Sender, message: str) -> dict[str, str]:
    """フォーム項目(locator) → 入力値。"""
    by_role = {
        "name": sender.name, "kana": sender.name_kana, "company": sender.company,
        "email": sender.email, "email_confirm": sender.email, "phone": sender.phone,
        "subject": f"パートナーのご相談（{sender.company}）", "message": message,
    }
    return {f.locator: by_role[f.role] for f in form.fields if f.role in by_role and by_role[f.role]}


def submit_form(form: FormInfo, values: dict[str, str], *, mode: str, timeout_ms: int = 20000) -> str:
    """live のときだけ実際に送信する。戻り値は結果メモ。"""
    if mode != "live":
        raise LiveNotAllowed("dry_run では送信できません")
    from playwright.sync_api import sync_playwright  # 遅延import（dry_runでは不要）

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(form.page_url, timeout=timeout_ms)
            if detect_captcha(page.content()):
                raise CaptchaDetected(form.page_url)
            root = page.locator("form").nth(form.form_index)
            for loc, val in values.items():
                root.locator(loc).first.fill(val)
            for f in form.fields:
                if f.role == "consent":
                    root.locator(f.locator).first.check()
            root.locator("[type=submit], button:not([type=button])").first.click()
            page.wait_for_load_state("networkidle", timeout=timeout_ms)
            # 確認画面がある場合は、送信ボタンをもう一度押す（ベストエフォート）
            if not page.locator("textarea").count():
                btn = page.get_by_role("button", name=re.compile("送信|submit", re.I))
                if btn.count():
                    btn.first.click()
                    page.wait_for_load_state("networkidle", timeout=timeout_ms)
            body = page.inner_text("body")
            if re.search(r"ありがとう|完了|送信しました|受け付けました|thank", body, re.I):
                return "送信完了を確認"
            return "送信操作を実行（完了表示は未確認）"
        finally:
            browser.close()
