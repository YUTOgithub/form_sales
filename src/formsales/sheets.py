from __future__ import annotations

from .logstore import HEADERS, TERMS_VALUES, merge_rows
from .state import State


class SheetsLog:
    """サービスアカウントで Google スプレッドシートに記録。無ければ自動作成して共有する。"""

    def __init__(self, creds_path: str, title: str, state: State, sheet_id: str | None = None,
                 share_with: str | None = None):
        import gspread

        gc = gspread.service_account(filename=creds_path)
        sheet_id = sheet_id or state.sheet_id
        if sheet_id:
            self.sh = gc.open_by_key(sheet_id)
            self.ws = self.sh.sheet1
        else:
            self.sh = gc.create(title)
            self.ws = self.sh.sheet1
            self.ws.update(range_name="A1", values=[HEADERS])
            self._setup_validation()
            if share_with:
                self.sh.share(share_with, perm_type="user", role="writer", notify=False)
            state.sheet_id = self.sh.id
            state.save()
        self.location = f"https://docs.google.com/spreadsheets/d/{self.sh.id}"

    def _setup_validation(self) -> None:
        col = HEADERS.index("規約確認")
        self.sh.batch_update({"requests": [{"setDataValidation": {
            "range": {"sheetId": self.ws.id, "startRowIndex": 1, "endRowIndex": 5000,
                      "startColumnIndex": col, "endColumnIndex": col + 1},
            "rule": {"condition": {"type": "ONE_OF_LIST",
                                   "values": [{"userEnteredValue": v} for v in TERMS_VALUES]},
                     "showCustomUi": True, "strict": False},
        }}]})

    def read_all(self) -> list[dict]:
        return [{k: str(v) for k, v in r.items()} for r in self.ws.get_all_records()]

    def upsert(self, rows: list[dict]) -> None:
        table = merge_rows(self.read_all(), rows)
        values = [HEADERS] + [[r.get(h, "") for h in HEADERS] for r in table]
        self.ws.clear()
        self.ws.update(range_name="A1", values=values)
