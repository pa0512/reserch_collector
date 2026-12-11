"""
login.py

Xへの手動ログインを行い、ログイン状態(Cookie等)を
storage_stateとしてファイル(auth_state.json)に保存するスクリプト。

設計方針:
- パスワードや認証トークン等の秘匿情報はコードや設定ファイルに一切保存しません。
- ユーザー自身がブラウザ上で通常のログイン操作(ID/パスワード/2段階認証等)を
  手動で行うことを前提としています。
- CAPTCHAの自動突破やログイン制限の自動回避は一切行いません
  （画面が表示されたらユーザーが自分で対応してください）。
"""

from pathlib import Path
from playwright.sync_api import sync_playwright

STORAGE_STATE_PATH = Path("auth_state.json")
LOGIN_URL = "https://x.com/login"


def manual_login() -> None:
    with sync_playwright() as p:
        # headless=False: 必ず画面を表示し、ユーザーが目視・操作できるようにする
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto(LOGIN_URL)

        print("=" * 60)
        print("ブラウザが開きました。")
        print("画面上で通常のログイン操作(ユーザー名/パスワード/")
        print("2段階認証など)を手動で行ってください。")
        print("ログインが完了し、タイムライン等が表示されたら")
        print("このターミナルに戻って Enter キーを押してください。")
        print("=" * 60)
        input("ログイン完了後、Enterキーを押してください...")

        # 現在のログイン状態(Cookie等)をファイルに保存する
        # このファイルにはセッション情報が含まれるため、第三者と共有しないこと
        context.storage_state(path=str(STORAGE_STATE_PATH))
        print(f"ログイン状態を {STORAGE_STATE_PATH} に保存しました。")

        browser.close()


if __name__ == "__main__":
    manual_login()
