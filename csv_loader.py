"""
csv_loader.py

accounts.csv を安全に読み込むモジュール。

実際の収集ツールの出力形式に合わせ、フォロー/フォロワー関係は
別ファイル(following.csv / followers.csv)ではなく、accounts.csv内の
following_screen_names / followers_screen_names 列に、カンマ区切りの
文字列として格納されている前提で読み込む。

以下の状況でも、プログラム全体を停止させず、警告を表示した上で
可能な範囲のデータを返す。
- ファイルが存在しない
- ファイルが空
- 必要な列が欠けている
- 重複した行がある
"""

import sys
import pandas as pd

import config


def _warn(message: str) -> None:
    print(f"[警告] {message}", file=sys.stderr)


def _parse_comma_list(value) -> list[str]:
    """
    "userA,userB,userC" のようなカンマ区切りの文字列を、
    前後の空白を除いたリストに変換する。空文字列やNaNは空リストを返す。
    """
    if value is None:
        return []
    value = str(value).strip()
    if value == "" or value.lower() == "nan":
        return []
    return [v.strip() for v in value.split(",") if v.strip()]


def load_accounts() -> pd.DataFrame:
    """
    accounts.csv を読み込む。
    screen_name列が空の行は除外し、重複するscreen_nameは
    最初の行を採用する(警告を表示)。
    following_screen_names / followers_screen_names 列が
    存在しない場合は空文字列として扱う。
    """
    required = [
        "screen_name",
        "account_created_at",
        "profile_link",
        "following_count",
        "followers_count",
        "following_screen_names",
        "followers_screen_names",
    ]

    if not config.ACCOUNTS_CSV.exists():
        _warn(f"{config.ACCOUNTS_CSV} が見つかりません。空のデータとして扱います。")
        return pd.DataFrame(columns=required)

    try:
        df = pd.read_csv(config.ACCOUNTS_CSV, dtype=str, encoding="utf-8-sig")
    except pd.errors.EmptyDataError:
        _warn(f"{config.ACCOUNTS_CSV} は空のファイルです。")
        return pd.DataFrame(columns=required)
    except Exception as e:
        _warn(f"{config.ACCOUNTS_CSV} の読み込み中にエラーが発生しました: {e}")
        return pd.DataFrame(columns=required)

    if df.empty:
        _warn(f"{config.ACCOUNTS_CSV} にデータ行がありません。")
        return pd.DataFrame(columns=required)

    missing = [c for c in required if c not in df.columns]
    if missing:
        _warn(f"{config.ACCOUNTS_CSV} に必要な列が見つかりません: {missing}。該当列は空として扱います。")
        for c in missing:
            df[c] = ""

    for c in required:
        df[c] = df[c].fillna("").astype(str).str.strip()

    df = df[df["screen_name"] != ""]

    dup_mask = df.duplicated(subset="screen_name", keep="first")
    if dup_mask.any():
        dup_names = df.loc[dup_mask, "screen_name"].unique().tolist()
        _warn(
            f"accounts.csv に重複したscreen_nameがあります({len(dup_names)}件)。"
            f"最初の行を採用します: {dup_names[:10]}{'...' if len(dup_names) > 10 else ''}"
        )
        df = df[~dup_mask]

    return df.reset_index(drop=True)


def derive_following(accounts: pd.DataFrame) -> pd.DataFrame:
    """
    accounts.csv の following_screen_names 列(カンマ区切り)から、
    target_screen_name, following_screen_name の2列を持つ
    データフレームを作る(target が following_screen_name をフォローしている)。
    """
    rows = []
    for _, row in accounts.iterrows():
        target = row["screen_name"]
        for name in _parse_comma_list(row.get("following_screen_names", "")):
            rows.append({"target_screen_name": target, "following_screen_name": name})
    return pd.DataFrame(rows, columns=["target_screen_name", "following_screen_name"])


def derive_followers(accounts: pd.DataFrame) -> pd.DataFrame:
    """
    accounts.csv の followers_screen_names 列(カンマ区切り)から、
    target_screen_name, follower_screen_name の2列を持つ
    データフレームを作る(follower_screen_name が target をフォローしている)。
    """
    rows = []
    for _, row in accounts.iterrows():
        target = row["screen_name"]
        for name in _parse_comma_list(row.get("followers_screen_names", "")):
            rows.append({"target_screen_name": target, "follower_screen_name": name})
    return pd.DataFrame(rows, columns=["target_screen_name", "follower_screen_name"])


def load_all():
    """
    accounts.csv を読み込み、following/followers列を展開して、
    (accounts, following, followers) の3つのデータフレームとして返す。
    以降の処理(network_builder.py等)は、従来の3ファイル構成の場合と
    同じインターフェースで利用できる。
    """
    accounts = load_accounts()
    following = derive_following(accounts)
    followers = derive_followers(accounts)

    print(
        f"読み込み完了: accounts={len(accounts)}行, "
        f"following関係={len(following)}件, followers関係={len(followers)}件"
        f"(いずれもaccounts.csv内の列から展開)"
    )

    return accounts, following, followers