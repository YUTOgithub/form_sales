from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from .config import AppConfig
from .fetcher import Page, RobotsDisallowed
from .guardrails import detect_captcha, find_refusal
from .leads import Lead

CONTACT_RE = re.compile(r"問い?合わ?せ|お問合|contact|inquiry|enquiry|相談", re.I)
EMP_RE = re.compile(r"(?:従業員|所員|スタッフ|職員|社員|税理士)[^\d\n]{0,8}?(\d{1,4})\s*(?:名|人)")
ADDR_RE = re.compile(r"(?:〒?\s*\d{3}-\d{4}\s*)?((?:北海道|東京都|京都府|大阪府|.{2,3}県)[^\s<>、。]{2,40})")
SERVICE_KEYWORDS = [
    "相続税", "法人税", "記帳代行", "決算", "確定申告", "創業支援", "融資", "会社設立",
    "事業承継", "経営コンサルティング", "資金調達", "クラウド会計", "freee", "マネーフォワード",
    "医療", "飲食", "資産税", "節税", "助成金", "補助金", "給与計算", "年末調整",
    "インボイス", "電子帳簿保存", "相続", "贈与", "不動産",
]
IGNORED_TYPES = {"hidden", "submit", "button", "image", "reset", "file", "search"}
CONSENT_KEYS = ("privacy", "agree", "consent", "同意", "個人情報", "プライバシー")


@dataclass
class FormField:
    name: str
    role: str  # name/kana/company/email/email_confirm/phone/subject/message/consent/other/select/radio/checkbox
    required: bool
    tag: str
    type: str
    label: str
    locator: str


@dataclass
class FormInfo:
    page_url: str
    action: str
    method: str
    form_index: int
    fields: list[FormField]
    has_captcha: bool

    @property
    def unfillable(self) -> list[str]:
        """自動入力できない必須項目（ラベル or name）。"""
        return [f.label or f.name for f in self.fields
                if f.required and f.role in ("other", "select", "radio", "checkbox")]

    @property
    def needs_kana(self) -> bool:
        return any(f.role == "kana" and f.required for f in self.fields)


@dataclass
class SiteAnalysis:
    lead: Lead
    office_name: str = ""
    status: str = "ok"  # ok | skip | stop
    reason: str = ""
    address: str = ""
    description: str = ""
    services: list[str] = field(default_factory=list)
    employees: int | None = None
    form: FormInfo | None = None
    notes: list[str] = field(default_factory=list)


def _label_text(el, form) -> str:
    id_ = el.get("id")
    if id_:
        lab = form.find("label", attrs={"for": id_})
        if lab:
            return lab.get_text(" ", strip=True)
    lab = el.find_parent("label")
    if lab:
        return lab.get_text(" ", strip=True)
    tr = el.find_parent("tr")
    if tr and tr.find("th"):
        return tr.find("th").get_text(" ", strip=True)
    dd = el.find_parent("dd")
    if dd:
        dt = dd.find_previous_sibling("dt")
        if dt:
            return dt.get_text(" ", strip=True)
    return ""


def classify(el, label: str) -> str | None:
    tag = el.name
    typ = (el.get("type") or "text").lower()
    if typ in IGNORED_TYPES:
        return None
    key = " ".join([el.get("name", ""), el.get("id", ""), el.get("placeholder", ""),
                    el.get("aria-label", ""), label]).lower()
    if typ == "checkbox":
        return "consent" if any(k in key for k in CONSENT_KEYS) else "checkbox"
    if typ == "radio":
        return "radio"
    if tag == "select":
        return "select"
    if tag == "textarea":
        return "message"
    if typ == "email" or "mail" in key or "メール" in key:
        return "email_confirm" if any(k in key for k in ("confirm", "確認", "re_", "re-", "retype")) else "email"
    if typ == "tel" or any(k in key for k in ("tel", "phone", "電話", "携帯")):
        return "phone"
    if any(k in key for k in ("kana", "furigana", "フリガナ", "ふりがな", "カナ")):
        return "kana"
    if any(k in key for k in ("company", "corp", "organization", "会社", "事務所", "法人", "御社", "貴社", "団体")):
        return "company"
    if any(k in key for k in ("subject", "title", "件名", "題名", "タイトル")):
        return "subject"
    if any(k in key for k in ("name", "氏名", "お名前", "名前", "担当")):
        return "name"
    return "other"


def _is_required(el, label: str) -> bool:
    classes = " ".join(el.get("class", []))
    return (el.has_attr("required") or el.get("aria-required") == "true"
            or "required" in classes or "必須" in label or "*" in label)


def _locator(el) -> str:
    if el.get("name"):
        return f'[name="{el["name"]}"]'
    if el.get("id"):
        return f'#{el["id"]}'
    return el.name


def extract_forms(soup: BeautifulSoup, page_url: str, html: str) -> list[FormInfo]:
    """textarea を持つフォーム（＝問い合わせフォーム）のみ返す。"""
    page_captcha = detect_captcha(html)
    out: list[FormInfo] = []
    for idx, f in enumerate(soup.find_all("form")):
        if not f.find("textarea"):
            continue
        fields: list[FormField] = []
        seen_groups: set[str] = set()
        for el in f.find_all(["input", "textarea", "select"]):
            if "display:none" in (el.get("style") or "").replace(" ", ""):
                continue
            label = _label_text(el, f)
            role = classify(el, label)
            if role is None:
                continue
            name = el.get("name") or el.get("id") or ""
            if role in ("radio", "checkbox", "consent") and name:
                group = f"{role}:{name}"
                if group in seen_groups:
                    # 同名グループは1件にまとめ、どれか1つでも required なら必須扱い
                    if _is_required(el, label):
                        for ff in fields:
                            if ff.name == name:
                                ff.required = True
                    continue
                seen_groups.add(group)
            fields.append(FormField(
                name=name, role=role, required=_is_required(el, label), tag=el.name,
                type=(el.get("type") or "text").lower(), label=label, locator=_locator(el),
            ))
        out.append(FormInfo(
            page_url=page_url, action=urljoin(page_url, f.get("action") or ""),
            method=(f.get("method") or "post").lower(), form_index=idx, fields=fields,
            has_captcha=page_captcha or detect_captcha(str(f)),
        ))
    return out


def _contact_links(soup: BeautifulSoup, base: str, limit: int = 2) -> list[str]:
    urls: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        if CONTACT_RE.search(a.get_text(" ", strip=True)) or CONTACT_RE.search(href):
            u = urljoin(base, href).split("#")[0]
            if u not in urls and "docs.google.com/forms" not in u:
                urls.append(u)
        if len(urls) >= limit:
            break
    return urls


def _office_name(soup: BeautifulSoup, fallback: str) -> str:
    og = soup.find("meta", property="og:site_name")
    if og and og.get("content"):
        return og["content"].strip()
    if soup.title and soup.title.string:
        parts = [p.strip() for p in re.split(r"[|｜\-–—:：]", soup.title.string) if p.strip()]
        for p in parts:
            if any(k in p for k in ("税理士", "会計", "事務所")):
                return p
        if parts:
            return parts[0]
    return fallback


def analyze_site(fetcher, lead: Lead, cfg: AppConfig) -> SiteAnalysis:
    """サイト取得→フォーム検出→ガードレール判定。StopRun は呼び出し側へ伝播する。"""
    a = SiteAnalysis(lead=lead, office_name=lead.name)

    def skip(reason: str) -> SiteAnalysis:
        a.status, a.reason = "skip", reason
        return a

    try:
        home = fetcher.get(lead.site_url)
    except RobotsDisallowed:
        return skip("robots.txt により取得不可")
    if home.status == 0 or home.status >= 400:
        return skip(f"サイト取得失敗（HTTP {home.status}）")

    soups = [(home, BeautifulSoup(home.text, "html.parser"))]
    home_soup = soups[0][1]
    a.office_name = _office_name(home_soup, lead.name) or lead.name
    desc = home_soup.find("meta", attrs={"name": "description"}) or home_soup.find("meta", property="og:description")
    a.description = (desc.get("content", "").strip()[:150]) if desc else ""

    for url in _contact_links(home_soup, home.url):
        try:
            p = fetcher.get(url)
        except RobotsDisallowed:
            continue
        if p.status and p.status < 400:
            soups.append((p, BeautifulSoup(p.text, "html.parser")))

    text = " ".join(s.get_text(" ", strip=True) for _, s in soups)

    refusal = find_refusal(text, cfg.guardrails.skip_if_page_contains)
    if refusal:
        return skip(f"お断り文言を検出:「{refusal}」")

    # 規模・所在地・サービス
    emps = [int(m) for m in EMP_RE.findall(text)]
    a.employees = max(emps) if emps else None
    m = ADDR_RE.search(text)
    a.address = m.group(1)[:50] if m else ""
    a.services = [k for k in SERVICE_KEYWORDS if k.lower() in text.lower()][:5]
    if a.employees is None:
        a.notes.append("従業員数: サイトから判定できず（対象に含む）")
    elif a.employees > cfg.target.max_employees:
        return skip(f"規模超過の可能性（{a.employees}名の記載）")

    # フォーム検出（問い合わせページ→トップの順）
    form = None
    for page, soup in soups[1:] + soups[:1]:
        forms = extract_forms(soup, page.url, page.text)
        if forms:
            form = forms[0]
            break
    if form is None:
        return skip("no_form_found（問い合わせフォームなし）")
    a.form = form

    if form.has_captcha:
        a.status, a.reason = "stop", "captcha_detected（人が対応）"
        return a
    if form.unfillable:
        return skip("自動入力できない必須項目: " + "、".join(form.unfillable[:4]))
    return a
