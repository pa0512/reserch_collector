"""
survey_config.py

「調査セット」(surveys.py に定義)を読み込み、検証するモジュール。
収集(main.py など)とネットワーク分析(network_main.py)の両方から使う。
標準ライブラリだけを使うため、ブラウザ用ライブラリがない環境でも読み込める。

単独で実行すると、定義済みの調査セットの一覧と、設定の検証結果を表示する:
    python survey_config.py

アカウント名の一覧(CSV)から、調査セットを作ることもできる(--from-csv。build_list_survey):
    python main.py --from-csv inputs/reserch.csv --column 列名
    -> 一覧の名前だけを調べ、accounts_reserch.csv に記録する(グラフは output_reserch/)
"""

import csv
import dataclasses
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import surveys

# 設定の誤りで終了するときの終了コード。
# run_with_watchdog.py は、この終了コードの場合、再実行しても無駄なので再起動しない。
CONFIG_ERROR_EXIT_CODE = 2

# 調査セット名に使える文字(ファイル名・フォルダ名の一部になるため、安全な文字だけにする)
_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")

# search_prefix の後ろに付けて検索する文字(従来の AmandaGarc1〜9 と同じ方式)
_QUERY_SUFFIXES = "123456789"

# --prefix で指定する英字部分の条件
_PREFIX_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
MIN_PREFIX_LENGTH = 3    # 短すぎると、無関係なアカウントが大量に該当してしまう
MAX_PREFIX_LENGTH = 14   # Xのアカウント名は15文字まで。末尾に、数字が最低1桁必要

# --from-csv(アカウント名の一覧)で使う設定
LIST_INPUT_DIR = Path("inputs")                    # GUIが一覧のCSVを探すフォルダ(コマンドでは、どこのCSVでも指定できる)
LIST_PATTERN_TEXT = r"^[A-Za-z0-9_]{1,15}$"        # Xのアカウント名として使える形(英数字と_、15文字まで)
_SCREEN_NAME_PATTERN = re.compile(LIST_PATTERN_TEXT)
# https://x.com/名前 や twitter.com/名前 の形のURLから、名前の部分を取り出す
_PROFILE_URL_PATTERN = re.compile(
    r"^(?:https?://)?(?:www\.|mobile\.)?(?:x|twitter)\.com/([^/?#\s]+)", re.IGNORECASE
)
# 一覧のCSVの文字コード。Excelで保存したCSV(Shift_JIS系)も読めるようにする
_LIST_ENCODINGS = ("utf-8-sig", "cp932")

try:
    csv.field_size_limit(2 ** 31 - 1)    # 記録のCSVは、フォロー一覧を1セルに入れるため、長いセルがある
except OverflowError:
    pass


class SurveyError(Exception):
    """調査セットの設定に誤りがある。メッセージには、直し方を含める。"""


@dataclass(frozen=True)
class Survey:
    name: str
    description: str
    pattern_text: str
    pattern: re.Pattern
    search_queries: tuple      # Xの検索に使う文字列(空の場合、検索による探索は行わない)
    seeds: tuple               # 最初に調べるアカウント名
    csv_path: Path             # 収集結果の記録先
    output_dir: Path           # ネットワークグラフの出力先
    note: str = ""             # 実行時の表示用の補足(--prefix から自動で作った場合など)
    # --from-csv で作った場合だけ使う。fixed_list のときは、seeds(=一覧の名前)だけを調べ、
    # フォロー欄やXの検索から、候補を増やさない
    fixed_list: bool = False
    source_csv: Path | None = None    # 一覧のCSV
    source_column: str = ""           # アカウント名を読む列
    invalid_names: tuple = ()         # アカウント名として使えないため、飛ばす値
    duplicate_count: int = 0          # 一覧の中で重複していたため、飛ばした件数

    def matches(self, screen_name: str) -> bool:
        """screen_name が、この調査セットの対象かどうか"""
        return bool(self.pattern.match(screen_name))


def _spec_of(name: str) -> dict:
    if name not in surveys.SURVEYS:
        defined = ", ".join(surveys.SURVEYS) or "(なし)"
        raise SurveyError(
            f"調査セット '{name}' は、surveys.py に定義されていません。\n"
            f"  定義済み: {defined}\n"
            f"  新しく追加する場合は、surveys.py の SURVEYS に追加してください。"
        )
    return surveys.SURVEYS[name]


def _resolve_paths(name: str, spec: dict):
    """記録先のCSVと出力先フォルダを決める。省略時は、調査セット名から決まる"""
    if name == surveys.DEFAULT_SURVEY:
        default_csv, default_out = "accounts.csv", "output"      # 従来どおり
    else:
        default_csv, default_out = f"accounts_{name}.csv", f"output_{name}"
    return Path(spec.get("csv", default_csv)), Path(spec.get("output_dir", default_out))


def load_survey(name: str) -> Survey:
    """調査セットを読み込む。設定に誤りがある場合は SurveyError を送出する"""
    if not _NAME_PATTERN.match(name):
        raise SurveyError(
            f"調査セット名 '{name}' に使えない文字が含まれています。"
            f"半角の英数字・アンダースコア・ハイフンだけにしてください"
            f"(ファイル名の一部になるため)。"
        )

    spec = _spec_of(name)

    # ── pattern ──
    pattern_text = spec.get("pattern")
    if not pattern_text:
        raise SurveyError(
            f"調査セット '{name}' に pattern(対象の名前を表す正規表現)がありません。\n"
            f'  例: "pattern": r"^JohnSmith\\d+$"'
        )
    try:
        pattern = re.compile(pattern_text)
    except re.error as e:
        raise SurveyError(
            f"調査セット '{name}' の pattern が、正規表現として正しくありません: {e}\n"
            f"  pattern = {pattern_text!r}"
        )

    # ── examples / non_examples(pattern の書き間違いの検出) ──
    for example in spec.get("examples", []):
        if not pattern.match(example):
            raise SurveyError(
                f"調査セット '{name}' の examples に書かれた '{example}' が、"
                f"pattern に一致しません。pattern か examples を直してください。\n"
                f"  pattern = {pattern_text!r}"
            )
    for example in spec.get("non_examples", []):
        if pattern.match(example):
            raise SurveyError(
                f"調査セット '{name}' の non_examples に書かれた '{example}' が、"
                f"pattern に一致してしまいます(一致しないはずの名前です)。"
                f"pattern を直してください。\n  pattern = {pattern_text!r}"
            )

    # ── seeds ──
    seeds = tuple(spec.get("seeds", []))
    for seed in seeds:
        if not pattern.match(seed):
            raise SurveyError(
                f"調査セット '{name}' の seeds に書かれた '{seed}' が、pattern に一致しません。"
                f"seeds は、pattern に一致する名前にしてください。\n  pattern = {pattern_text!r}"
            )

    # ── 検索の文字列 ──
    if spec.get("search_queries"):
        queries = tuple(spec["search_queries"])
    elif spec.get("search_prefix"):
        queries = tuple(f"{spec['search_prefix']}{d}" for d in _QUERY_SUFFIXES)
    else:
        queries = ()

    # ── 記録先 ──
    csv_path, output_dir = _resolve_paths(name, spec)

    # 別の調査セットと同じCSV・出力先を指していると、データが混ざってしまう
    for other_name, other_spec in surveys.SURVEYS.items():
        if other_name == name:
            continue
        other_csv, other_out = _resolve_paths(other_name, other_spec)
        if other_csv == csv_path:
            raise SurveyError(
                f"調査セット '{name}' と '{other_name}' が、同じCSV({csv_path})を使う設定になっています。"
                f"データが混ざらないよう、どちらかの csv を変えてください。"
            )
        if other_out == output_dir:
            raise SurveyError(
                f"調査セット '{name}' と '{other_name}' が、同じ出力先({output_dir})を使う設定になっています。"
                f"グラフが上書きされないよう、どちらかの output_dir を変えてください。"
            )

    return Survey(
        name=name,
        description=spec.get("description", ""),
        pattern_text=pattern_text,
        pattern=pattern,
        search_queries=queries,
        seeds=seeds,
        csv_path=csv_path,
        output_dir=output_dir,
    )


# ══════════════════════════════════════════════════════════════════
# アカウント名の一覧(CSV)から作る調査セット(--from-csv)
# ══════════════════════════════════════════════════════════════════

def read_list_csv(path: Path):
    """
    一覧のCSVを読み、(列名のリスト, 行のリスト(dict)) を返す。1行目を見出しとして扱う。
    UTF-8(BOMの有無を問わない)と、Excelで保存したShift_JIS系(cp932)を読める。
    """
    path = Path(path)
    if not path.is_file():
        raise SurveyError(f"一覧のCSV {path} が見つかりません。")
    if path.suffix.lower() != ".csv":
        raise SurveyError(f"一覧のファイル {path} は、CSV(拡張子 .csv)にしてください。")
    last_error = None
    for encoding in _LIST_ENCODINGS:
        try:
            with open(path, "r", newline="", encoding=encoding) as f:
                reader = csv.DictReader(f)
                rows = list(reader)
                columns = [c for c in (reader.fieldnames or []) if c is not None]
            break
        except UnicodeDecodeError as e:
            last_error = e
        except csv.Error as e:
            raise SurveyError(f"一覧のCSV {path} を読めません: {e}")
    else:
        raise SurveyError(f"一覧のCSV {path} の文字コードを読めません(UTF-8 か Shift_JIS で保存してください): {last_error}")
    if not columns:
        raise SurveyError(f"一覧のCSV {path} に、見出しの行(1行目の列名)がありません。")
    return columns, rows


def normalize_screen_name(value) -> str:
    """
    一覧のセルの値を、アカウント名の形にそろえる。
    前後の空白、先頭の@を除き、https://x.com/名前 などのURLからは名前の部分を取り出す。
    """
    text = str(value or "").strip()
    m = _PROFILE_URL_PATTERN.match(text)
    if m:
        text = m.group(1)
    return text.lstrip("@").strip()


def is_valid_screen_name(name: str) -> bool:
    return bool(_SCREEN_NAME_PATTERN.match(name))


def _format_columns(columns) -> str:
    return "、".join(f"'{c}'" for c in columns) or "(なし)"


def list_names_from_rows(columns, rows, column: str):
    """
    指定した列から、アカウント名を取り出す。
    返り値: (アカウント名のtuple(一覧の順), 使えない値のtuple, 重複して飛ばした件数)
    重複は、大文字・小文字を区別せずに判定する(Xのアカウント名は区別しないため)。
    """
    if not column:
        raise SurveyError(
            "アカウント名を読む列を、--column で指定してください。\n"
            f"  このCSVの列: {_format_columns(columns)}"
        )
    if column not in columns:
        raise SurveyError(
            f"列 '{column}' が、一覧のCSVにありません(大文字・小文字、空白も区別します)。\n"
            f"  このCSVの列: {_format_columns(columns)}"
        )
    names, invalid, seen = [], [], set()
    duplicates = 0
    for row in rows:
        raw = row.get(column)
        name = normalize_screen_name(raw)
        if not name:
            continue                          # 空のセルは、数えずに飛ばす
        if not is_valid_screen_name(name):
            invalid.append(str(raw).strip())
            continue
        key = name.lower()
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        names.append(name)
    return tuple(names), tuple(invalid), duplicates


def _same_path(a: Path, b: Path) -> bool:
    """同じファイルを指すか(Windowsでは大文字・小文字を区別しないため、小文字にして比べる)"""
    return str(Path(a).resolve()).lower() == str(Path(b).resolve()).lower()


def build_list_survey(csv_file, column: str) -> Survey:
    """
    アカウント名の一覧(CSV)から、調査セットを作る。surveys.py への記載は不要。

    - 調べる対象: 一覧の名前だけ(フォロー欄やXの検索から、候補を増やさない)
    - 記録先    : accounts_<一覧のファイル名>.csv / 出力先: output_<一覧のファイル名>
      (例: inputs/reserch.csv -> accounts_reserch.csv / output_reserch)
    """
    source = Path(csv_file)
    stem = source.stem
    if not _NAME_PATTERN.match(stem):
        raise SurveyError(
            f"一覧のファイル名 '{source.name}' に使えない文字が含まれています。"
            f"記録先のファイル名(accounts_{stem}.csv)になるため、"
            f"半角の英数字・アンダースコア・ハイフンだけの名前に変えてください(例: reserch.csv)。"
        )
    columns, rows = read_list_csv(source)
    names, invalid, duplicates = list_names_from_rows(columns, rows, column)
    if not names:
        raise SurveyError(
            f"一覧のCSV {source} の列 '{column}' に、アカウント名として使える値が1件もありません"
            f"(使えない値 {len(invalid)} 件)。"
        )

    csv_path, output_dir = Path(f"accounts_{stem}.csv"), Path(f"output_{stem}")
    if _same_path(source, csv_path):
        raise SurveyError(
            f"一覧のCSVと記録先が、同じファイル({csv_path})になってしまいます。一覧のファイル名を変えてください。"
        )
    for other_name, other_spec in surveys.SURVEYS.items():
        other_csv, other_out = _resolve_paths(other_name, other_spec)
        if _same_path(other_csv, csv_path) or _same_path(other_out, output_dir):
            raise SurveyError(
                f"一覧 {source.name} の記録先({csv_path} / {output_dir})が、"
                f"調査セット '{other_name}' と重なっています。一覧のファイル名を変えてください。"
            )

    # 記録先がすでにあり、一覧にない名前の記録が入っている場合は、別の調査(--prefix など)の
    # 記録と重なっている可能性があるので、混ぜずに止める
    if csv_path.exists():
        listed = {n.lower() for n in names}
        try:
            with open(csv_path, "r", newline="", encoding="utf-8-sig") as f:
                recorded = [r.get("screen_name", "") for r in csv.DictReader(f)]
        except (OSError, csv.Error, UnicodeDecodeError) as e:
            raise SurveyError(f"記録先 {csv_path} を読めません: {e}")
        foreign = [n for n in recorded if n and n.lower() not in listed]
        if foreign:
            sample = ", ".join(foreign[:5]) + (" など" if len(foreign) > 5 else "")
            raise SurveyError(
                f"記録先 {csv_path} に、一覧 {source.name} にない名前の記録が {len(foreign)} 件あります({sample})。\n"
                f"  別の調査の記録と重なっている可能性があるため、止めました。\n"
                f"  別の調査の場合は、一覧のファイル名を変えてください。"
                f"一覧から名前を消した場合は、その名前を一覧に戻すか、記録先のファイル名を変えて退避してください。"
            )

    skipped = []
    if invalid:
        skipped.append(f"使えない値 {len(invalid)} 件")
    if duplicates:
        skipped.append(f"重複 {duplicates} 件")
    return Survey(
        name=stem,
        description=f"一覧 {source.name} の列 '{column}' のアカウント {len(names)} 件",
        pattern_text=LIST_PATTERN_TEXT,
        pattern=_SCREEN_NAME_PATTERN,
        search_queries=(),
        seeds=names,
        csv_path=csv_path,
        output_dir=output_dir,
        note=(f"--from-csv {source} --column {column}: 一覧のアカウント名 {len(names)} 件だけを調べます"
              + (f"({'、'.join(skipped)}は飛ばします)" if skipped else "")),
        fixed_list=True,
        source_csv=source,
        source_column=column,
        invalid_names=invalid,
        duplicate_count=duplicates,
    )


# ══════════════════════════════════════════════════════════════════
# コマンドライン用の補助
# ══════════════════════════════════════════════════════════════════

def add_survey_arguments(parser) -> None:
    """argparseのパーサーに、調査セットを選ぶための引数を追加する"""
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--survey", default=None, metavar="名前",
        help=f"調査セット名(surveys.py に定義)。省略すると '{surveys.DEFAULT_SURVEY}'",
    )
    group.add_argument(
        "--prefix", default=None, metavar="英字",
        help="調べるアカウント名の英字部分(例: StephanieL)。surveys.py に書かずに、"
             "『英字+数字』の名前を調べる。記録先は accounts_英字(小文字).csv に自動で決まる",
    )
    group.add_argument(
        "--from-csv", default=None, metavar="CSVファイル",
        help="アカウント名の一覧(CSV)を読み、その名前だけを調べる(フォロー欄や検索から候補を増やさない)。"
             "--column で列を指定する。記録先は accounts_ファイル名.csv に自動で決まる",
    )
    parser.add_argument(
        "--column", default=None, metavar="列名",
        help="--from-csv と一緒に使う。アカウント名が書かれた列の名前(1行目の見出し)",
    )
    parser.add_argument(
        "--seed", action="append", default=None, metavar="アカウント名",
        help="--prefix と一緒に使う。最初に調べるアカウント名(複数回指定できる)",
    )
    parser.add_argument(
        "--list-surveys", action="store_true",
        help="定義済みの調査セットを一覧表示して終了する",
    )


def _count_rows(csv_path: Path):
    """記録済みのアカウント数(データ行の数)。ファイルがなければ None"""
    if not csv_path.exists():
        return None
    try:
        with open(csv_path, "r", newline="", encoding="utf-8-sig") as f:
            return sum(1 for _ in csv.DictReader(f))
    except (OSError, csv.Error):
        return None


def print_survey_list() -> None:
    """定義済みの調査セットと、設定の検証結果を表示する"""
    print("定義済みの調査セット:")
    for name in surveys.SURVEYS:
        mark = "  (引数なしのとき使われる)" if name == surveys.DEFAULT_SURVEY else ""
        print(f"\n  ■ {name}{mark}")
        try:
            s = load_survey(name)
        except SurveyError as e:
            print(f"    [設定エラー] {e}")
            continue
        rows = _count_rows(s.csv_path)
        recorded = "まだ記録なし" if rows is None else f"{rows}件記録済み"
        print(f"    説明      : {s.description or '(なし)'}")
        print(f"    パターン  : {s.pattern_text}")
        print(f"    記録先CSV : {s.csv_path}  ({recorded})")
        print(f"    出力先    : {s.output_dir}")
        print(f"    検索の起点: 検索 {len(s.search_queries)}件 / seeds {len(s.seeds)}件")

    # surveys.py に無い記録(--prefix で作られたもの)も、見つかれば表示する
    defined_csvs = {str(_resolve_paths(n, spec)[0]) for n, spec in surveys.SURVEYS.items()}
    extra = sorted(p for p in Path(".").glob("accounts_*.csv") if str(p) not in defined_csvs)
    if extra:
        print("\n  ■ --prefix で作られた記録(英字部分の大文字・小文字は区別されません)")
        for p in extra:
            name = p.stem[len("accounts_"):]
            rows = _count_rows(p)
            print(f"    {p}  ({'?' if rows is None else rows}件記録済み)  ->  --prefix {name}")
    print()


def _validate_prefix(prefix: str) -> None:
    if not _PREFIX_PATTERN.match(prefix):
        raise SurveyError(
            f"--prefix '{prefix}' に使えない文字が含まれています。"
            f"半角の英字で始まり、英数字とアンダースコアだけにしてください(例: StephanieL)。"
        )
    if len(prefix) < MIN_PREFIX_LENGTH:
        raise SurveyError(
            f"--prefix '{prefix}' が短すぎます({MIN_PREFIX_LENGTH}文字以上にしてください)。"
            f"短いと、無関係なアカウントが大量に該当してしまいます。"
        )
    if len(prefix) > MAX_PREFIX_LENGTH:
        raise SurveyError(
            f"--prefix '{prefix}' が長すぎます({MAX_PREFIX_LENGTH}文字以下にしてください)。"
            f"Xのアカウント名は15文字までで、末尾に数字が最低1桁必要なためです。"
        )


def find_survey_by_prefix(prefix: str):
    """定義済みの調査セットのうち、search_prefix が同じ(大文字・小文字は区別しない)ものの名前"""
    for name, spec in surveys.SURVEYS.items():
        search_prefix = spec.get("search_prefix")
        if search_prefix and search_prefix.lower() == prefix.lower():
            return name
    return None


def build_prefix_survey(prefix: str, seeds=()) -> Survey:
    """
    英字部分(prefix)だけから、調査セットを作る。surveys.py への記載は不要。

    - パターン    : prefix の後ろに数字が続く名前(大文字・小文字は区別しない。Xのアカウント名は区別しないため)
    - 検索の文字列: prefix + 1〜9
    - 記録先      : accounts_<prefix(小文字)>.csv / 出力先: output_<prefix(小文字)>
    同じ英字の調査セットが surveys.py に定義済みなら、新しく作らず、そちらを使う
    (同じアカウント群のデータが、2つのCSVに分かれないようにするため)。
    """
    _validate_prefix(prefix)
    seeds = tuple(dict.fromkeys(seeds))      # 重複を除く(順序は保つ)

    existing = find_survey_by_prefix(prefix)
    if existing:
        base = load_survey(existing)
        for seed in seeds:
            if not base.matches(seed):
                raise SurveyError(f"--seed '{seed}' が、調査セット '{existing}' のパターンに一致しません。\n"
                                  f"  pattern = {base.pattern_text!r}")
        return dataclasses.replace(
            base,
            seeds=tuple(dict.fromkeys(base.seeds + seeds)),
            note=f"--prefix {prefix} に対応する、定義済みの調査セット '{existing}' を使います",
        )

    name = prefix.lower()
    if name in surveys.SURVEYS:
        raise SurveyError(
            f"--prefix '{prefix}' から作る名前 '{name}' が、surveys.py の別の調査セットと重なっています。\n"
            f"  その調査セットを使う場合は --survey {name}、別の英字を調べる場合は、別の --prefix を指定してください。"
        )

    pattern_text = rf"(?i)^{re.escape(prefix)}\d+$"
    pattern = re.compile(pattern_text)
    for seed in seeds:
        if not pattern.match(seed):
            raise SurveyError(f"--seed '{seed}' が、--prefix '{prefix}' + 数字 の形になっていません。")

    csv_path, output_dir = Path(f"accounts_{name}.csv"), Path(f"output_{name}")
    for other_name, other_spec in surveys.SURVEYS.items():
        other_csv, other_out = _resolve_paths(other_name, other_spec)
        if other_csv == csv_path or other_out == output_dir:
            raise SurveyError(
                f"--prefix '{prefix}' の記録先({csv_path} / {output_dir})が、"
                f"調査セット '{other_name}' と重なっています。別の --prefix を指定してください。"
            )

    return Survey(
        name=name,
        description=f"--prefix {prefix}(英字部分 {prefix} + 数字)",
        pattern_text=pattern_text,
        pattern=pattern,
        search_queries=tuple(f"{prefix}{d}" for d in _QUERY_SUFFIXES),
        seeds=seeds,
        csv_path=csv_path,
        output_dir=output_dir,
        note=f"--prefix {prefix} から、調査セットを自動で作りました(surveys.py への記載は不要です)",
    )


def resolve_survey(args) -> Survey:
    """
    コマンドライン引数から調査セットを決める。
    --list-surveys の場合は、一覧を表示して終了する。
    設定に誤りがある場合は、メッセージを表示して、終了コード2で終了する。
    """
    if getattr(args, "list_surveys", False):
        print_survey_list()
        sys.exit(0)

    prefix = getattr(args, "prefix", None)
    seeds = getattr(args, "seed", None) or []
    if seeds and not prefix:
        print("[調査セットの設定エラー] --seed は、--prefix と一緒に指定してください。"
              "(--survey の場合は、surveys.py の seeds に書きます)")
        sys.exit(CONFIG_ERROR_EXIT_CODE)

    from_csv = getattr(args, "from_csv", None)
    column = getattr(args, "column", None)
    if column and not from_csv:
        print("[調査セットの設定エラー] --column は、--from-csv と一緒に指定してください。")
        sys.exit(CONFIG_ERROR_EXIT_CODE)

    name = args.survey or surveys.DEFAULT_SURVEY
    try:
        if from_csv:
            return build_list_survey(from_csv, column or "")
        if prefix:
            return build_prefix_survey(prefix, seeds)
        return load_survey(name)
    except SurveyError as e:
        print(f"[調査セットの設定エラー] {e}")
        sys.exit(CONFIG_ERROR_EXIT_CODE)


def describe(survey: Survey) -> str:
    """実行の最初に表示する、調査セットの要約(どの設定で動いているかを明示するため)"""
    text = (
        f"調査セット: {survey.name}  /  パターン: {survey.pattern_text}\n"
        f"記録先CSV: {survey.csv_path}  /  グラフ出力先: {survey.output_dir}"
    )
    if survey.note:
        text += f"\n({survey.note})"
    if survey.invalid_names:
        shown = ", ".join(repr(v) for v in survey.invalid_names[:10])
        more = f" ほか {len(survey.invalid_names) - 10} 件" if len(survey.invalid_names) > 10 else ""
        text += f"\nアカウント名として使えないため、飛ばす値: {shown}{more}"
    return text


if __name__ == "__main__":
    print_survey_list()