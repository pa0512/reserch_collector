"""
config.py

ネットワーク分析・可視化プログラムの設定ファイル。
ここに定義された値を変更するだけで、入出力先やグラフの見た目、
大規模ネットワーク時の挙動を調整できる。
"""

from pathlib import Path

# ── 入出力ディレクトリ ──────────────────────────────
# accounts.csv はコード(main.py等)と同じフォルダに置かれている前提。
# 出力(グラフ画像・分析結果等)は output/ サブフォルダにまとめる。
INPUT_DIR = Path(".")
OUTPUT_DIR = Path("output")

# フォロー/フォロワー関係は、accounts.csv内の
# following_screen_names / followers_screen_names 列(カンマ区切り)から
# 読み込むため、別ファイルは使用しない。
ACCOUNTS_CSV = INPUT_DIR / "accounts.csv"

# ── 出力ファイル形式の有効/無効 ─────────────────────
GENERATE_PNG = True
GENERATE_SVG = True
GENERATE_HTML = True
GENERATE_GRAPHML = True
GENERATE_GEXF = True

# ── ノードラベル表示の閾値 ───────────────────────────
# ノード数がこの値以下なら全ノードのラベルを表示する。
# これを超える場合はTarget Accountのラベルのみ表示する。
LABEL_THRESHOLD = 100

# ノード数がこの値を超える場合、静的画像(PNG/SVG)ではRelated Accountの
# 一部を間引いて描画する(分析結果CSV・HTML版には影響しない)。
LARGE_GRAPH_THRESHOLD = 500

# Target Account数だけで既にLARGE_GRAPH_THRESHOLDを超える場合でも、
# 静的画像にはこの件数までRelated Accountを必ず含める
# (0件になってネットワーク構造が全く見えなくなるのを防ぐため)。
MIN_RELATED_IN_STATIC = 150

# True の場合、フォロー/フォロワー関係が一切ない(次数0の)孤立ノードを
# 可視化(PNG/SVG/HTML)から除外する。
# 孤立ノードは線で何とも繋がらない点として散らばるだけで、繋がっている
# 部分のレイアウト上のスペースを圧迫し、矢印等が見えにくくなる原因になる。
# 分析結果(network_metrics.csv等)やGraphML/GEXFには影響しない
# (孤立ノードもそちらには引き続き含まれる)。
HIDE_ISOLATED_NODES_IN_VISUALIZATION = True

# HTML版(インタラクティブ版)のノード数に上限を設けたい場合は、
# ここに整数を指定する(例: 2000)。Noneの場合は上限を設けず、
# 全ノードを含む(ファイルサイズ・読み込み時間は増えるが、データは完全)。
# 上限を設けた場合も、PNG/SVG同様にTarget Accountは優先的に残し、
# Related Accountから間引く。分析結果CSV・GraphML/GEXFには影響しない。
HTML_MAX_NODES = None

# ── HTML版: ノード配置の固定(完成版として出力する) ─────────────────
# True の場合、ノードの座標をPython側で事前に計算してHTMLに書き込み、
# ブラウザ側の物理演算を無効にする。HTMLを開いた直後からノードが動かず、
# ブラウザでの配置計算も走らないため、読み込みが軽く、毎回同じ配置になる。
# 代わりに、HTML生成時(python network_main.py の実行時)に配置計算の時間がかかる
# (目安: 約4,600ノードで100回反復=1〜2分、約8,000ノードで4〜5分)。
# False の場合は従来どおり、ブラウザ上で物理演算を行いノードが動く。
HTML_FIXED_LAYOUT = True

# 配置計算の反復回数。大きいほど配置の質は上がるが、時間も増える
# (計算時間はほぼ反復回数に比例する)。時間を短くしたい場合は50程度にする。
HTML_LAYOUT_ITERATIONS = 100

# 座標の拡大率。ノードの広がり = HTML_LAYOUT_SCALE_FACTOR × sqrt(ノード数)。
# 大きいほどノード同士の間隔が広がる(ノードが重なって見える場合は大きくする)。
HTML_LAYOUT_SCALE_FACTOR = 100

# True の場合、HTML上でノードをドラッグして動かせなくする
# (誤って配置を崩さないようにしたい場合)。画面全体の移動・拡大縮小は可能。
HTML_LOCK_NODES = False

# ── ノードサイズ(次数に応じてこの範囲にスケーリングする) ──
MIN_NODE_SIZE = 100
MAX_NODE_SIZE = 1000

# Target Account(赤)のノードサイズを決める基準。
# 「フォローしている数」は大きさに一切影響させず、フォロワーだけで決める
# (フォローする=自分が動く行為、フォローされる=他者から選ばれる行為で、意味が違うため)。
#   "followers_count": プロフィールに表示されているフォロワー数(accounts.csvの列)。
#                      フォロー一覧・フォロワー一覧には取得件数の上限(約50件)があり、
#                      実際のフォロワー数が多いアカウントも同じ大きさになってしまうため、
#                      より正確なこちらを既定にしている。値が取得できていない
#                      アカウントは、グラフ上の入次数で代用する。
#   "in_degree":       グラフ上で、そのアカウントに向かう矢印の数(収集できたフォロワーの数)。
#                      図の矢印と大きさが対応するが、上記の取得件数の上限の影響を受ける。
# Related Account(青)の大きさは、従来どおり、つながりの数(次数)で決まる。
TARGET_SIZE_BASIS = "followers_count"

# ── レイアウト ───────────────────────────────────────
# "spring" または "kamada_kawai"
LAYOUT_ALGORITHM = "spring"
SPRING_K = None  # Noneなら自動計算(SPRING_K_MULTIPLIERを使う)
# SPRING_K未指定時、ノード間隔 = SPRING_K_MULTIPLIER / sqrt(ノード数) として計算する。
# 値を大きくするほどノード同士の間隔が広がり、矢印の棒を描くスペースが増える
# (その分、図全体がまばらになり、1枚に収まる見た目の密度は下がる)。
SPRING_K_MULTIPLIER = 4.0
SPRING_ITERATIONS = 50

# ── 描画色 ───────────────────────────────────────────
TARGET_NODE_COLOR = "#e74c3c"   # 赤系: Target Account
RELATED_NODE_COLOR = "#3498db"  # 青系: Related Account
EDGE_COLOR = "#555555"

# ── 静的画像のサイズ ─────────────────────────────────
FIGURE_SIZE = (16, 16)
FIGURE_DPI = 150

# ── 論文用の図(network_graph_thesis.png / .pdf) ─────────────────────
# 通常の図(network_graph.png)とは別に，論文に載せる用の図を作る．
#   - アカウント名・タイトル・凡例の文字は入れない(第三者のアカウント名を伏せるため，
#     凡例は論文のキャプションで説明する)
#   - 色ではなく，形と濃さで区別する(白黒で印刷しても読める)
#     ● = Target(収集対象)，□ = Related(大きさは関係するTargetの数)
#   - ランダムに間引かず，「THESIS_MIN_TARGETS_PER_RELATED件以上のTargetと関係する
#     Related」と，それにつながるTargetだけを描く(論文5章の「共通のRelated」と対応する)
GENERATE_THESIS_FIGURE = True
THESIS_FIGURE_WIDTH_INCH = 7.0     # 2段ぶち抜き(figure*)用．1段に収めるなら 3.3
THESIS_FIGURE_HEIGHT_INCH = 5.4
THESIS_FIGURE_DPI = 300
THESIS_COLOR_TARGET = "#0072B2"    # Target: 青(色覚に配慮した組み合わせ)
THESIS_COLOR_RELATED = "#E69F00"   # Related: 橙
THESIS_COLOR_FOLLOW = "#4d4d4d"     # 実線: Targetがフォローしている関係
THESIS_COLOR_FOLLOWER = "#CC79A7"   # 破線: Targetをフォローしている関係
THESIS_MIN_TARGETS_PER_RELATED = 2
THESIS_LAYOUT_SEED = 7             # 配置の乱数．変えると，別の配置の図ができる

