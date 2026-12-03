import random
from datetime import date, datetime, timedelta

import pytest

from formsales.composer import compose
from formsales.config import (JST, AppConfig, Sender, dummy_sender, effective_daily_limit,
                              live_blockers, load_config, ROOT)
from formsales.form_finder import SiteAnalysis, analyze_site
from formsales.guardrails import (ErrorRateMonitor, StopRun, detect_captcha, find_refusal,
                                  is_optout_reply)
from formsales.fetcher import Page
from formsales.leads import make_lead
from formsales.logstore import merge_rows
from formsales.scheduler import Pacer
from formsales.sender import LiveNotAllowed, build_values, submit_form

CFG = load_config(ROOT / "config" / "config.json")

FORM_OK = """<html><head><title>山田税理士事務所 | 東京</title>
<meta name="description" content="相続税と法人税の相談"></head><body>
<p>相続税・法人税・確定申告に対応。所員3名。〒100-0001 東京都千代田区1-1-1</p>
<form action="/send" method="post">
<label for="a">お名前 *</label><input name="your-name" id="a" required>
<input name="your-email" type="email" required>
<input name="tel" type="tel">
<input name="subject">
<textarea name="msg" required></textarea>
<input type="checkbox" name="privacy" required> 個人情報の取り扱いに同意
<input type="submit"></form></body></html>"""


class FakeFetcher:
    def __init__(self, pages):
        self.pages = pages

    def get(self, url):
        return self.pages.get(url, Page(url, 404, ""))


def analyze(html, extra=None):
    pages = {"https://x.test/": Page("https://x.test/", 200, html)}
    pages.update(extra or {})
    return analyze_site(FakeFetcher(pages), make_lead("x", "https://x.test/"), CFG)


# ---- 日次上限 ----
def test_daily_limit_clamped_before_ramp():
    cfg = CFG.model_copy(deep=True)
    cfg.daily_limit.current = 100
    d0 = date(2026, 1, 1)
    assert effective_daily_limit(cfg, d0, date(2026, 1, 3)) == 50
    assert effective_daily_limit(cfg, d0, date(2026, 1, 8)) == 100
    cfg.daily_limit.current = 500
    assert effective_daily_limit(cfg, d0, date(2026, 2, 1)) == 100


# ---- ペース制御 ----
def test_pacer_delay_and_limit():
    p = Pacer(300, 60, 180, random.Random(1))
    now = datetime(2026, 1, 1, 9, tzinfo=JST)
    plans = p.plan([f"d{i}.jp" for i in range(5)], now, {}, 3)
    assert plans[3] is None and plans[4] is None
    ts = [now] + plans[:3]
    for a, b in zip(ts, ts[1:]):
        assert 60 <= (b - a).total_seconds() <= 180


def test_pacer_domain_interval():
    p = Pacer(300, 60, 180, random.Random(1))
    now = datetime(2026, 1, 1, 9, tzinfo=JST)
    last = {"a.jp": now - timedelta(seconds=100)}
    assert p.delay("a.jp", now, last) >= 200  # 300-100


# ---- ガードレール ----
def test_refusal_and_captcha_and_optout():
    assert find_refusal("当事務所は 営業 お断り です", CFG.guardrails.skip_if_page_contains)
    assert find_refusal("通常のページ", CFG.guardrails.skip_if_page_contains) is None
    assert detect_captcha('<div class="g-recaptcha"></div>')
    assert is_optout_reply("配信停止依頼") and not is_optout_reply("返信あり")


def test_error_rate_monitor():
    m = ErrorRateMonitor(0.10, 10)
    for _ in range(9):
        m.record(True)
    m.record(False)  # 1/10 = 10% → 超過ではない
    with pytest.raises(StopRun):
        m.record(False)  # 2/11


def test_error_rate_needs_min_samples():
    m = ErrorRateMonitor(0.10, 10)
    m.record(False)  # 少数では停止しない


# ---- フォーム検出 ----
def test_form_detected_and_fillable():
    a = analyze(FORM_OK)
    assert a.status == "ok" and a.form
    roles = {f.role for f in a.form.fields}
    assert {"name", "email", "phone", "subject", "message", "consent"} <= roles
    assert a.employees == 3 and "相続税" in a.services and "東京都" in a.address
    assert a.office_name == "山田税理士事務所"


def test_no_form_skipped():
    a = analyze("<html><body>お問い合わせは電話で</body></html>")
    assert a.status == "skip" and "no_form_found" in a.reason


def test_captcha_stops_item():
    a = analyze(FORM_OK.replace("<input type=\"submit\">", '<div class="g-recaptcha"></div>'))
    assert a.status == "stop" and "captcha" in a.reason


def test_refusal_skips():
    a = analyze(FORM_OK + "<p>営業目的のご連絡はお断りします</p>")
    assert a.status == "skip" and "営業目的" in a.reason


def test_too_large_skipped_and_unknown_included():
    a = analyze(FORM_OK.replace("所員3名", "所員12名"))
    assert a.status == "skip" and "規模" in a.reason
    b = analyze(FORM_OK.replace("所員3名", ""))
    assert b.status == "ok" and b.employees is None and b.notes


def test_required_select_unfillable():
    html = FORM_OK.replace("<textarea", '<select name="kind" required><option>a</option></select><textarea')
    a = analyze(html)
    assert a.status == "skip" and "自動入力できない" in a.reason


def test_contact_page_followed():
    home = "<html><body><a href='/contact'>お問い合わせ</a>所員2名</body></html>"
    a = analyze(home, {"https://x.test/contact": Page("https://x.test/contact", 200, FORM_OK)})
    assert a.status == "ok" and a.form.page_url == "https://x.test/contact"


# ---- 文面 ----
def test_compose_within_limit_and_fallback():
    from formsales.config import load_template
    tmpl, dummy = load_template(CFG)
    assert dummy  # 本番テンプレート未作成
    a = SiteAnalysis(lead=make_lead("x", "https://x.test/"), office_name="山田税理士事務所",
                     services=["相続税", "法人税"])
    msg, used = compose(CFG, a, dummy_sender(), tmpl, None)
    assert not used and len(msg) <= 800 and "相続税" in msg and "{" not in msg


def test_compose_rejects_oversized_template():
    a = SiteAnalysis(lead=make_lead("x", "https://x.test/"))
    with pytest.raises(ValueError):
        compose(CFG, a, dummy_sender(), "あ" * 790 + "{personalized}", None)


class FakeGemini:
    """google-genai の client.models.generate_content を模倣。"""
    def __init__(self, text):
        self.calls = []
        outer = self

        class _Models:
            @staticmethod
            def generate_content(**kw):
                outer.calls.append(kw)
                class R: pass
                R.text = text
                return R()
        self.models = _Models()


def test_ai_overlong_is_cut_or_falls_back():
    from formsales.config import load_template
    tmpl, _ = load_template(CFG)
    a = SiteAnalysis(lead=make_lead("x", "https://x.test/"), services=["相続税"])
    msg, used = compose(CFG, a, dummy_sender(), tmpl, FakeGemini("あ" * 2000))
    assert len(msg) <= 800 and not used  # 句点なしの長文は破棄→定型文


# ---- live ガード ----
def test_sender_cannot_submit_in_dry_run():
    with pytest.raises(LiveNotAllowed):
        submit_form(None, {}, mode="dry_run")


def test_live_blockers(monkeypatch):
    monkeypatch.delenv("ALLOW_LIVE", raising=False)
    cfg = CFG.model_copy(deep=True)
    cfg.sender = Sender()
    probs = live_blockers(cfg)
    assert len(probs) == 3  # ALLOW_LIVE・送信者情報・本番文面


# ---- ログ ----
def test_merge_preserves_human_columns_and_sent_rows():
    old = [{"サイトURL": "https://a/", "ステータス": "dry_run", "返信有無": "停止依頼", "規約確認": "確認済"},
           {"サイトURL": "https://b/", "ステータス": "送信済み", "送信文面": "原本"}]
    new = [{"サイトURL": "https://a/", "ステータス": "dry_run", "送信文面": "新"},
           {"サイトURL": "https://b/", "ステータス": "dry_run", "送信文面": "上書き不可"},
           {"サイトURL": "https://c/", "ステータス": "dry_run"}]
    t = merge_rows(old, new)
    assert t[0]["返信有無"] == "停止依頼" and t[0]["規約確認"] == "確認済" and t[0]["送信文面"] == "新"
    assert t[1]["ステータス"] == "送信済み" and t[1]["送信文面"] == "原本"
    assert t[2]["規約確認"] == "未確認"


def test_build_values():
    a = analyze(FORM_OK)
    vals = build_values(a.form, dummy_sender(), "本文")
    assert vals['[name="msg"]'] == "本文" and vals['[name="your-email"]'] == "dummy@example.com"


def test_gemini_used_and_prompt_is_partnership():
    from formsales.composer import SYSTEM, DEFAULT_MODEL
    from formsales.config import load_template
    tmpl, _ = load_template(CFG)
    a = SiteAnalysis(lead=make_lead("x", "https://x.test/"), office_name="山田税理士事務所", services=["相続税"])
    fake = FakeGemini("相続税のご支援に力を入れておられる点を拝見し、ご連絡いたしました。")
    msg, used = compose(CFG, a, dummy_sender(), tmpl, fake)
    assert used and "相続税のご支援" in msg and len(msg) <= 800
    call = fake.calls[0]
    assert call["model"] == DEFAULT_MODEL == "gemini-2.5-flash"
    assert "売り込み" in SYSTEM and "パートナー" in SYSTEM


def test_dummy_template_is_partner_proposal_with_url():
    from formsales.config import load_template
    tmpl, _ = load_template(CFG)
    a = SiteAnalysis(lead=make_lead("x", "https://x.test/"))
    msg, _ = compose(CFG, a, dummy_sender(), tmpl, None)
    assert "パートナー" in msg and "https://example.com/" in msg and "ご連絡いたしません" in msg
    assert "{" not in msg


def test_sender_url_required_for_live():
    s = Sender(company="株式会社テスト", name="田中", email="a@test.jp", phone="03-0000-0000",
               url="https://test.jp/")
    assert not s.is_placeholder()
    s.url = "TBD"
    assert s.is_placeholder()
    assert dummy_sender().is_placeholder()  # ダミーのままでは live 不可
