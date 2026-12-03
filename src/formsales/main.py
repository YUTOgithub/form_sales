from __future__ import annotations

import argparse
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .composer import compose, make_ai_client
from .config import (JST, ROOT, AppConfig, dummy_sender, effective_daily_limit, live_blockers,
                     load_config, load_template, now_jst)
from .fetcher import SiteFetcher
from .form_finder import SiteAnalysis, analyze_site
from .guardrails import ErrorRateMonitor, StopRun, is_optout_reply
from .leads import Lead, SearchError, load_leads_file, make_lead, normalize_site, search_leads
from .logstore import LocalCsvLog
from .scheduler import Pacer
from .sender import CaptchaDetected, build_values, submit_form
from .state import State

DATA = ROOT / "data"


def domain_of(url: str) -> str:
    return normalize_site(url)[1] if url else ""


def make_row(lead: Lead, status: str, note: str = "", *, a: SiteAnalysis | None = None,
             message: str = "", planned: str = "", sent_at: str = "") -> dict:
    return {
        "会社名": (a.office_name if a and a.office_name else lead.name),
        "サイトURL": lead.site_url,
        "フォームURL": a.form.page_url if a and a.form else "",
        "送信日時": sent_at, "ステータス": status, "送信文面": message,
        "所在地": a.address if a else "", "送信予定時刻": planned, "備考": note,
    }


def open_log(cfg: AppConfig, state: State, force_local: bool):
    creds = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not force_local and creds and Path(creds).exists() and cfg.log.storage == "google_sheets":
        from .sheets import SheetsLog
        return SheetsLog(creds, cfg.log.title, state, os.environ.get("SHEET_ID") or None,
                         os.environ.get("SHARE_WITH_EMAIL") or None)
    print("※ Google Sheets 未設定のため、ローカルCSV（out/log.csv）に記録します")
    return LocalCsvLog(ROOT / "out" / "log.csv")


@dataclass
class Candidate:
    lead: Lead
    analysis: SiteAnalysis
    message: str
    used_ai: bool
    planned: datetime | None = None


def collect_leads(args, cfg: AppConfig, state: State, live: bool, existing: list[dict]) -> list[Lead]:
    if live:
        # 本番は「dry_run 済み かつ 規約確認=確認済」の行だけが対象
        rows = [r for r in existing
                if r.get("規約確認") == "確認済" and r.get("ステータス") in ("dry_run", "スキップ", "停止")]
        return [make_lead(r.get("会社名", ""), r["サイトURL"]) for r in rows if r.get("サイトURL")]
    if args.leads_file:
        return load_leads_file(Path(args.leads_file))
    return search_leads(cfg, state)


def run(args) -> int:
    cfg = load_config(args.config)
    mode = args.mode or cfg.mode
    live = mode == "live"
    now = now_jst()
    state = State.load(DATA / "state.json")
    first_run = state.ensure_first_run(now.date())

    if live:
        problems = live_blockers(cfg)
        if problems:
            print("【本番送信を開始できません】")
            for p in problems:
                print(" ・", p)
            return 2
        if input("本番送信します。続行するには SEND と入力してください: ").strip() != "SEND":
            print("中止しました")
            return 2
        sender = cfg.sender
    else:
        sender = dummy_sender()
    template, tmpl_dummy = load_template(cfg)

    log = open_log(cfg, state, args.local)
    existing = log.read_all()
    for r in existing:  # 配信停止・お断り依頼 → 以後そのドメインは送信禁止
        if is_optout_reply(r.get("返信有無", "")) and r.get("サイトURL"):
            state.block(domain_of(r["サイトURL"]))

    try:
        leads = collect_leads(args, cfg, state, live, existing)
    except SearchError as e:
        print("リード収集エラー:", e)
        return 1
    leads = [l for l in leads if l.domain not in state.done]
    if args.max_leads:
        leads = leads[: args.max_leads]

    limit = effective_daily_limit(cfg, first_run, now.date())
    remaining = max(limit - state.sent_today(now.date()), 0)
    print(f"mode={mode} / 対象候補 {len(leads)} 件 / 日次上限 {limit}（本日残り {remaining}）"
          f" / 初回実行日 {first_run}")
    if tmpl_dummy:
        print("※ ベース文面・送信者情報はダミーです（本番前に差し替え必須）")

    monitor = ErrorRateMonitor(cfg.http.error_rate_threshold, cfg.http.error_rate_min_samples)
    fetcher = SiteFetcher(cfg, monitor)
    ai = None if args.no_ai else make_ai_client()
    rows: list[dict] = []
    cands: list[Candidate] = []
    stop_reason = ""

    for lead in leads:
        if lead.domain in state.blocked:
            rows.append(make_row(lead, "スキップ", "送信禁止ドメイン（配信停止・お断り依頼）"))
            continue
        try:
            a = analyze_site(fetcher, lead, cfg)
        except StopRun as e:
            stop_reason = e.reason
            rows.append(make_row(lead, "停止", f"全体停止: {e.reason}"))
            break
        if a.status == "skip":
            rows.append(make_row(lead, "スキップ", a.reason, a=a))
        elif a.status == "stop":
            rows.append(make_row(lead, "停止", a.reason, a=a))
            if cfg.guardrails.captcha_action == "stop_run":
                stop_reason = a.reason
                break
        elif a.form and a.form.needs_kana and not sender.name_kana:
            rows.append(make_row(lead, "スキップ", "フリガナ必須（SENDER_NAME_KANA 未設定）", a=a))
        else:
            cands.append(Candidate(lead, a, "", False))

    # 日次上限を超える分は本日対象外。残りだけ文面生成（AI費用の節約）
    selected, overflow = cands[:remaining], cands[remaining:]
    for c in overflow:
        rows.append(make_row(c.lead, "dry_run" if not live else "スキップ",
                             "日次上限超過のため本日は対象外", a=c.analysis))
    for c in selected:
        c.message, c.used_ai = compose(cfg, c.analysis, sender, template, ai)

    pacer = Pacer(cfg.min_interval_sec_per_domain, cfg.send_delay_sec.min, cfg.send_delay_sec.max)
    plans = pacer.plan([c.lead.domain for c in selected], now, state.domain_last_dt(), len(selected))
    for c, t in zip(selected, plans):
        c.planned = t

    if not live:
        for c in selected:
            note = ("AI生成" if c.used_ai else "定型文（AI未使用）")
            note += f" / {len(c.message)}文字"
            note += "".join(f" / {n}" for n in c.analysis.notes)
            rows.append(make_row(c.lead, "dry_run", note, a=c.analysis, message=c.message,
                                 planned=c.planned.strftime("%Y-%m-%d %H:%M:%S") if c.planned else ""))
        log.upsert(rows)
        print_report(selected, rows, stop_reason, log.location)
        state.save()  # first_run のみ更新。クエリ位置は進めない（live前に同じ候補を見直せる）
        return 0

    # ---- 本番送信 ----
    log.upsert(rows)
    sent = 0
    for c in selected:
        wait = pacer.delay(c.lead.domain, now_jst(), state.domain_last_dt())
        print(f"待機 {wait:.0f} 秒 → {c.lead.site_url}")
        time.sleep(wait)
        for r in log.read_all():  # 直前にもう一度、停止依頼を確認
            if is_optout_reply(r.get("返信有無", "")) and domain_of(r.get("サイトURL", "")) == c.lead.domain:
                state.block(c.lead.domain)
        if c.lead.domain in state.blocked:
            log.upsert([make_row(c.lead, "スキップ", "送信禁止ドメイン", a=c.analysis)])
            continue
        try:
            values = build_values(c.analysis.form, sender, c.message)
            result = submit_form(c.analysis.form, values, mode=mode)
        except CaptchaDetected:
            log.upsert([make_row(c.lead, "停止", "captcha_detected（人が対応）", a=c.analysis)])
            if cfg.guardrails.captcha_action == "stop_run":
                break
            continue
        except Exception as e:  # 送信失敗は記録して次へ
            log.upsert([make_row(c.lead, "スキップ", f"送信失敗: {e}", a=c.analysis, message=c.message)])
            continue
        t = now_jst()
        state.record_live_send(c.lead.domain, t)
        state.save()
        log.upsert([make_row(c.lead, "送信済み", result, a=c.analysis, message=c.message,
                             sent_at=t.strftime("%Y-%m-%d %H:%M:%S"))])
        sent += 1
    state.query_cursor += cfg.search.queries_per_run
    state.save()
    print(f"送信済み {sent} 件 / 記録先: {log.location}")
    return 0


def print_report(selected: list[Candidate], rows: list[dict], stop_reason: str, location: str) -> None:
    print("\n===== DRY RUN レポート（送信は行っていません）=====")
    for i, c in enumerate(selected, 1):
        p = c.planned.strftime("%m/%d %H:%M:%S") if c.planned else "-"
        print(f"\n[{i}] {c.analysis.office_name}  {c.lead.site_url}\n"
              f"    フォーム: {c.analysis.form.page_url}\n"
              f"    送信予定: {p} / {len(c.message)}文字 / {'AI生成' if c.used_ai else '定型文'}")
        print("    " + c.message.replace("\n", "\n    "))
    skipped = [r for r in rows if r["ステータス"] in ("スキップ", "停止")]
    if skipped:
        print("\n--- スキップ・停止 ---")
        for r in skipped:
            print(f" ・[{r['ステータス']}] {r['サイトURL']}  {r['備考']}")
    if stop_reason:
        print(f"\n!! 全体停止: {stop_reason}")
    print(f"\n対象 {len(selected)} 件 / スキップ・停止 {len(skipped)} 件 / 記録先: {location}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="formsales", description="税理士事務所向けフォーム営業ツール")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="収集→文面生成→（dry_run: 一覧出力 / live: 送信）")
    r.add_argument("--config", default=str(ROOT / "config" / "config.json"))
    r.add_argument("--mode", choices=["dry_run", "live"], help="未指定なら config.json の mode（初期値 dry_run）")
    r.add_argument("--leads-file", help="検索の代わりに使うCSV（事務所名,サイトURL）")
    r.add_argument("--max-leads", type=int, help="処理するリード数の上限（動作確認用）")
    r.add_argument("--local", action="store_true", help="Sheetsを使わずローカルCSVに記録")
    r.add_argument("--no-ai", action="store_true", help="AIを使わず定型の個別化文にする")
    args = p.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
