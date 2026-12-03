# 税理士事務所向け 問い合わせフォーム営業ツール

**初期は必ず `dry_run`（送信しない）で運用します。** 本番送信は別途の明示指示があるまで行いません。

## 文面の方針
商品の販売ではなく、**お客様のご紹介・販促にご協力いただくパートナーのご相談**です。AI（Gemini）が書くのは事務所のサイトに触れる導入の1〜2文のみで、提案の詳細・条件・報酬は書きません。商品・サービス名の一言は `config/template.txt` に直接書きます。

## セットアップ
```bash
pip install -r requirements.txt
cp .env.example .env     # キー類を記入（.env は Git 管理外）
```
| 変数 | 用途 |
|---|---|
| `GOOGLE_CSE_API_KEY` / `GOOGLE_CSE_ID` | リード収集（Google Programmable Search） |
| `GEMINI_API_KEY` | 文面の導入文のAI個別化（Gemini。未設定なら定型文で動作。モデルは `GEMINI_MODEL`、既定 gemini-2.5-flash） |
| `GOOGLE_APPLICATION_CREDENTIALS` | サービスアカウント鍵のパス（Git管理外に置く） |
| `SHARE_WITH_EMAIL` | 自動作成したシートの共有先 |
| `SENDER_*` | 送信者情報（会社・氏名・メール・電話・会社サイトURL。本番前に必須） |

## 使い方（dry_run）
```bash
PYTHONPATH=src python -m formsales run                       # 検索→一覧表示→Sheets記録
PYTHONPATH=src python -m formsales run --leads-file leads.csv --max-leads 5   # CSVで動作確認
PYTHONPATH=src python -m formsales run --local --no-ai       # Sheets/AI無しの確認
python -m pytest                                             # テスト
```
出力: 対象事務所・文面・送信予定時刻・スキップ理由の一覧。Google Sheets（未設定時は `out/log.csv`）に記録。

## スプレッドシートの列
会社名 / サイトURL / フォームURL / 送信日時 / ステータス（dry_run・送信済み・スキップ・停止） / 送信文面 / **返信有無** / **規約確認** / 所在地 / 送信予定時刻 / 備考
- **返信有無**・**規約確認**は人が入力する列で、ツールは上書きしません。
- 返信有無に「停止」「お断り」を含む語を入力 → 次回実行でそのドメインを送信禁止にします。
- 規約確認は未確認 / 確認済 / NG のプルダウンです。

## 安全策の動作
| 項目 | 動作 |
|---|---|
| 日次上限 | 初期50。`daily_limit.current` を上げても、初回実行から7日間は50に制限 |
| ドメイン間隔 | 同一ドメイン300秒以上（`data/state.json` に記録し、実行をまたいで有効） |
| ランダム待機 | 送信ごとに60〜180秒 |
| CAPTCHA | その事務所を「停止」にして人の対応待ち（`captcha_action: stop_run` で全体停止に変更可） |
| フォームなし / お断り文言 | スキップ |
| HTTPエラー率 | 10件以上で10%超なら全体停止 |
| robots.txt | 不許可ならスキップ |
| 自動入力できない必須項目（選択式など） | スキップ |

## 本番送信（live）への切り替え条件（すべて必須）
1. `ALLOW_LIVE=yes` を環境変数に設定
2. 送信者情報（`SENDER_*`、`SENDER_URL` を含む）を設定
3. `config/template.txt` を作成（`{office_name}` `{personalized}` `{sender_company}` `{sender_name}` `{sender_email}` `{sender_phone}` `{sender_url}` を使用可、TBD/ダミーを含まない）
4. シート上で対象事務所の「規約確認」を人が「確認済」にする（live は確認済の行だけが対象）
5. `--mode live` で実行し、`SEND` と入力

live の送信処理（Playwright）は、実サイトでの動作を未検証です。
