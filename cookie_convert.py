"""
cookie_convert.py
 
Cookie-Editor(ブラウザ拡張機能)でエクスポートしたCookie一覧のJSONファイルを、
Playwrightのstorage_state形式(auth_state.json)に変換するスクリプト。
 
前提:
- 普段使いのブラウザ(Chrome/Edge等)で https://x.com に手動でログイン済みであること
- Cookie-Editor等の拡張機能で、x.com のCookieをJSON形式でエクスポート済みであること
  (Cookie-Editorの「Export」→「Export as JSON」でファイル保存、または
   クリップボードにコピーしてテキストファイルとして保存)
 
使い方:
    python cookie_convert.py cookies_exported.json
 
    実行すると同じフォルダに auth_state.json が生成されます。
    これを x_bot_research フォルダに置けば、login.py を使わずに
    main.py がそのままログイン済み状態として利用できます。
 
注意:
- 生成される auth_state.json にはセッション情報(Cookie)が含まれます。
  第三者と共有したり、公開リポジトリにコミットしたりしないでください。
"""
 
import json
import sys
from pathlib import Path
 
# Playwrightが受け付けるsameSiteの値
VALID_SAME_SITE = {"Strict", "Lax", "None"}
 
 
def normalize_same_site(value) -> str:
    """
    Cookie-Editor等が出力するsameSiteの表記ゆれ(小文字/no_restriction等)を
    Playwrightが期待する "Strict" / "Lax" / "None" に正規化する。
    判別できない場合は安全側の "Lax" を採用する。
    """
    if not value:
        return "Lax"
 
    v = str(value).strip().lower()
    mapping = {
        "strict": "Strict",
        "lax": "Lax",
        "none": "None",
        "no_restriction": "None",
        "unspecified": "Lax",
    }
    return mapping.get(v, "Lax")
 
 
def convert_cookie(raw: dict) -> dict:
    """
    Cookie-Editor形式の1件のCookieを、Playwright storage_state形式の
    1件のCookieに変換する。
    """
    # expirationDate: Cookie-EditorはUNIXタイムスタンプ(秒, float)で出力する
    # セッションCookie(ブラウザを閉じると消える)の場合は expirationDate が無い
    expires = raw.get("expirationDate")
    if expires is None:
        expires = -1  # Playwrightではセッションcookieを-1で表す
    else:
        expires = float(expires)
 
    return {
        "name": raw.get("name", ""),
        "value": raw.get("value", ""),
        "domain": raw.get("domain", ""),
        "path": raw.get("path", "/"),
        "expires": expires,
        "httpOnly": bool(raw.get("httpOnly", False)),
        "secure": bool(raw.get("secure", False)),
        "sameSite": normalize_same_site(raw.get("sameSite")),
    }
 
 
def convert(input_path: Path, output_path: Path) -> None:
    with open(input_path, "r", encoding="utf-8") as f:
        raw_cookies = json.load(f)
 
    if not isinstance(raw_cookies, list):
        raise ValueError(
            "入力ファイルの形式が想定と異なります。"
            "Cookie-Editorの「Export as JSON」で出力した、Cookieの配列(リスト)"
            "形式のファイルを指定してください。"
        )
 
    # x.com / twitter.com 関連のCookieのみを対象にする
    target_domains = ("x.com", "twitter.com")
    converted = []
    skipped = 0
 
    for raw in raw_cookies:
        domain = raw.get("domain", "")
        if not any(d in domain for d in target_domains):
            skipped += 1
            continue
        converted.append(convert_cookie(raw))
 
    storage_state = {
        "cookies": converted,
        # origins はlocalStorage等を保存する領域だが、今回のログイン用途では空でよい
        "origins": [],
    }
 
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(storage_state, f, ensure_ascii=False, indent=2)
 
    print(f"変換完了: {len(converted)} 件のCookieを {output_path} に保存しました。")
    if skipped:
        print(f"(x.com/twitter.com以外のCookie {skipped} 件は除外しました)")
 
 
def main():
    if len(sys.argv) != 2:
        print("使い方: python cookie_convert.py <エクスポートしたCookieのJSONファイル>")
        sys.exit(1)
 
    input_path = Path(sys.argv[1])
    if not input_path.exists():
        print(f"ファイルが見つかりません: {input_path}")
        sys.exit(1)
 
    output_path = Path("auth_state.json")
    convert(input_path, output_path)
 
 
if __name__ == "__main__":
    main()
 