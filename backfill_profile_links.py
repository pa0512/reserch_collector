"""
backfill_profile_links.py

既に accounts.csv に記録済みのアカウントについて、プロフィールページを
改めて開き、プロフィールリンク(外部リンク + 自由記述欄内のリンク)を
検出して profile_link 列だけを更新するスクリプト。

新しくアカウントを発見したり、フォロー/フォロワー一覧を取得し直したりは
行わない。「既に大量に調査済みだが、profile_link の検出方法を後から
改善したので、その部分だけ差分更新したい」という用途に対応する。

使い方:
    python backfill_profile_links.py                  # 既定の調査セット(accounts.csv)
    python backfill_profile_links.py --survey 名前    # 指定した調査セットのCSV

    CSVに記録されている screen_name を先頭の行から順番に処理する。
    1件処理し終えるたびにCSV全体を書き直して保存するため、
    途中で中断しても、それまでの更新分は保持される。
"""

import argparse
import logging
import random
import time
from playwright.sync_api import sync_playwright

import main as scraper_main
import survey_config
from account_finder import STORAGE_STATE_PATH
from profile_scraper import extract_profile_links

logging.basicConfig(
    filename="scraper.log",
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)

# アカウント間の待機時間(秒)
PAUSE_MIN = 3
PAUSE_MAX = 8


def load_rows() -> list[dict]:
    return scraper_main.load_existing_accounts()


def save_rows(rows: list[dict]) -> None:
    scraper_main.save_accounts_csv(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="記録済みアカウントのプロフィールリンクを再取得します")
    survey_config.add_survey_arguments(parser)
    args = parser.parse_args()

    survey = survey_config.resolve_survey(args)
    scraper_main.ACCOUNTS_CSV = survey.csv_path     # main.py の読み書き関数が使うCSVを切り替える
    print(survey_config.describe(survey))

    if not STORAGE_STATE_PATH.exists():
        print("auth_state.json が見つかりません。先に login.py を実行してください。")
        return

    if not survey.csv_path.exists():
        print(f"{survey.csv_path} が見つかりません。")
        return

    rows = load_rows()
    print(f"{len(rows)} 件のアカウントについて、プロフィールリンクを再取得します。")

    updated_count = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(storage_state=str(STORAGE_STATE_PATH))
        page = context.new_page()
        page.set_default_timeout(30000)

        for i, row in enumerate(rows, start=1):
            screen_name = row.get("screen_name", "")
            if not screen_name:
                continue

            print(f"[{i}/{len(rows)}] {screen_name} のプロフィールリンクを確認中...")

            try:
                page.goto(f"https://x.com/{screen_name}", timeout=30000)
                page.wait_for_timeout(2000)

                try:
                    page.wait_for_selector("[data-testid='UserName']", timeout=8000)
                except Exception:
                    logging.warning(
                        f"[{screen_name}] プロフィールヘッダーの描画待ちでタイムアウトしました"
                    )

                page_text = page.content()

                if "These posts are protected" in page_text or "このポストは非公開" in page_text:
                    logging.info(f"[{screen_name}] 非公開アカウントのためスキップします")
                    continue

                if "This account doesn" in page_text or "アカウントは存在しません" in page_text:
                    logging.info(f"[{screen_name}] アカウントが存在しません(削除・凍結の可能性)")
                    continue

                links = extract_profile_links(page, screen_name)
                new_value = ",".join(links)
                old_value = row.get("profile_link", "")

                if new_value != old_value:
                    logging.info(
                        f"[{screen_name}] profile_linkを更新: "
                        f"'{old_value}' -> '{new_value}'"
                    )
                    updated_count += 1

                row["profile_link"] = new_value

            except Exception as e:
                logging.error(f"[{screen_name}] プロフィールリンク再取得中にエラー: {e}")

            # 1件処理し終えるたびに保存する(途中で止まっても更新分は失われない)
            save_rows(rows)

            if i < len(rows):
                time.sleep(random.uniform(PAUSE_MIN, PAUSE_MAX))

        browser.close()

    print(f"完了しました。{updated_count} 件のアカウントでprofile_linkが更新されました。")


if __name__ == "__main__":
    main()