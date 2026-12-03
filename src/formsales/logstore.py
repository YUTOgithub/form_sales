from __future__ import annotations

import csv
from pathlib import Path

# 要件の8列 + dry_run確認用の追加列
HEADERS = [
    "会社名", "サイトURL", "フォームURL", "送信日時", "ステータス", "送信文面", "返信有無", "規約確認",
    "所在地", "送信予定時刻", "備考",
]
HUMAN_COLS = ("返信有無", "規約確認")  # 人が編集する列。自動更新で上書きしない
STATUSES = ("dry_run", "送信済み", "スキップ", "停止")
TERMS_VALUES = ("未確認", "確認済", "NG")


def merge_rows(existing: list[dict], new: list[dict]) -> list[dict]:
    """サイトURLをキーに upsert。人手の列は保持し、送信済み行は変更しない。"""
    table = [dict(r) for r in existing]
    index = {r.get("サイトURL"): i for i, r in enumerate(table)}
    for row in new:
        row = {h: row.get(h, "") for h in HEADERS}
        i = index.get(row["サイトURL"])
        if i is None:
            row["規約確認"] = row["規約確認"] or "未確認"
            index[row["サイトURL"]] = len(table)
            table.append(row)
            continue
        cur = table[i]
        if cur.get("ステータス") == "送信済み":
            continue
        for h in HEADERS:
            if h in HUMAN_COLS and cur.get(h):
                row[h] = cur[h]
        row["規約確認"] = row["規約確認"] or "未確認"
        table[i] = row
    return table


class LocalCsvLog:
    """Sheets 未設定時の代替ログ（out/log.csv）。"""

    def __init__(self, path: Path):
        self.path = path
        self.location = str(path)

    def read_all(self) -> list[dict]:
        if not self.path.exists():
            return []
        with self.path.open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))

    def upsert(self, rows: list[dict]) -> None:
        table = merge_rows(self.read_all(), rows)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=HEADERS)
            w.writeheader()
            w.writerows(table)
