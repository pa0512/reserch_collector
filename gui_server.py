"""
gui_server.py

収集システムを、ブラウザの画面から操作するための小さなWebサーバー。
標準ライブラリだけで動きます(追加のパッケージは不要)。

できること:
    - 収集の開始・停止(英字の指定 / 登録済みの調査セット / アカウント名の一覧(CSV)、上限数、自動再起動)
      一覧のCSVは、このフォルダの inputs/ に置く(ファイル名は、半角の英数字・_・- だけ)
    - 進捗とログの表示
    - 収集結果(CSV)の一覧表示・ダウンロード
    - ログイン状態(auth_state.json)の登録
    - ネットワークグラフの生成(分析とすべての図 / 論文用の図だけ)と、結果の表示・ダウンロード

使い方:
    python gui_server.py                       # http://127.0.0.1:8765/ をブラウザで開く
    python gui_server.py --port 9000
    X_GUI_PASSWORD=パスワード python gui_server.py --host 0.0.0.0     # 他のPCからも使う場合

仕組み:
    収集そのもの(main.py / run_with_watchdog.py)と、グラフの生成(network_main.py)は、
    これまでと同じものを、別のプロセスとして起動するだけです。収集のコードは変更していません。
    画面を閉じても、収集は止まりません(止めるには「停止」を押します)。

安全面の設計:
    - 既定では、このPC自身(127.0.0.1)からの接続だけを受け付けます
    - 他のPCから使えるようにする場合(--host 0.0.0.0 など)は、パスワード
      (環境変数 X_GUI_PASSWORD)が必須です
    - 画面から、auth_state.json の中身を読み出すことはできません(登録のみ)
    - 収集は、同時に1つだけ(並列実行しない方針のため)
    - 収集している間は、グラフを生成できない(CSVを書き換えている途中を、読まないため)
    - ログインやCAPTCHAの自動化、アクセス制限の回避は、行いません
"""

import argparse
import base64
import csv
import hmac
import json
import mimetypes
import os
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

BASE_DIR = Path(__file__).resolve().parent
os.chdir(BASE_DIR)               # main.py は、相対パスで CSV や scraper.log を扱うため
sys.path.insert(0, str(BASE_DIR))

import survey_config             # noqa: E402
import surveys                   # noqa: E402

try:
    import cookie_convert        # noqa: E402
    convert_cookie = cookie_convert.convert_cookie
except ImportError:
    # cookie_convert.py が同じフォルダに無い場合も、画面が動くようにする(同じ変換を、ここで行う)
    def convert_cookie(raw: dict) -> dict:
        """Cookie-Editor形式の1件のCookieを、Playwright storage_state形式に変換する"""
        expires = raw.get("expirationDate")
        same_site = {"strict": "Strict", "lax": "Lax", "none": "None", "no_restriction": "None",
                     "unspecified": "Lax"}.get(str(raw.get("sameSite") or "").strip().lower(), "Lax")
        return {
            "name": raw.get("name", ""), "value": raw.get("value", ""),
            "domain": raw.get("domain", ""), "path": raw.get("path", "/"),
            "expires": -1 if expires is None else float(expires),
            "httpOnly": bool(raw.get("httpOnly", False)), "secure": bool(raw.get("secure", False)),
            "sameSite": same_site,
        }

DEFAULT_PORT = 8765
AUTH_STATE_PATH = BASE_DIR / "auth_state.json"
RUN_LOG_PATH = BASE_DIR / "gui_run.log"      # 収集プログラムの画面出力(1回の実行ごとに作り直す)
SCRAPER_LOG_PATH = BASE_DIR / "scraper.log"
GRAPH_LOG_PATH = BASE_DIR / "gui_graph.log"    # グラフ生成の画面出力(1回の実行ごとに作り直す)

MAX_BODY_BYTES = 3 * 1024 * 1024
MAX_ACCOUNTS_LIMIT = 10000
MAX_SEEDS = 20
PAGE_SIZE = 50
STOP_GRACE_SECONDS = 8

CSV_NAME_PATTERN = re.compile(r"^accounts[A-Za-z0-9_\-]*\.csv$")
# アカウント名の一覧(CSV)を置くフォルダと、画面で選べるファイル名(このフォルダの直下のものだけ)
INPUT_DIR = BASE_DIR / survey_config.LIST_INPUT_DIR
INPUT_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_\-]+\.csv$")
MAX_INPUT_BYTES = 100 * 1024 * 1024          # 一覧のCSVとして読む大きさの上限
LIST_PREVIEW_INVALID = 20                    # 開始前の確認で、使えない値を表示する件数
SEED_PATTERN = re.compile(r"^[A-Za-z0-9_]{1,15}$")
# グラフの出力先から、画面で表示・ダウンロードできるファイル(この拡張子の、出力先の直下のものだけ)
OUTPUT_EXTENSIONS = {".png", ".pdf", ".svg", ".html", ".csv", ".graphml", ".gexf"}
OUTPUT_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.\-]+$")
PROGRESS_PATTERN = re.compile(r"\[(\d+)/(\d+)\] 取得中\(プロフィール\): (\S+)")

LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}

try:
    csv.field_size_limit(2 ** 31 - 1)    # フォロー一覧を1セルに入れるため、長いセルがある
except OverflowError:
    pass


# ----------------------------------------------------------------------------
# 小さな道具
# ----------------------------------------------------------------------------

def tail_text(path: Path, max_lines: int = 300, max_bytes: int = 96 * 1024) -> str:
    """ファイルの末尾の数百行を返す(巨大なログでも、全部は読まない)"""
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            f.seek(max(0, size - max_bytes))
            data = f.read()
    except OSError:
        return ""
    lines = data.decode("utf-8", "replace").splitlines()
    if size > max_bytes and lines:
        lines = lines[1:]            # 先頭は、文字の途中で切れている可能性があるため捨てる
    return "\n".join(lines[-max_lines:])


_rows_cache = {}


def load_rows(path: Path) -> list:
    """CSVを読み込む(更新されていなければ、前回の結果を使う)"""
    try:
        st = path.stat()
    except OSError:
        return []
    key = str(path)
    cached = _rows_cache.get(key)
    if cached and cached[0] == (st.st_mtime_ns, st.st_size):
        return cached[1]
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except (OSError, csv.Error, UnicodeDecodeError):
        rows = []
    _rows_cache[key] = ((st.st_mtime_ns, st.st_size), rows)
    return rows


def count_items(cell) -> int:
    return len([x for x in (cell or "").split(",") if x.strip()])


def summarize_row(row: dict) -> dict:
    return {
        "screen_name": row.get("screen_name", ""),
        "account_created_at": row.get("account_created_at", ""),
        "profile_link": row.get("profile_link", ""),
        "following_count": row.get("following_count", ""),
        "followers_count": row.get("followers_count", ""),
        "following_collected": count_items(row.get("following_screen_names")),
        "followers_collected": count_items(row.get("followers_screen_names")),
    }


def list_csv_files() -> list:
    files = []
    for p in sorted(BASE_DIR.glob("accounts*.csv")):
        if CSV_NAME_PATTERN.match(p.name) and p.is_file():
            files.append({"name": p.name, "size": p.stat().st_size, "rows": len(load_rows(p))})
    return files


def csv_locked_by_other(csv_path: Path) -> bool:
    """別のプログラム(この画面以外で起動した収集)が、同じCSVを使用中か(Linux/macOSのみ判定できる)"""
    if os.name != "posix":
        return False
    import fcntl
    try:
        f = open(str(csv_path) + ".lock", "a+")
    except OSError:
        return False
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(f, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        f.close()


_auth_cache = {"key": None, "info": None}


def auth_info() -> dict:
    """ログイン状態のファイルの有無と概要(中身は、返さない)"""
    try:
        st = AUTH_STATE_PATH.stat()
    except OSError:
        return {"exists": False}
    key = (st.st_mtime_ns, st.st_size)
    if _auth_cache["key"] == key:
        return _auth_cache["info"]
    info = {"exists": True, "updated_at": st.st_mtime, "cookies": 0, "logged_in": False}
    try:
        data = json.loads(AUTH_STATE_PATH.read_text(encoding="utf-8"))
        cookies = data.get("cookies", []) if isinstance(data, dict) else []
        info["cookies"] = len(cookies)
        info["logged_in"] = any(c.get("name") == "auth_token" for c in cookies if isinstance(c, dict))
    except (OSError, ValueError):
        info["broken"] = True
    _auth_cache.update(key=key, info=info)
    return info


def parse_auth_upload(text: str) -> dict:
    """
    アップロードされたログイン状態を検証して、storage_state の形にする。
    受け付けるもの: ①auth_state.json(Playwrightのstorage_state) ②Cookie-EditorのJSON(Cookieの配列)
    """
    try:
        data = json.loads(text)
    except ValueError:
        raise ValueError("JSONとして読み取れません。auth_state.json か、Cookie-EditorのJSONを指定してください。")

    if isinstance(data, list):               # Cookie-Editor の形式
        cookies = [convert_cookie(c) for c in data
                   if isinstance(c, dict) and any(d in str(c.get("domain", "")) for d in ("x.com", "twitter.com"))]
        state = {"cookies": cookies, "origins": []}
    elif isinstance(data, dict) and isinstance(data.get("cookies"), list):
        state = {"cookies": [c for c in data["cookies"] if isinstance(c, dict)],
                 "origins": data.get("origins", []) if isinstance(data.get("origins"), list) else []}
    else:
        raise ValueError("形式が想定と異なります。auth_state.json か、Cookie-EditorのJSON(Cookieの配列)を指定してください。")

    names = {c.get("name") for c in state["cookies"]
             if any(d in str(c.get("domain", "")) for d in ("x.com", "twitter.com"))}
    if "auth_token" not in names:
        raise ValueError("ログイン済みのCookie(auth_token)が見つかりません。"
                         "Xに手動でログインした状態で、エクスポートし直してください。")
    return state


def write_auth_state(state: dict) -> None:
    tmp = AUTH_STATE_PATH.with_name("auth_state.json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, AUTH_STATE_PATH)


EXIT_MEANINGS = {
    0: "正常に完了しました",
    2: "設定に誤りがあります(ログを確認してください)",
    3: "同じ調査セットの収集が、別のプログラムで動いています",
}


def exit_meaning(code, stopped_by_user: bool) -> str:
    if stopped_by_user:
        return "停止しました(それまでの分は、CSVに保存されています)"
    if code in EXIT_MEANINGS:
        return EXIT_MEANINGS[code]
    return f"異常終了しました(終了コード {code})。ログを確認してください"


# ----------------------------------------------------------------------------
# 収集プログラムの起動・停止
# ----------------------------------------------------------------------------

class Runner:
    """収集プログラムを、同時に1つだけ、子プロセスとして管理する"""

    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.info = {}

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, params: dict) -> dict:
        with self.lock:
            if self.running():
                raise ValueError("収集は、すでに実行中です。")
            if GRAPH.running():
                raise ValueError("グラフを生成している間は、収集を開始できません。終わってから、開始してください。")
            if not AUTH_STATE_PATH.exists():
                raise ValueError("ログイン状態(auth_state.json)が登録されていません。先に登録してください。")

            survey, args = build_survey_and_args(params)
            max_accounts = params.get("max_accounts", 10)
            if not isinstance(max_accounts, int) or isinstance(max_accounts, bool) \
                    or not 1 <= max_accounts <= MAX_ACCOUNTS_LIMIT:
                raise ValueError(f"1回に調べる件数は、1〜{MAX_ACCOUNTS_LIMIT}の整数で指定してください。")
            args += ["--max-accounts", str(max_accounts)]

            if csv_locked_by_other(survey.csv_path):
                raise ValueError(f"{survey.csv_path.name} は、この画面以外で起動された収集が使用中です。"
                                 "そちらが終わってから、開始してください。")

            watchdog = bool(params.get("watchdog", True))
            script = "run_with_watchdog.py" if watchdog else "main.py"
            cmd = [sys.executable, "-u", script, *args]

            rows_before = len(load_rows(survey.csv_path))
            with open(RUN_LOG_PATH, "wb") as log:
                header = f"$ {' '.join(cmd[1:])}\n"
                log.write(header.encode("utf-8"))
            log = open(RUN_LOG_PATH, "ab")
            env = dict(os.environ, PYTHONUTF8="1", PYTHONUNBUFFERED="1")
            kwargs = {}
            if os.name == "posix":
                kwargs["start_new_session"] = True      # 停止のとき、ブラウザまで含めて、まとめて止めるため
            else:
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            try:
                self.proc = subprocess.Popen(cmd, cwd=BASE_DIR, env=env, stdin=subprocess.DEVNULL,
                                             stdout=log, stderr=subprocess.STDOUT, **kwargs)
            finally:
                log.close()

            self.info = {
                "started_at": time.time(), "ended_at": None, "exit_code": None, "stopped_by_user": False,
                "command": " ".join(args), "watchdog": watchdog, "survey_name": survey.name,
                "csv": survey.csv_path.name, "rows_before": rows_before,
            }
            return {"csv": survey.csv_path.name, "command": " ".join(cmd[1:])}

    def stop(self) -> bool:
        with self.lock:
            if not self.running():
                return False
            self.info["stopped_by_user"] = True
            proc = self.proc
            self._terminate(proc)
            return True

    @staticmethod
    def _terminate(proc) -> None:
        if os.name == "posix":
            try:
                pgid = os.getpgid(proc.pid)
            except ProcessLookupError:
                return
            try:
                os.killpg(pgid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            deadline = time.time() + STOP_GRACE_SECONDS
            while time.time() < deadline and proc.poll() is None:
                time.sleep(0.2)
            try:
                os.killpg(pgid, signal.SIGKILL)       # 残ったブラウザ等を、確実に片付ける
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        else:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass

    def status(self) -> dict:
        proc = self.proc
        running = self.running()
        info = dict(self.info)
        if proc is not None and not running and info.get("ended_at") is None:
            info["ended_at"] = time.time()
            info["exit_code"] = proc.returncode
            self.info["ended_at"], self.info["exit_code"] = info["ended_at"], info["exit_code"]

        result = {"running": running, "has_run": proc is not None}
        if proc is not None:
            result.update({
                "pid": proc.pid,
                "command": info.get("command"), "watchdog": info.get("watchdog"),
                "survey_name": info.get("survey_name"), "csv": info.get("csv"),
                "started_at": info.get("started_at"), "ended_at": info.get("ended_at"),
                "exit_code": info.get("exit_code"),
                "stopped_by_user": info.get("stopped_by_user", False),
            })
            if not running:
                result["result_text"] = exit_meaning(info.get("exit_code"), info.get("stopped_by_user", False))
            rows_now = len(load_rows(BASE_DIR / info["csv"])) if info.get("csv") else 0
            result["new_rows"] = max(0, rows_now - info.get("rows_before", 0))
            result["total_rows"] = rows_now

            text = tail_text(RUN_LOG_PATH, max_lines=400)
            matches = PROGRESS_PATTERN.findall(text)
            if matches:
                idx, total, name = matches[-1]
                result["progress"] = {"index": int(idx), "total": int(total), "current": name}
            last_lines = [ln for ln in text.splitlines() if ln.strip()]
            result["last_line"] = last_lines[-1][:240] if last_lines else ""
        return result


RUNNER = Runner()


class GraphRunner:
    """ネットワークグラフの生成(network_main.py)を、同時に1つだけ、子プロセスとして管理する"""

    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.info = {}

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, params: dict) -> dict:
        with self.lock:
            if self.running():
                raise ValueError("グラフの生成は、すでに実行中です。")
            if RUNNER.running():
                raise ValueError("収集している間は、グラフを生成できません。収集を停止するか、終わってから、実行してください。")

            survey, args = build_survey_and_args(params)
            if not survey.csv_path.exists():
                raise ValueError(f"{survey.csv_path.name} が見つかりません。先に、収集を行ってください。")
            figure_only = bool(params.get("figure_only", False))
            if figure_only:
                args = args + ["--thesis-figure-only"]
            cmd = [sys.executable, "-u", "network_main.py", *args]

            with open(GRAPH_LOG_PATH, "wb") as log:
                log.write(f"$ {' '.join(cmd[1:])}\n".encode("utf-8"))
            log = open(GRAPH_LOG_PATH, "ab")
            env = dict(os.environ, PYTHONUTF8="1", PYTHONUNBUFFERED="1", MPLBACKEND="Agg")
            kwargs = {}
            if os.name == "posix":
                kwargs["start_new_session"] = True
            else:
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            try:
                self.proc = subprocess.Popen(cmd, cwd=BASE_DIR, env=env, stdin=subprocess.DEVNULL,
                                             stdout=log, stderr=subprocess.STDOUT, **kwargs)
            finally:
                log.close()

            self.info = {
                "started_at": time.time(), "ended_at": None, "exit_code": None, "stopped_by_user": False,
                "survey_name": survey.name, "figure_only": figure_only,
            }
            return {"survey_name": survey.name, "figure_only": figure_only}

    def stop(self) -> bool:
        with self.lock:
            if not self.running():
                return False
            self.info["stopped_by_user"] = True
            Runner._terminate(self.proc)
            return True

    def status(self) -> dict:
        proc = self.proc
        running = self.running()
        info = dict(self.info)
        if proc is not None and not running and info.get("ended_at") is None:
            info["ended_at"] = time.time()
            info["exit_code"] = proc.returncode
            self.info["ended_at"], self.info["exit_code"] = info["ended_at"], info["exit_code"]
        result = {"running": running, "has_run": proc is not None}
        if proc is not None:
            result.update({
                "survey_name": info.get("survey_name"), "figure_only": info.get("figure_only", False),
                "started_at": info.get("started_at"), "ended_at": info.get("ended_at"),
                "exit_code": info.get("exit_code"), "stopped_by_user": info.get("stopped_by_user", False),
            })
            if not running:
                if info.get("stopped_by_user"):
                    result["result_text"] = "停止しました"
                elif info.get("exit_code") == 0:
                    result["result_text"] = "完了しました"
                else:
                    result["result_text"] = f"異常終了しました(終了コード {info.get('exit_code')})。ログを確認してください"
            last_lines = [ln for ln in tail_text(GRAPH_LOG_PATH, max_lines=60).splitlines() if ln.strip()]
            result["last_line"] = last_lines[-1][:240] if last_lines else ""
        return result


GRAPH = GraphRunner()


def list_outputs(survey) -> list:
    """グラフの出力先にある、画面で扱えるファイルの一覧"""
    out_dir = Path(survey.output_dir)
    items = []
    if out_dir.is_dir():
        for p in sorted(out_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in OUTPUT_EXTENSIONS and OUTPUT_NAME_PATTERN.match(p.name):
                st = p.stat()
                items.append({"name": p.name, "size": st.st_size, "mtime": int(st.st_mtime)})
    return items


def input_file_path(name: str) -> Path:
    """画面で選んだ一覧のCSVの場所。inputs/ の直下の、許可した名前のものだけを返す"""
    name = str(name or "")
    if not INPUT_NAME_PATTERN.match(name):
        raise ValueError("一覧のCSVを選んでください(ファイル名は、半角の英数字・_・- と .csv だけ)。")
    path = INPUT_DIR / name
    if not path.is_file():
        raise ValueError(f"一覧のCSV {name} が、{survey_config.LIST_INPUT_DIR}/ に見つかりません。")
    if path.resolve().parent != INPUT_DIR.resolve():     # inputs/ の外を指すリンクなどは、読まない
        raise ValueError("このファイルは、読めません。")
    if path.stat().st_size > MAX_INPUT_BYTES:
        raise ValueError(f"一覧のCSV {name} が大きすぎます({MAX_INPUT_BYTES // (1024 * 1024)}MBまで)。")
    return path


def list_input_files() -> dict:
    """inputs/ にある一覧のCSVと、それぞれの列名"""
    files = []
    if INPUT_DIR.is_dir():
        for p in sorted(INPUT_DIR.iterdir()):
            if not (p.is_file() and p.suffix.lower() == ".csv"):
                continue
            item = {"name": p.name, "columns": [], "error": ""}
            try:
                path = input_file_path(p.name)
                item["columns"], _ = survey_config.read_list_csv(path)
            except (ValueError, survey_config.SurveyError) as e:
                item["error"] = str(e)
            files.append(item)
    return {"dir": str(survey_config.LIST_INPUT_DIR) + "/", "files": files}


def list_preview(params: dict) -> dict:
    """一覧のCSVと列から、開始前に確認する件数をまとめる"""
    survey, _ = build_survey_and_args(dict(params, mode="list"))
    done = {r.get("screen_name", "").lower() for r in load_rows(survey.csv_path)}
    already = sum(1 for n in survey.seeds if n.lower() in done)
    return {
        "names": len(survey.seeds), "already": already, "remaining": len(survey.seeds) - already,
        "invalid_count": len(survey.invalid_names),
        "invalid": list(survey.invalid_names[:LIST_PREVIEW_INVALID]),
        "duplicates": survey.duplicate_count,
        "csv": survey.csv_path.name, "output_dir": str(survey.output_dir),
    }


def build_survey_and_args(params: dict):
    """画面からの指定を検証して、調査セットと、収集プログラムに渡す引数を作る"""
    mode = params.get("mode")
    try:
        if mode == "list":
            path = input_file_path(params.get("list_file"))
            column = params.get("list_column")
            if not isinstance(column, str) or not column:
                raise ValueError("アカウント名が書かれた列を選んでください。")
            rel = survey_config.LIST_INPUT_DIR / path.name      # 子プロセスは BASE_DIR で動くため、相対パスで渡す
            survey = survey_config.build_list_survey(rel, column)
            return survey, ["--from-csv", rel.as_posix(), "--column", column]
        if mode == "prefix":
            prefix = str(params.get("prefix", "")).strip()
            raw_seeds = params.get("seeds", [])
            if not isinstance(raw_seeds, list):
                raise ValueError("最初に調べるアカウントの指定が正しくありません。")
            seeds = [str(s).strip().lstrip("@") for s in raw_seeds if str(s).strip()]
            if len(seeds) > MAX_SEEDS:
                raise ValueError(f"最初に調べるアカウントは、{MAX_SEEDS}件までです。")
            for s in seeds:
                if not SEED_PATTERN.match(s):
                    raise ValueError(f"アカウント名として使えない文字が含まれています: {s}")
            survey = survey_config.build_prefix_survey(prefix, seeds)
            args = ["--prefix", prefix]
            for s in seeds:
                args += ["--seed", s]
            return survey, args
        if mode == "survey":
            name = str(params.get("survey", ""))
            if name not in surveys.SURVEYS:
                raise ValueError("その調査セットは、surveys.py に定義されていません。")
            return survey_config.load_survey(name), ["--survey", name]
    except survey_config.SurveyError as e:
        raise ValueError(str(e))
    raise ValueError("対象の指定方法(英字 / 調査セット / 一覧のCSV)を選んでください。")


def survey_choices() -> dict:
    items = []
    for name in surveys.SURVEYS:
        try:
            s = survey_config.load_survey(name)
            items.append({"name": name, "description": s.description, "csv": s.csv_path.name})
        except survey_config.SurveyError as e:
            items.append({"name": name, "description": f"(設定エラー: {e})", "csv": ""})
    return {"default": surveys.DEFAULT_SURVEY, "items": items,
            "prefix_min": survey_config.MIN_PREFIX_LENGTH, "prefix_max": survey_config.MAX_PREFIX_LENGTH}


# ----------------------------------------------------------------------------
# Webサーバー
# ----------------------------------------------------------------------------

class Settings:
    password = ""
    allowed_hosts = set(LOOPBACK_HOSTS)


def host_without_port(host_header: str) -> str:
    h = (host_header or "").strip().lower()
    if h.startswith("["):
        return h[1:h.find("]")] if "]" in h else h
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


class Handler(BaseHTTPRequestHandler):
    server_version = "XCollectorGUI"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):       # 画面の更新は、頻繁なので、通常のアクセスは記録しない
        pass

    # ---- 共通 ----
    def _send(self, status: int, body: bytes, content_type: str, extra=None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.close_connection:
            self.send_header("Connection", "close")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, status: int = 200) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status)

    def _guard(self, is_post: bool) -> bool:
        """認証・Hostの検査・他サイトからの操作の防止。通らなければ応答を返して False"""
        if is_post:
            # 拒否する場合、送られた本文は読まない。読み残しが次の通信に混ざらないよう、接続を閉じる
            self.close_connection = True
        ok = self._check_request(is_post)
        if ok and is_post:
            self.close_connection = False
        return ok

    def _check_request(self, is_post: bool) -> bool:
        if Settings.password:
            header = self.headers.get("Authorization", "")
            ok = False
            if header.startswith("Basic "):
                try:
                    given = base64.b64decode(header[6:]).decode("utf-8", "replace").split(":", 1)[-1]
                    ok = hmac.compare_digest(given.encode("utf-8"), Settings.password.encode("utf-8"))
                except ValueError:
                    ok = False
            if not ok:
                self._send(401, "認証が必要です".encode("utf-8"), "text/plain; charset=utf-8",
                           {"WWW-Authenticate": 'Basic realm="X collector", charset="UTF-8"'})
                return False
        else:
            # パスワードなしの場合は、DNSリバインディング対策として、Hostを限定する
            if host_without_port(self.headers.get("Host", "")) not in Settings.allowed_hosts:
                self._error(403, "このホスト名からは、利用できません。")
                return False

        if is_post:
            if self.headers.get("X-Requested-With") != "gui":
                self._error(403, "不正なリクエストです。")
                return False
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc != self.headers.get("Host", ""):
                self._error(403, "他のサイトからの操作は、受け付けません。")
                return False
        return True

    def _read_json(self) -> dict:
        """POSTの本文(JSON)を、必ず読み切る。読み残すと、同じ接続の次の通信に混ざってしまうため"""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY_BYTES:
            self.close_connection = True          # 大きすぎる本文は、読まずに、接続ごと閉じる
            raise ValueError("送られたデータの大きさが、正しくありません。")
        raw = self.rfile.read(length) if length else b""
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            raise ValueError("送られたデータの形式が、正しくありません。")
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            raise ValueError("送られたデータを読み取れません。")
        if not isinstance(data, dict):
            raise ValueError("送られたデータの形式が、正しくありません。")
        return data

    # ---- GET ----
    def do_GET(self):
        if not self._guard(False):
            return
        url = urlparse(self.path)
        q = parse_qs(url.query)
        try:
            if url.path in ("/", "/index.html"):
                self._send(200, PAGE_HTML.encode("utf-8"), "text/html; charset=utf-8", {
                    "Content-Security-Policy": ("default-src 'none'; style-src 'unsafe-inline'; "
                                                "script-src 'unsafe-inline'; connect-src 'self'; img-src 'self'; "
                                                "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")})
            elif url.path == "/api/status":
                st = RUNNER.status()
                st["graph"] = GRAPH.status()
                st["auth"] = auth_info()
                st["now"] = time.time()
                self._json(st)
            elif url.path == "/api/surveys":
                self._json(survey_choices())
            elif url.path == "/api/inputs":
                self._json(list_input_files())
            elif url.path == "/api/list-preview":
                try:
                    self._json(list_preview({"list_file": (q.get("file") or [""])[0],
                                             "list_column": (q.get("column") or [""])[0]}))
                except ValueError as e:
                    self._error(400, str(e))
            elif url.path == "/api/log":
                source = (q.get("source") or ["run"])[0]
                path = {"scraper": SCRAPER_LOG_PATH, "graph": GRAPH_LOG_PATH}.get(source, RUN_LOG_PATH)
                self._json({"text": tail_text(path), "exists": path.exists()})
            elif url.path == "/api/csvs":
                self._json({"files": list_csv_files()})
            elif url.path == "/api/accounts":
                self._accounts(q)
            elif url.path == "/api/download":
                self._download(q)
            elif url.path == "/api/outputs":
                self._outputs(q)
            elif url.path == "/api/output":
                self._output_file(q)
            else:
                self._error(404, "見つかりません。")
        except Exception as e:                       # 画面を落とさず、原因を返す
            self._error(500, f"内部エラー: {e}")

    def _accounts(self, q) -> None:
        name = (q.get("file") or [""])[0]
        if not CSV_NAME_PATTERN.match(name) or not (BASE_DIR / name).is_file():
            return self._error(404, "そのCSVは、見つかりません。")
        keyword = (q.get("q") or [""])[0].strip().lower()
        try:
            page = max(1, int((q.get("page") or ["1"])[0]))
        except ValueError:
            page = 1
        rows = load_rows(BASE_DIR / name)
        matched = [r for r in reversed(rows) if keyword in (r.get("screen_name", "").lower())]   # 新しい順
        total = len(matched)
        start = (page - 1) * PAGE_SIZE
        self._json({"file": name, "total": total, "page": page, "page_size": PAGE_SIZE,
                    "rows": [summarize_row(r) for r in matched[start:start + PAGE_SIZE]]})

    def _download(self, q) -> None:
        name = (q.get("file") or [""])[0]
        path = BASE_DIR / name
        if not CSV_NAME_PATTERN.match(name) or not path.is_file():
            return self._error(404, "そのCSVは、見つかりません。")
        self._send(200, path.read_bytes(), "text/csv; charset=utf-8",
                   {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})

    @staticmethod
    def _survey_from_query(q):
        """問い合わせの文字列(mode / survey / prefix)から、調査セットを決める"""
        params = {"mode": (q.get("mode") or [""])[0], "survey": (q.get("survey") or [""])[0],
                  "prefix": (q.get("prefix") or [""])[0], "seeds": [],
                  "list_file": (q.get("list_file") or [""])[0], "list_column": (q.get("list_column") or [""])[0]}
        survey, _ = build_survey_and_args(params)
        return survey

    def _outputs(self, q) -> None:
        try:
            survey = self._survey_from_query(q)
        except ValueError as e:
            return self._error(400, str(e))
        self._json({"survey_name": survey.name, "output_dir": str(survey.output_dir),
                    "files": list_outputs(survey)})

    def _output_file(self, q) -> None:
        try:
            survey = self._survey_from_query(q)
        except ValueError as e:
            return self._error(400, str(e))
        name = (q.get("file") or [""])[0]
        if not OUTPUT_NAME_PATTERN.match(name) or Path(name).suffix.lower() not in OUTPUT_EXTENSIONS:
            return self._error(400, "ファイル名が正しくありません。")
        out_dir = Path(survey.output_dir).resolve()
        path = (out_dir / name)
        if not path.is_file():
            return self._error(404, "そのファイルは、見つかりません。")
        real = path.resolve()
        if real.parent != out_dir:                  # 出力先の外を指すリンクなどは、渡さない
            return self._error(403, "このファイルは、取得できません。")
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if ctype.startswith("text/"):
            ctype += "; charset=utf-8"
        extra = {}
        if (q.get("download") or [""])[0] == "1":
            extra["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(name)}"
        elif name.lower().endswith(".html"):
            extra["Content-Security-Policy"] = "sandbox allow-scripts"   # 生成されたHTMLを、隔離して開く
        elif name.lower().endswith(".svg"):
            extra["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
        self._send(200, real.read_bytes(), ctype, extra)

    # ---- POST ----
    def do_POST(self):
        if not self._guard(True):
            return
        path = urlparse(self.path).path
        try:
            body = self._read_json()              # どの操作でも、先に本文を読み切る
            if path == "/api/start":
                result = RUNNER.start(body)
                self._json({"ok": True, **result})
            elif path == "/api/stop":
                self._json({"ok": True, "was_running": RUNNER.stop()})
            elif path == "/api/graph/start":
                result = GRAPH.start(body)
                self._json({"ok": True, **result})
            elif path == "/api/graph/stop":
                self._json({"ok": True, "was_running": GRAPH.stop()})
            elif path == "/api/auth":
                if RUNNER.running():
                    raise ValueError("収集の実行中は、ログイン状態を変更できません。停止してから登録してください。")
                text = body.get("content")
                if not isinstance(text, str) or not text.strip():
                    raise ValueError("内容が空です。")
                state = parse_auth_upload(text)
                write_auth_state(state)
                self._json({"ok": True, "cookies": len(state["cookies"])})
            else:
                self._error(404, "見つかりません。")
        except ValueError as e:
            self._error(400, str(e))
        except Exception as e:
            self._error(500, f"内部エラー: {e}")


# ----------------------------------------------------------------------------
# 画面(HTML)
# ----------------------------------------------------------------------------

PAGE_HTML = r'''<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>X アカウント収集</title>
<style>
  :root {
    --bg: #f5f6f8; --card: #ffffff; --text: #1c2330; --muted: #5d6778; --line: #dde1e8;
    --accent: #1d5fd6; --accent-text: #ffffff; --ok: #1a7f4b; --ok-bg: #e3f4ea;
    --warn: #96600a; --warn-bg: #fbf0d9; --err: #b4232f; --err-bg: #fbe5e7;
    --run: #1d5fd6; --run-bg: #e3edfc; --code-bg: #0f1520; --code-text: #d7deea;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #11151c; --card: #1a202b; --text: #e4e8ef; --muted: #98a2b3; --line: #2b3342;
      --accent: #6b9cf2; --accent-text: #0b1220; --ok: #5ccf94; --ok-bg: #16352a;
      --warn: #e5b45c; --warn-bg: #3a2f16; --err: #f08590; --err-bg: #3d1d22;
      --run: #8db3f7; --run-bg: #1b2a47; --code-bg: #0a0e15; --code-text: #cdd5e2;
    }
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--text);
         font: 15px/1.6 "Hiragino Sans", "Yu Gothic UI", "Meiryo", system-ui, sans-serif; }
  header { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
           max-width: 1000px; margin: 0 auto; padding: 20px 16px 4px; }
  h1 { font-size: 20px; margin: 0; }
  main { max-width: 1000px; margin: 0 auto; padding: 8px 16px 48px; display: grid; gap: 16px;
         grid-template-columns: minmax(0, 1fr); }
  section { background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 16px 18px; min-width: 0; }
  .grid2 > * { min-width: 0; }
  input[type=file] { max-width: 100%; }
  h2 { font-size: 16px; margin: 0 0 10px; }
  .muted { color: var(--muted); font-size: 13px; }
  .pill { display: inline-block; padding: 3px 12px; border-radius: 999px; font-size: 13px; font-weight: 600;
          background: var(--line); color: var(--muted); }
  .pill.running { background: var(--run-bg); color: var(--run); }
  .pill.ok { background: var(--ok-bg); color: var(--ok); }
  .pill.warn { background: var(--warn-bg); color: var(--warn); }
  .pill.err { background: var(--err-bg); color: var(--err); }
  .row { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
  .grid2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 14px; }
  label { display: block; font-size: 13px; color: var(--muted); margin-bottom: 3px; }
  input[type=text], input[type=number], select, textarea {
    width: 100%; padding: 8px 10px; border: 1px solid var(--line); border-radius: 7px;
    background: var(--bg); color: var(--text); font: inherit; }
  textarea { resize: vertical; min-height: 64px; font-family: ui-monospace, Consolas, monospace; font-size: 13px; }
  input:disabled, select:disabled, textarea:disabled { opacity: .55; }
  button { padding: 8px 18px; border-radius: 7px; border: 1px solid var(--line); background: var(--card);
           color: var(--text); font: inherit; cursor: pointer; }
  button.primary { background: var(--accent); color: var(--accent-text); border-color: var(--accent); font-weight: 600; }
  button.danger { background: var(--err); color: #fff; border-color: var(--err); font-weight: 600; }
  button:disabled { opacity: .45; cursor: not-allowed; }
  .msg { margin-top: 10px; padding: 8px 12px; border-radius: 7px; font-size: 14px; display: none; }
  .msg.show { display: block; }
  .msg.err { background: var(--err-bg); color: var(--err); }
  .msg.ok { background: var(--ok-bg); color: var(--ok); }
  .bar { height: 10px; background: var(--line); border-radius: 999px; overflow: hidden; margin: 8px 0; }
  .bar > div { height: 100%; width: 0; background: var(--accent); transition: width .4s; }
  .stats { display: flex; gap: 22px; flex-wrap: wrap; margin: 6px 0 12px; }
  .stats b { display: block; font-size: 20px; }
  .tabs { display: flex; gap: 6px; margin: 4px 0 8px; }
  .tabs button { padding: 4px 12px; font-size: 13px; }
  .tabs button.on { background: var(--accent); color: var(--accent-text); border-color: var(--accent); }
  pre { margin: 0; padding: 12px; background: var(--code-bg); color: var(--code-text); border-radius: 8px;
        height: 340px; overflow: auto; font: 12.5px/1.55 ui-monospace, Consolas, monospace; white-space: pre-wrap;
        word-break: break-all; }
  .tablewrap { overflow-x: auto; border: 1px solid var(--line); border-radius: 8px; margin-top: 10px; }
  table { border-collapse: collapse; width: 100%; font-size: 13.5px; }
  th, td { padding: 7px 10px; text-align: left; border-bottom: 1px solid var(--line); white-space: nowrap; }
  th { background: var(--bg); color: var(--muted); font-weight: 600; }
  td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
  td.link { max-width: 260px; overflow: hidden; text-overflow: ellipsis; }
  tr:last-child td { border-bottom: 0; }
  img.fig { max-width: 100%; border: 1px solid var(--line); border-radius: 8px; margin-top: 10px; background: #fff; }
  .pager { display: flex; gap: 10px; align-items: center; margin-top: 10px; }
  .radios { display: flex; gap: 20px; flex-wrap: wrap; margin-bottom: 12px; }
  .radios label { display: flex; gap: 6px; align-items: center; color: var(--text); font-size: 14px; margin: 0; }
  .check { display: flex; gap: 6px; align-items: center; color: var(--text); font-size: 14px; margin: 0; }
  details { margin-top: 10px; } summary { cursor: pointer; color: var(--muted); font-size: 13px; }
  @media (max-width: 560px) { section { padding: 14px; } pre { height: 260px; } }
</style>
</head>
<body>
<header>
  <h1>X アカウント収集</h1>
  <span id="pill" class="pill">読み込み中…</span>
</header>
<main>

  <section id="sec-auth">
    <h2>1. ログイン状態</h2>
    <div class="row"><span id="auth-pill" class="pill">確認中</span><span id="auth-text" class="muted"></span></div>
    <details>
      <summary>登録・更新する</summary>
      <p class="muted">Xへのログイン操作は、手元のパソコンのブラウザで、手動で行ってください(この画面では、ログインの自動化はしません)。
        できあがった <b>auth_state.json</b>、または Cookie-Editor の「Export as JSON」の内容を登録します。
        <b>登録した内容を、この画面から読み出すことはできません。</b></p>
      <div class="grid2">
        <div><label for="auth-file">ファイルを選ぶ</label><input id="auth-file" type="file" accept=".json,application/json"></div>
        <div><label for="auth-text-in">または、JSONを貼り付ける</label><textarea id="auth-text-in" spellcheck="false" placeholder='{"cookies": [ ... ]}'></textarea></div>
      </div>
      <div class="row" style="margin-top:10px"><button id="auth-save">登録する</button></div>
      <div id="auth-msg" class="msg"></div>
    </details>
  </section>

  <section id="sec-run">
    <h2>2. 収集</h2>
    <div class="radios">
      <label><input type="radio" name="mode" value="prefix" checked> 英字を指定する(おすすめ)</label>
      <label><input type="radio" name="mode" value="survey"> 登録済みの調査セットを使う</label>
      <label><input type="radio" name="mode" value="list"> CSVのアカウント一覧を使う</label>
    </div>
    <div class="grid2">
      <div id="box-prefix">
        <label for="prefix">英字部分(3〜14文字。後ろに数字が続く名前を探します)</label>
        <input id="prefix" type="text" placeholder="例: StephanieL" autocomplete="off" spellcheck="false">
        <div style="margin-top:10px">
          <label for="seeds">最初に調べるアカウント(任意・1行に1つ)</label>
          <textarea id="seeds" spellcheck="false" placeholder="例: StephanieL55648"></textarea>
        </div>
      </div>
      <div id="box-survey" style="display:none">
        <label for="survey">調査セット</label>
        <select id="survey"></select>
        <div id="survey-desc" class="muted" style="margin-top:6px"></div>
      </div>
      <div id="box-list" style="display:none">
        <label for="list-file">一覧のCSV(<span id="list-dir">inputs/</span> フォルダに置いたもの)</label>
        <div class="row"><select id="list-file" style="flex:1"></select><button id="list-reload" type="button">読み直す</button></div>
        <div style="margin-top:10px">
          <label for="list-column">アカウント名が書かれた列</label>
          <select id="list-column"></select>
        </div>
        <div id="list-info" class="muted" style="margin-top:6px"></div>
        <div class="muted" style="margin-top:6px">一覧の名前だけを調べます(フォロー欄や検索から、対象を増やしません)。
          @付きの名前や https://x.com/名前 の形も読めます。もう一度開始すると、調査済みの名前を飛ばして続きから調べます。</div>
      </div>
      <div>
        <label for="max">1回の実行で調べる新規アカウント数の上限</label>
        <input id="max" type="number" min="1" max="10000" value="10">
        <div class="muted" style="margin-top:4px">1アカウントあたり約40秒かかります(100件で約1時間)。まず少ない件数で試してください。</div>
        <label class="check" style="margin-top:12px"><input id="watchdog" type="checkbox" checked> 止まったときに自動で再起動する(推奨)</label>
      </div>
    </div>
    <div class="row" style="margin-top:14px">
      <button id="btn-start" class="primary">収集を開始</button>
      <button id="btn-stop" class="danger" disabled>停止</button>
      <span class="muted">画面を閉じても、収集は続きます。停止しても、それまでの分は保存されています。</span>
    </div>
    <div id="run-msg" class="msg"></div>
  </section>

  <section id="sec-progress">
    <h2>3. 進捗とログ</h2>
    <div class="bar"><div id="bar"></div></div>
    <div class="stats">
      <div><span class="muted">今回追加したアカウント</span><b id="st-new">–</b></div>
      <div><span class="muted">処理中</span><b id="st-current" style="font-size:16px">–</b></div>
      <div><span class="muted">経過時間</span><b id="st-elapsed">–</b></div>
      <div><span class="muted">記録先</span><b id="st-csv" style="font-size:16px">–</b></div>
    </div>
    <div id="st-result" class="muted"></div>
    <div class="tabs">
      <button id="tab-run" class="on">実行の出力</button>
      <button id="tab-scraper">scraper.log</button>
      <button id="tab-graph">グラフ生成の出力</button>
      <label class="check" style="margin-left:auto"><input id="autoscroll" type="checkbox" checked> 自動で末尾へ</label>
    </div>
    <pre id="log">(まだ実行していません)</pre>
  </section>

  <section id="sec-graph">
    <h2>4. ネットワークグラフ</h2>
    <div class="row">
      <button id="btn-graph-full" class="primary">分析とすべての図を生成</button>
      <button id="btn-graph-fig">論文用の図だけを生成(短時間)</button>
      <button id="btn-graph-stop" class="danger" disabled>停止</button>
      <span id="graph-pill" class="pill">待機中</span>
      <span id="graph-info" class="muted"></span>
    </div>
    <div class="muted" style="margin-top:8px">対象は、「2. 収集」で選んだ調査セット(または英字)です。収集している間は、生成できません。
      論文用の図は、青い丸が対象アカウント、橙色の四角が共通のフォロー先、実線が対象アカウントがフォローしている関係、破線が対象アカウントをフォローしている関係です。
      実線と破線の本数は、「グラフ生成の出力」に表示されます。</div>
    <div id="graph-msg" class="msg"></div>
    <div id="fig-area"></div>
    <div class="tablewrap">
      <table>
        <thead><tr><th>出力ファイル</th><th class="num">サイズ</th><th>更新</th><th></th></tr></thead>
        <tbody id="outputs"><tr><td colspan="4" class="muted">まだ、生成されていません</td></tr></tbody>
      </table>
    </div>
  </section>

  <section id="sec-result">
    <h2>5. 収集結果</h2>
    <div class="row">
      <div style="min-width:220px"><label for="csv-select">CSV</label><select id="csv-select"></select></div>
      <div style="min-width:200px"><label for="search">アカウント名で絞り込む</label><input id="search" type="text" autocomplete="off"></div>
      <div style="align-self:end"><button id="btn-download">CSVをダウンロード</button></div>
    </div>
    <div class="muted" style="margin-top:8px">新しく取得した順に表示します。「取得したフォロー/フォロワー」は、Xの仕様で、先頭の約50件までしか取得できません
      (プロフィールの数が、正確な総数です)。</div>
    <div class="tablewrap">
      <table>
        <thead><tr>
          <th>アカウント名</th><th>作成月</th><th class="num">フォロー数</th><th class="num">フォロワー数</th>
          <th class="num">取得したフォロー</th><th class="num">取得したフォロワー</th><th>プロフィールのリンク</th>
        </tr></thead>
        <tbody id="rows"><tr><td colspan="7" class="muted">CSVがありません</td></tr></tbody>
      </table>
    </div>
    <div class="pager">
      <button id="prev">前へ</button><span id="pageinfo" class="muted"></span><button id="next">次へ</button>
    </div>
  </section>

</main>
<script>
const $ = (s) => document.querySelector(s);
const state = { logSource: 'run', page: 1, lastNew: -1, lastRunning: null, csvTouched: false, csvList: '', graphRunning: null, outputsKey: '' };

async function call(path, body) {
  const opts = { headers: { 'X-Requested-With': 'gui' } };
  if (body !== undefined) {
    opts.method = 'POST';
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  let data = {};
  try { data = await res.json(); } catch (e) { /* JSON以外 */ }
  if (!res.ok) throw new Error(data.error || ('エラー(' + res.status + ')'));
  return data;
}

function show(el, text, kind) {
  el.textContent = text || '';
  el.className = 'msg' + (text ? ' show ' + kind : '');
}
function setPill(el, text, kind) { el.textContent = text; el.className = 'pill ' + (kind || ''); }
function fmtTime(sec) {
  sec = Math.max(0, Math.floor(sec));
  const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
  return (h ? h + '時間' : '') + (h || m ? m + '分' : '') + s + '秒';
}
function fmtDate(epoch) { return new Date(epoch * 1000).toLocaleString('ja-JP'); }

/* ---------- 状態 ---------- */
async function refreshStatus() {
  let st;
  try { st = await call('/api/status'); }
  catch (e) { setPill($('#pill'), '接続できません', 'err'); return; }

  const a = st.auth || {};
  if (!a.exists) { setPill($('#auth-pill'), '未登録', 'err'); $('#auth-text').textContent = 'auth_state.json がありません。登録してください。'; }
  else if (a.broken || !a.logged_in) { setPill($('#auth-pill'), '要確認', 'warn'); $('#auth-text').textContent = 'ログイン済みのCookie(auth_token)が見つかりません。登録し直してください。'; }
  else { setPill($('#auth-pill'), '登録済み', 'ok'); $('#auth-text').textContent = 'Cookie ' + a.cookies + ' 件 / 更新: ' + fmtDate(a.updated_at); }

  if (st.running) setPill($('#pill'), '実行中', 'running');
  else if (!st.has_run) setPill($('#pill'), '待機中', '');
  else if (st.stopped_by_user) setPill($('#pill'), '停止しました', 'warn');
  else if (st.exit_code === 0) setPill($('#pill'), '完了', 'ok');
  else setPill($('#pill'), '終了(要確認)', 'err');

  const g = st.graph || {};
  $('#btn-start').disabled = st.running || !!g.running;
  $('#btn-stop').disabled = !st.running;
  $('#btn-graph-full').disabled = st.running || !!g.running;
  $('#btn-graph-fig').disabled = st.running || !!g.running;
  $('#btn-graph-stop').disabled = !g.running;
  if (g.running) setPill($('#graph-pill'), '実行中', 'running');
  else if (!g.has_run) setPill($('#graph-pill'), '待機中', '');
  else if (g.stopped_by_user) setPill($('#graph-pill'), '停止しました', 'warn');
  else if (g.exit_code === 0) setPill($('#graph-pill'), '完了', 'ok');
  else setPill($('#graph-pill'), '終了(要確認)', 'err');
  $('#graph-info').textContent = g.has_run
    ? [g.survey_name && ('調査セット: ' + g.survey_name), g.figure_only ? '論文用の図だけ' : '分析とすべての図',
       g.running ? (g.last_line || '') : (g.result_text || '')].filter(Boolean).join(' / ')
    : '';
  if (state.graphRunning !== !!g.running) { state.graphRunning = !!g.running; loadOutputs(true); }
  document.querySelectorAll('#sec-run input, #sec-run select, #sec-run textarea').forEach((el) => { el.disabled = st.running; });

  if (st.has_run) {
    const end = st.ended_at || st.now;
    $('#st-elapsed').textContent = fmtTime(end - st.started_at);
    $('#st-new').textContent = st.new_rows + ' 件';
    $('#st-csv').textContent = st.csv || '–';
    const p = st.progress;
    $('#st-current').textContent = p ? p.current + '(' + p.index + '/' + p.total + ')' : (st.running ? '準備中…' : '–');
    // 処理中の1件は、まだ終わっていないので、バーに含めない(正常に完了したときだけ100%)
    const finished = !st.running && !st.stopped_by_user && st.exit_code === 0;
    const done = p ? (finished ? p.total : Math.max(0, p.index - 1)) : 0;
    $('#bar').style.width = (p && p.total ? Math.min(100, Math.round(done / p.total * 100)) : 0) + '%';
    $('#st-result').textContent = st.running ? (st.last_line || '') : (st.result_text || '');

    if (st.new_rows !== state.lastNew || st.running !== state.lastRunning) {
      state.lastNew = st.new_rows; state.lastRunning = st.running;
      loadCsvs(st.csv);
      if (currentMode() === 'list') previewList();     // 調査済み・未調査の件数を更新する
    }
  }
}

/* ---------- ログ ---------- */
async function refreshLog() {
  try {
    const r = await call('/api/log?source=' + state.logSource);
    const box = $('#log');
    const text = r.text || (r.exists ? '(空です)' : '(まだありません)');
    if (box.textContent !== text) {
      box.textContent = text;
      if ($('#autoscroll').checked) box.scrollTop = box.scrollHeight;
    }
  } catch (e) { /* 次回に再試行 */ }
}
function pickTab(source) {
  state.logSource = source;
  $('#tab-run').className = source === 'run' ? 'on' : '';
  $('#tab-scraper').className = source === 'scraper' ? 'on' : '';
  $('#tab-graph').className = source === 'graph' ? 'on' : '';
  refreshLog();
}
$('#tab-run').onclick = () => pickTab('run');
$('#tab-scraper').onclick = () => pickTab('scraper');
$('#tab-graph').onclick = () => pickTab('graph');

/* ---------- 開始・停止 ---------- */
function currentMode() { return document.querySelector('input[name=mode]:checked').value; }
function syncMode() {
  const mode = currentMode();
  $('#box-prefix').style.display = mode === 'prefix' ? '' : 'none';
  $('#box-survey').style.display = mode === 'survey' ? '' : 'none';
  $('#box-list').style.display = mode === 'list' ? '' : 'none';
  if (mode === 'list') previewList();
}
document.querySelectorAll('input[name=mode]').forEach((el) => el.addEventListener('change', syncMode));

/* 対象の指定(収集とグラフ生成で共通) */
function selection() {
  return { mode: currentMode(), prefix: $('#prefix').value.trim(), survey: $('#survey').value,
           list_file: $('#list-file').value, list_column: $('#list-column').value };
}
function selectionReady() {
  const s = selection();
  if (s.mode === 'prefix') return !!s.prefix;
  if (s.mode === 'list') return !!(s.list_file && s.list_column);
  return true;
}

/* ---------- アカウント名の一覧(CSV) ---------- */
const LIST_COLUMN_GUESS = ['screen_name', 'username', 'user_name', 'account', 'アカウント名', 'ユーザー名'];
async function loadInputs() {
  const fileSel = $('#list-file');
  const prev = fileSel.value;
  try {
    const r = await call('/api/inputs');
    $('#list-dir').textContent = r.dir;
    state.inputs = r.files;
    fileSel.textContent = '';
    if (!r.files.length) {
      const o = document.createElement('option'); o.value = ''; o.textContent = '(' + r.dir + ' に CSV がありません)'; fileSel.appendChild(o);
    }
    r.files.forEach((f) => {
      const o = document.createElement('option'); o.value = f.name; o.textContent = f.name + (f.error ? '(読めません)' : ''); fileSel.appendChild(o);
    });
    if (prev && r.files.some((f) => f.name === prev)) fileSel.value = prev;
    fillColumns();
  } catch (e) { $('#list-info').textContent = e.message; }
}
function fillColumns() {
  const colSel = $('#list-column');
  const prev = colSel.value;
  const f = (state.inputs || []).find((x) => x.name === $('#list-file').value);
  colSel.textContent = '';
  const blank = document.createElement('option'); blank.value = ''; blank.textContent = '(列を選んでください)'; colSel.appendChild(blank);
  (f ? f.columns : []).forEach((c) => { const o = document.createElement('option'); o.value = c; o.textContent = c; colSel.appendChild(o); });
  if (f && f.columns.includes(prev)) colSel.value = prev;
  else if (f) { const g = f.columns.find((c) => LIST_COLUMN_GUESS.includes(c.trim().toLowerCase()) || LIST_COLUMN_GUESS.includes(c.trim())); if (g) colSel.value = g; }
  previewList();
  loadOutputs(true);
}
async function previewList() {
  const info = $('#list-info');
  const s = selection();
  const f = (state.inputs || []).find((x) => x.name === s.list_file);
  if (f && f.error) { info.textContent = f.error; return; }
  if (!s.list_file || !s.list_column) { info.textContent = ''; return; }
  try {
    const r = await call('/api/list-preview?file=' + encodeURIComponent(s.list_file) + '&column=' + encodeURIComponent(s.list_column));
    let text = 'アカウント名 ' + r.names + ' 件(調査済み ' + r.already + ' 件 / 未調査 ' + r.remaining + ' 件)。記録先: ' + r.csv + ' / グラフ: ' + r.output_dir;
    if (r.duplicates) text += '。重複 ' + r.duplicates + ' 件は飛ばします';
    if (r.invalid_count) text += '。アカウント名として使えない値 ' + r.invalid_count + ' 件は飛ばします: ' + r.invalid.join(', ') + (r.invalid_count > r.invalid.length ? ' …' : '');
    info.textContent = text;
  } catch (e) { info.textContent = e.message; }
}
$('#list-file').addEventListener('change', fillColumns);
$('#list-column').addEventListener('change', () => { previewList(); loadOutputs(true); });
$('#list-reload').onclick = loadInputs;

$('#btn-start').onclick = async () => {
  const body = {
    ...selection(),
    seeds: $('#seeds').value.split('\n').map((s) => s.trim()).filter(Boolean),
    max_accounts: parseInt($('#max').value, 10),
    watchdog: $('#watchdog').checked,
  };
  show($('#run-msg'), '');
  if (!Number.isInteger(body.max_accounts)) { show($('#run-msg'), '上限の件数を、整数で入力してください。', 'err'); return; }
  try {
    const r = await call('/api/start', body);
    show($('#run-msg'), '収集を開始しました(記録先: ' + r.csv + ')', 'ok');
    state.csvTouched = false; state.lastNew = -1;
    pickTab('run');
    refreshStatus();
  } catch (e) { show($('#run-msg'), e.message, 'err'); }
};

$('#btn-stop').onclick = async () => {
  $('#btn-stop').disabled = true;
  show($('#run-msg'), '停止しています(最大10秒ほどかかります)…', 'ok');
  try {
    await call('/api/stop', {});
    show($('#run-msg'), '停止しました。それまでの分は、CSVに保存されています。', 'ok');
  } catch (e) { show($('#run-msg'), e.message, 'err'); }
  refreshStatus(); refreshLog();
};

/* ---------- ネットワークグラフ ---------- */
function selectionQuery() {
  const s = selection();
  return Object.keys(s).map((k) => k + '=' + encodeURIComponent(s[k])).join('&');
}
async function startGraph(figureOnly) {
  show($('#graph-msg'), '');
  const body = { ...selection(), seeds: [], figure_only: figureOnly };
  try {
    await call('/api/graph/start', body);
    show($('#graph-msg'), 'グラフの生成を開始しました。', 'ok');
    pickTab('graph'); state.outputsKey = '';
    refreshStatus();
  } catch (e) { show($('#graph-msg'), e.message, 'err'); }
}
$('#btn-graph-full').onclick = () => startGraph(false);
$('#btn-graph-fig').onclick = () => startGraph(true);
$('#btn-graph-stop').onclick = async () => {
  try { await call('/api/graph/stop', {}); } catch (e) { show($('#graph-msg'), e.message, 'err'); }
  refreshStatus(); refreshLog();
};
async function loadOutputs(force) {
  const tbody = $('#outputs');
  if (!selectionReady()) {     // 英字や一覧のCSV・列が未指定のときは、問い合わせない
    state.outputsKey = ''; tbody.textContent = ''; $('#fig-area').textContent = '';
    const tr = document.createElement('tr'); const td = cell('「2. 収集」で、英字を入力するか、調査セットか一覧のCSV(と列)を選んでください', 'muted'); td.colSpan = 4; tr.appendChild(td); tbody.appendChild(tr);
    return;
  }
  let r;
  try { r = await call('/api/outputs?' + selectionQuery()); }
  catch (e) { return; }
  const key = r.survey_name + '|' + r.files.map((f) => f.name + ':' + f.mtime + ':' + f.size).join(',');
  if (!force && key === state.outputsKey) return;
  state.outputsKey = key;
  tbody.textContent = '';
  if (!r.files.length) {
    const tr = document.createElement('tr'); const td = cell('まだ、生成されていません(' + r.output_dir + ')', 'muted'); td.colSpan = 4; tr.appendChild(td); tbody.appendChild(tr);
  }
  r.files.forEach((f) => {
    const tr = document.createElement('tr');
    tr.appendChild(cell(f.name)); tr.appendChild(cell((f.size / 1024).toFixed(1) + ' KB', 'num')); tr.appendChild(cell(fmtDate(f.mtime)));
    const td = document.createElement('td');
    const base = '/api/output?' + selectionQuery() + '&file=' + encodeURIComponent(f.name);
    const open = document.createElement('a'); open.href = base; open.target = '_blank'; open.rel = 'noopener'; open.textContent = '開く';
    const dl = document.createElement('a'); dl.href = base + '&download=1'; dl.textContent = 'ダウンロード'; dl.style.marginLeft = '12px';
    td.appendChild(open); td.appendChild(dl); tr.appendChild(td); tbody.appendChild(tr);
  });
  const area = $('#fig-area'); area.textContent = '';
  const fig = r.files.find((f) => f.name === 'network_graph_thesis.png');
  if (fig) {
    const img = document.createElement('img'); img.className = 'fig'; img.alt = '論文用のネットワーク図';
    img.src = '/api/output?' + selectionQuery() + '&file=network_graph_thesis.png&t=' + fig.mtime; area.appendChild(img);
  }
}
['#survey', '#prefix'].forEach((id) => $(id).addEventListener('change', () => loadOutputs(true)));
document.querySelectorAll('input[name=mode]').forEach((el) => el.addEventListener('change', () => loadOutputs(true)));

/* ---------- ログイン状態の登録 ---------- */
$('#auth-file').addEventListener('change', async (ev) => {
  const f = ev.target.files[0];
  if (f) $('#auth-text-in').value = await f.text();
});
$('#auth-save').onclick = async () => {
  show($('#auth-msg'), '');
  try {
    const r = await call('/api/auth', { content: $('#auth-text-in').value });
    $('#auth-text-in').value = ''; $('#auth-file').value = '';
    show($('#auth-msg'), '登録しました(Cookie ' + r.cookies + ' 件)。', 'ok');
    refreshStatus();
  } catch (e) { show($('#auth-msg'), e.message, 'err'); }
};

/* ---------- 調査セット ---------- */
async function loadSurveys() {
  try {
    const r = await call('/api/surveys');
    const sel = $('#survey');
    r.items.forEach((s) => {
      const o = document.createElement('option');
      o.value = s.name; o.textContent = s.name + '  →  ' + s.csv; o.dataset.desc = s.description;
      sel.appendChild(o);
    });
    sel.value = r.default;
    const upd = () => { $('#survey-desc').textContent = (sel.selectedOptions[0] || {}).dataset?.desc || ''; };
    sel.addEventListener('change', upd); upd();
    $('#prefix').maxLength = r.prefix_max;
  } catch (e) { /* 後で再試行できる */ }
}

/* ---------- 結果 ---------- */
async function loadCsvs(preferred) {
  try {
    const r = await call('/api/csvs');
    const sel = $('#csv-select');
    const key = r.files.map((f) => f.name + ':' + f.rows).join('|');
    if (key !== state.csvList) {
      const prev = sel.value;
      state.csvList = key;
      sel.textContent = '';
      r.files.forEach((f) => {
        const o = document.createElement('option');
        o.value = f.name; o.textContent = f.name + '(' + f.rows + ' 件)';
        sel.appendChild(o);
      });
      if (prev && r.files.some((f) => f.name === prev)) sel.value = prev;
    }
    if (preferred && !state.csvTouched && r.files.some((f) => f.name === preferred)) sel.value = preferred;
    loadRows();
  } catch (e) { /* 次回に再試行 */ }
}

function cell(text, cls) {
  const td = document.createElement('td');
  td.textContent = text === undefined || text === null || text === '' ? '–' : String(text);
  if (cls) td.className = cls;
  return td;
}
async function loadRows() {
  const file = $('#csv-select').value;
  const tbody = $('#rows');
  if (!file) { tbody.textContent = ''; const tr = document.createElement('tr'); const td = cell('CSVがありません', 'muted'); td.colSpan = 7; tr.appendChild(td); tbody.appendChild(tr); $('#pageinfo').textContent = ''; return; }
  try {
    const r = await call('/api/accounts?file=' + encodeURIComponent(file) + '&page=' + state.page + '&q=' + encodeURIComponent($('#search').value.trim()));
    tbody.textContent = '';
    r.rows.forEach((a) => {
      const tr = document.createElement('tr');
      tr.appendChild(cell(a.screen_name));
      tr.appendChild(cell(a.account_created_at));
      tr.appendChild(cell(a.following_count, 'num'));
      tr.appendChild(cell(a.followers_count, 'num'));
      tr.appendChild(cell(a.following_collected, 'num'));
      tr.appendChild(cell(a.followers_collected, 'num'));
      const link = cell(a.profile_link, 'link'); link.title = a.profile_link || '';
      tr.appendChild(link);
      tbody.appendChild(tr);
    });
    if (!r.rows.length) { const tr = document.createElement('tr'); const td = cell('該当するアカウントがありません', 'muted'); td.colSpan = 7; tr.appendChild(td); tbody.appendChild(tr); }
    const pages = Math.max(1, Math.ceil(r.total / r.page_size));
    $('#pageinfo').textContent = r.total + ' 件中 / ' + r.page + ' / ' + pages + ' ページ';
    $('#prev').disabled = r.page <= 1;
    $('#next').disabled = r.page >= pages;
  } catch (e) { /* 次回に再試行 */ }
}
$('#csv-select').addEventListener('change', () => { state.csvTouched = true; state.page = 1; loadRows(); });
let searchTimer = null;
$('#search').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => { state.page = 1; loadRows(); }, 300); });
$('#prev').onclick = () => { state.page = Math.max(1, state.page - 1); loadRows(); };
$('#next').onclick = () => { state.page += 1; loadRows(); };
$('#btn-download').onclick = () => {
  const file = $('#csv-select').value;
  if (file) window.location.href = '/api/download?file=' + encodeURIComponent(file);
};

/* ---------- 起動 ---------- */
syncMode();
loadSurveys();
loadInputs();
refreshStatus().then(() => { loadCsvs(); refreshLog(); loadOutputs(true); });
setInterval(() => { if (!document.hidden) { refreshStatus(); refreshLog(); } }, 2000);
setInterval(() => { if (!document.hidden) loadOutputs(false); }, 6000);
</script>
</body>
</html>
'''


# ----------------------------------------------------------------------------
# 起動
# ----------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description="収集システムを、ブラウザの画面から操作します")
    parser.add_argument("--host", default="127.0.0.1",
                        help="待ち受けるアドレス。既定は 127.0.0.1(このPCからのみ)。"
                             "他のPCから使う場合は 0.0.0.0 とし、X_GUI_PASSWORD を設定する")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"ポート番号(既定 {DEFAULT_PORT})")
    args = parser.parse_args()

    Settings.password = os.environ.get("X_GUI_PASSWORD", "")
    extra = {h.strip().lower() for h in os.environ.get("X_GUI_ALLOWED_HOSTS", "").split(",") if h.strip()}
    Settings.allowed_hosts |= extra

    is_loopback = args.host in LOOPBACK_HOSTS
    if not is_loopback and not Settings.password and os.environ.get("X_GUI_ALLOW_OPEN") != "1":
        print("[設定エラー] 他のPCから接続できる状態(--host " + args.host + ")では、パスワードが必須です。\n"
              "  環境変数 X_GUI_PASSWORD を設定して、起動してください。\n"
              "  例(Linux/Mac): X_GUI_PASSWORD='長いパスワード' python gui_server.py --host 0.0.0.0\n"
              "  例(PowerShell): $env:X_GUI_PASSWORD='長いパスワード'; python gui_server.py --host 0.0.0.0\n"
              "  (Dockerで、ポートをこのPCだけに公開する場合は、X_GUI_ALLOW_OPEN=1 でパスワードを省略できます)")
        return survey_config.CONFIG_ERROR_EXIT_CODE

    try:
        server = ThreadingHTTPServer((args.host, args.port), Handler)
    except OSError as e:
        print(f"[起動エラー] ポート {args.port} を使えません: {e}\n  --port で、別の番号を指定してください。")
        return survey_config.CONFIG_ERROR_EXIT_CODE
    server.daemon_threads = True
    try:
        INPUT_DIR.mkdir(exist_ok=True)          # 一覧のCSVを置くフォルダ(無ければ作る)
    except OSError:
        pass

    def shutdown(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, shutdown)

    shown_host = "localhost" if args.host in ("0.0.0.0", "::") else args.host
    print(f"収集システムの操作画面を起動しました: http://{shown_host}:{args.port}/")
    if Settings.password:
        print("  パスワード認証: 有効(ユーザー名は、何でも構いません)")
    print("  終了: Ctrl+C(実行中の収集も、あわせて停止します)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n終了します。")
    finally:
        if GRAPH.running():
            print("実行中のグラフ生成を、停止しています…")
            GRAPH.stop()
        if RUNNER.running():
            print("実行中の収集を、停止しています…")
            RUNNER.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
