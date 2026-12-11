"""
network_visualizer.py

構築済みグラフを、静的画像(PNG/SVG)およびインタラクティブHTML(pyvis)、
グラフデータ形式(GraphML/GEXF)として出力するモジュール。

ノード数に応じて、ラベル表示・ノードの間引きなどを自動的に調整する
(config.py の LABEL_THRESHOLD / LARGE_GRAPH_THRESHOLD を参照)。
"""

import re
import json
import time
import random
import networkx as nx
import matplotlib
matplotlib.use("Agg")  # GUI不要のバックエンド(サーバー環境でも動作する)
import matplotlib.pyplot as plt

import config


_SIZE_NOTICE_SHOWN = False


def _scale_to_size(value: float, low: float, high: float) -> float:
    """value を、low〜high の範囲から MIN_NODE_SIZE〜MAX_NODE_SIZE へ線形に変換する"""
    if high == low:
        return (config.MIN_NODE_SIZE + config.MAX_NODE_SIZE) / 2
    ratio = (value - low) / (high - low)
    return config.MIN_NODE_SIZE + ratio * (config.MAX_NODE_SIZE - config.MIN_NODE_SIZE)


def _target_follower_value(attrs: dict, in_degree: int):
    """
    Target Accountの「フォロワーの多さ」を表す値を返す。
    戻り値: (値, 代用したか)
    """
    if config.TARGET_SIZE_BASIS == "followers_count":
        followers = attrs.get("followers_count")
        if followers is not None:
            return float(followers), False
        return float(in_degree), True   # 取得できていない場合は、入次数で代用する
    return float(in_degree), False


def _compute_node_sizes(g: nx.DiGraph, source: nx.DiGraph | None = None) -> dict:
    """
    ノードサイズを計算する。MIN_NODE_SIZE 〜 MAX_NODE_SIZE の範囲に線形スケーリングする。

    - Target Account(赤): フォロワーの多さだけで決まる(config.TARGET_SIZE_BASIS)。
      フォローしている数は影響しない。種類(Target)の中で、最小〜最大のサイズに割り当てる。
    - Related Account(青): 従来どおり、つながりの数(次数)で決まる。

    source: 次数を数える元のグラフ。省略時は g。静的画像のように、間引いた
            サブグラフを描く場合に、間引く前の全体のグラフを渡すと、間引きの影響を
            受けずに(本来の次数で)サイズを決められる。
    """
    global _SIZE_NOTICE_SHOWN
    if source is None:
        source = g

    # ① 全ノード共通の、次数に基づくサイズ(Related Accountはこれを使う)
    degrees = {n: (source.degree(n) if n in source else g.degree(n)) for n in g.nodes()}
    if not degrees:
        return {}
    min_deg, max_deg = min(degrees.values()), max(degrees.values())
    sizes = {n: _scale_to_size(d, min_deg, max_deg) for n, d in degrees.items()}

    # ② Target Accountだけ、フォロワーの多さに基づくサイズで置き換える
    targets = [n for n, d in g.nodes(data=True) if d.get("node_type") == "Target"]
    if targets:
        values, substituted = {}, 0
        for n in targets:
            in_deg = source.in_degree(n) if n in source else g.in_degree(n)
            values[n], used_substitute = _target_follower_value(g.nodes[n], in_deg)
            substituted += used_substitute
        low, high = min(values.values()), max(values.values())
        for n, v in values.items():
            sizes[n] = _scale_to_size(v, low, high)

        if not _SIZE_NOTICE_SHOWN:
            _SIZE_NOTICE_SHOWN = True
            basis = ("プロフィールのフォロワー数" if config.TARGET_SIZE_BASIS == "followers_count"
                     else "グラフ上の入次数")
            note = f"    Target Accountの大きさ: {basis}に基づく(フォロー数は影響しません)"
            if substituted:
                note += f" / フォロワー数が取得できていない{substituted}件は入次数で代用"
            print(note)
    return sizes


def _node_colors(g: nx.DiGraph) -> list:
    return [
        config.TARGET_NODE_COLOR
        if g.nodes[n].get("node_type") == "Target"
        else config.RELATED_NODE_COLOR
        for n in g.nodes()
    ]


def _compute_layout(g: nx.DiGraph, iterations: int | None = None) -> dict:
    """
    ノードの配置座標を計算する。
    iterationsを省略した場合は config.SPRING_ITERATIONS を使う。
    """
    if config.LAYOUT_ALGORITHM == "kamada_kawai" and g.number_of_nodes() > 1:
        try:
            return nx.kamada_kawai_layout(g)
        except Exception:
            pass

    k = config.SPRING_K
    if k is None:
        # networkxのspring_layoutは、kを指定しない場合
        # デフォルトで 1/sqrt(ノード数) を使うが、これだとノード数が
        # 数千に達するような密なグラフでは、ノード同士がほぼ密着して
        # 配置されてしまい、矢印を描くための余白がほぼ無くなる
        # (矢じりだけが点のように見え、棒の部分が見えなくなる)。
        # そこで、SPRING_K未指定時はノード間隔を広めに取るよう、
        # デフォルトの数倍の間隔になるよう調整する。
        n = max(g.number_of_nodes(), 1)
        k = config.SPRING_K_MULTIPLIER / (n ** 0.5)

    if iterations is None:
        iterations = config.SPRING_ITERATIONS
    return nx.spring_layout(g, k=k, iterations=iterations, seed=42)


# screen_nameの末尾の数字部分だけを取り出す正規表現
# (例: "AmandaGarc38852" -> "38852")
_TRAILING_NUMBER_PATTERN = re.compile(r"^[A-Za-z_]+(\d+)$")


def _format_label(node: str, node_type: str) -> str:
    """
    ノードのラベル文字列を作る。

    Target Accountは "AmandaGarc" のような共通の接頭辞を持つ場合が多く、
    そのまま表示すると文字が長くなり図が読みにくくなるため、
    末尾の数字部分だけを表示する(例: "AmandaGarc38852" -> "38852")。
    数字部分が見つからない場合はそのまま表示する。

    Related Accountは、どのようなscreen_nameになるか分からないため、
    そのまま表示する。
    """
    if node_type == "Target":
        match = _TRAILING_NUMBER_PATTERN.match(node)
        if match:
            return match.group(1)
    return node


def _build_labels(g: nx.DiGraph) -> dict:
    """グラフ上の全ノードについて、表示用ラベルの辞書を作る"""
    return {
        n: _format_label(n, d.get("node_type", "Related"))
        for n, d in g.nodes(data=True)
    }


def _remove_isolated_nodes(g: nx.DiGraph) -> nx.DiGraph:
    """
    フォロー/フォロワー関係が一切ない(次数0の)孤立ノードを取り除いた
    コピーを返す。可視化専用の処理で、分析結果には影響しない。
    """
    isolated = [n for n in g.nodes() if g.degree(n) == 0]
    if not isolated:
        return g
    print(f"    孤立ノード(フォロー/フォロワー関係なし) {len(isolated)}件を可視化から除外します。")
    return g.subgraph(set(g.nodes()) - set(isolated)).copy()


def draw_static(g: nx.DiGraph, output_dir) -> None:
    """Matplotlibで静的なPNG/SVG画像を生成する"""
    if not (config.GENERATE_PNG or config.GENERATE_SVG):
        return

    if g.number_of_nodes() == 0:
        print("  [警告] グラフにノードが1つもないため、静的画像の生成をスキップします。")
        return

    print("  静的グラフ画像を生成しています...")

    draw_graph = g
    if config.HIDE_ISOLATED_NODES_IN_VISUALIZATION:
        draw_graph = _remove_isolated_nodes(draw_graph)
        if draw_graph.number_of_nodes() == 0:
            print("  [警告] 孤立ノードを除外した結果、描画対象のノードが0件になりました。")
            return

    if draw_graph.number_of_nodes() > config.LARGE_GRAPH_THRESHOLD:
        draw_graph = _sample_for_static_view(draw_graph)
        print(
            f"    ノード数が多いため、静的画像用に "
            f"{draw_graph.number_of_nodes()}件へ間引いて描画します"
            f"(分析結果CSV・HTML版には影響しません)。"
        )

    pos = _compute_layout(draw_graph)
    sizes_dict = _compute_node_sizes(draw_graph, source=g)
    sizes = [sizes_dict.get(n, config.MIN_NODE_SIZE) for n in draw_graph.nodes()]
    colors = _node_colors(draw_graph)

    plt.figure(figsize=config.FIGURE_SIZE)
    # node_sizeを明示的に渡さないと、matplotlibはデフォルト値(300)で
    # 矢印の端点を計算してしまう。実際のノードサイズは100〜1000と幅が
    # あるため、小さいノードでは矢印が手前で止まって隙間が空き、
    # 大きいノードでは逆に矢印がノードの内側に潜り込んで見えなくなる。
    # ノードごとの実際のサイズ(sizes)を渡すことで、矢印がノードの
    # 境界ちょうどまで伸びるようにする。
    nx.draw_networkx_edges(
        draw_graph, pos, edge_color=config.EDGE_COLOR, arrows=True,
        arrowsize=22, alpha=0.85, width=1.6, node_size=sizes,
        arrowstyle="-|>",
    )
    nx.draw_networkx_nodes(
        draw_graph, pos, node_size=sizes, node_color=colors, alpha=0.85,
        linewidths=0.5, edgecolors="white",
    )

    # Target/Related問わず、間引き後に残っている全ノードにラベルを表示する。
    # Target Accountは数字部分のみの短縮表示にして、文字の密集を抑える。
    labels = _build_labels(draw_graph)
    nx.draw_networkx_labels(draw_graph, pos, labels=labels, font_size=6)

    legend_elements = [
        plt.Line2D([0], [0], marker="o", color="w", label="Target Account (size: followers)",
                    markerfacecolor=config.TARGET_NODE_COLOR, markersize=10),
        plt.Line2D([0], [0], marker="o", color="w", label="Related Account (size: connections)",
                    markerfacecolor=config.RELATED_NODE_COLOR, markersize=10),
    ]
    plt.legend(handles=legend_elements, loc="upper right")
    plt.title(
        f"X Account Follow Network "
        f"(nodes: {g.number_of_nodes()}, edges: {g.number_of_edges()})"
    )
    plt.axis("off")
    plt.tight_layout()

    if config.GENERATE_PNG:
        png_path = output_dir / "network_graph.png"
        try:
            # Pathオブジェクトのまま渡すと、環境によって(特にWindowsで
            # クラウド同期フォルダ上にある場合など)書き込みに失敗する
            # ことがあるため、絶対パスの文字列に変換してから渡す。
            plt.savefig(str(png_path.resolve()), dpi=config.FIGURE_DPI)
            print(f"    network_graph.png を保存しました: {png_path}")
        except OSError as e:
            print(
                f"    [警告] network_graph.png の保存に失敗しました: {e}\n"
                f"    保存先の絶対パス: {png_path.resolve()}\n"
                f"    考えられる原因: OneDrive等のクラウド同期フォルダ上での書き込み競合、"
                f"ウイルス対策ソフトによる書き込みブロック、パスの文字数制限など。"
                f"    処理は継続します(他の出力ファイルには影響しません)。"
            )

    if config.GENERATE_SVG:
        svg_path = output_dir / "network_graph.svg"
        try:
            plt.savefig(str(svg_path.resolve()))
            print(f"    network_graph.svg を保存しました: {svg_path}")
        except OSError as e:
            print(
                f"    [警告] network_graph.svg の保存に失敗しました: {e}\n"
                f"    保存先の絶対パス: {svg_path.resolve()}\n"
                f"    処理は継続します(他の出力ファイルには影響しません)。"
            )

    plt.close()


def draw_thesis_figure(g: nx.DiGraph, output_dir) -> None:
    """
    論文に載せる用の図(network_graph_thesis.png / .pdf)を作る．
    アカウント名・文字は入れず，色と形(青い丸=Target，橙の四角=Related)だけで描く．
    詳しい方針は config.py の「論文用の図」を参照．
    """
    if not getattr(config, "GENERATE_THESIS_FIGURE", False):
        return
    if g.number_of_nodes() == 0:
        return

    print("  論文用の図を生成しています...")
    k_min = config.THESIS_MIN_TARGETS_PER_RELATED
    is_target = {n: (d.get("node_type") == "Target") for n, d in g.nodes(data=True)}
    targets = [n for n, t in is_target.items() if t]
    related = [n for n, t in is_target.items() if not t]

    # Relatedごとに，関係するTargetの数(フォロー先側・フォロワー側のどちらも)を数える
    ntarget = {}
    for n in related:
        nb = set(g.predecessors(n)) | set(g.successors(n))
        ntarget[n] = sum(1 for m in nb if is_target.get(m, False))
    shared = {n for n, k in ntarget.items() if k >= k_min}

    keep = set(shared)
    for t in targets:
        nb = set(g.predecessors(t)) | set(g.successors(t))
        if any((m in shared) or is_target.get(m, False) for m in nb):
            keep.add(t)

    h = g.subgraph(keep).to_undirected()
    tn = [n for n in h if is_target.get(n, False)]
    rn = [n for n in h if not is_target.get(n, False)]
    if h.number_of_nodes() == 0:
        print("  [警告] 条件に合うノードが0件のため，論文用の図をスキップします。")
        return

    n_all_targets = len(targets)
    print(
        f"    描いたノード: Target {len(tn)} / Related {len(rn)}，エッジ {h.number_of_edges()}\n"
        f"    描かなかったTarget: {n_all_targets - len(tn)}件"
        f"(うち孤立(エッジなし) {sum(1 for t in targets if g.degree(t) == 0)}件)\n"
        f"    ↑ この件数を，図のキャプションに書く。"
    )

    n = max(h.number_of_nodes(), 1)
    pos = nx.spring_layout(h, k=1.6 / (n ** 0.5), iterations=300, seed=config.THESIS_LAYOUT_SEED)

    w = config.THESIS_FIGURE_WIDTH_INCH
    hgt = getattr(config, "THESIS_FIGURE_HEIGHT_INCH", w * 0.77)
    c_t = getattr(config, "THESIS_COLOR_TARGET", "#0072B2")
    c_r = getattr(config, "THESIS_COLOR_RELATED", "#E69F00")
    fig, ax = plt.subplots(figsize=(w, hgt))
    # フォロー(Target→相手)は実線，フォロワー(相手→Target)は破線で描き分ける
    # (色だけに頼らず線の種類も変えるので，白黒印刷や色覚の違いでも区別できる)
    c_fol = getattr(config, "THESIS_COLOR_FOLLOW", "#4d4d4d")
    c_fer = getattr(config, "THESIS_COLOR_FOLLOWER", "#CC79A7")
    d = g.subgraph(keep)
    follow_edges = [(u, v) for u, v in d.edges() if is_target.get(u, False)]
    follower_edges = [(u, v) for u, v in d.edges() if not is_target.get(u, False)]
    print(f"    実線(Targetがフォロー) {len(follow_edges)}本 / 破線(Targetをフォロー) {len(follower_edges)}本"
          f"    ↑ この本数を，図のキャプションに書く。")
    nx.draw_networkx_edges(h, pos, edgelist=[(u, v) for u, v in follow_edges], ax=ax,
                           width=0.5, edge_color=c_fol, alpha=0.5, style="solid")
    nx.draw_networkx_edges(h, pos, edgelist=[(u, v) for u, v in follower_edges], ax=ax,
                           width=0.5, edge_color=c_fer, alpha=0.6, style="dashed")
    sizes = [10 + 9 * (ntarget[x] ** 0.5) for x in rn]
    nx.draw_networkx_nodes(
        h, pos, nodelist=rn, ax=ax, node_size=sizes, node_shape="s",
        node_color=c_r, edgecolors="#5a3d00", linewidths=0.5, alpha=0.85,
    )
    nx.draw_networkx_nodes(
        h, pos, nodelist=tn, ax=ax, node_size=12, node_color=c_t,
        edgecolors="white", linewidths=0.3,
    )
    ax.set_axis_off()
    ax.margins(0.02)

    out = {"network_graph_thesis.png": {"dpi": config.THESIS_FIGURE_DPI},
           "network_graph_thesis.pdf": {}}
    for name, kw in out.items():
        path = output_dir / name
        try:
            fig.savefig(str(path.resolve()), bbox_inches="tight", pad_inches=0.02,
                        facecolor="white", **kw)
            print(f"    {name} を保存しました: {path}")
        except OSError as e:
            print(f"    [警告] {name} の保存に失敗しました: {e}")
    plt.close(fig)


def _sample_for_static_view(g: nx.DiGraph) -> nx.DiGraph:
    """静的画像用の間引き(LARGE_GRAPH_THRESHOLD/MIN_RELATED_IN_STATICを使用)"""
    return _sample_graph(g, config.LARGE_GRAPH_THRESHOLD, config.MIN_RELATED_IN_STATIC)


def _sample_graph(g: nx.DiGraph, max_total: int, min_related: int) -> nx.DiGraph:
    """
    Target Accountはすべて残しつつ、Related Accountを間引いたサブグラフを作る。

    Target Account数だけでmax_totalを超えている場合でも、
    Related Accountの表示件数が0にならないよう、min_related件は必ず残す
    (0件になるとフォロー関係が全く見えない図になってしまうため)。
    """
    target_nodes = [n for n, d in g.nodes(data=True) if d.get("node_type") == "Target"]
    related_nodes = [n for n, d in g.nodes(data=True) if d.get("node_type") != "Target"]

    max_related = max_total - len(target_nodes)
    max_related = max(max_related, min_related)
    max_related = min(max_related, len(related_nodes))

    if len(target_nodes) > max_total:
        print(
            f"    [情報] Target Account数({len(target_nodes)}件)だけで"
            f"上限({max_total})を超えています。"
            f"Related Accountは最低{min_related}件を確保して描画します。"
        )

    if len(related_nodes) > max_related:
        random.seed(42)
        related_nodes = random.sample(related_nodes, max_related)

    keep_nodes = set(target_nodes) | set(related_nodes)
    return g.subgraph(keep_nodes).copy()


def draw_interactive(g: nx.DiGraph, output_dir) -> None:
    """pyvisでインタラクティブなHTMLグラフを生成する"""
    if not config.GENERATE_HTML:
        return

    if g.number_of_nodes() == 0:
        print("  [警告] グラフにノードが1つもないため、HTML生成をスキップします。")
        return

    try:
        from pyvis.network import Network
    except ImportError:
        print(
            "  [警告] pyvisがインストールされていないため、HTML生成をスキップします。"
            " `pip install pyvis` でインストールしてください。"
        )
        return

    print("  インタラクティブHTMLグラフを生成しています...")

    draw_graph = g
    if config.HIDE_ISOLATED_NODES_IN_VISUALIZATION:
        draw_graph = _remove_isolated_nodes(draw_graph)
        if draw_graph.number_of_nodes() == 0:
            print("  [警告] 孤立ノードを除外した結果、描画対象のノードが0件になりました。")
            return

    # HTML_MAX_NODESが設定されている場合、HTML版にもノード数の上限を設ける
    # (ファイルサイズ・ブラウザでの動作の軽さを優先したい場合に使う。
    #  既定はNoneで、全ノードを含む)。
    if config.HTML_MAX_NODES is not None and draw_graph.number_of_nodes() > config.HTML_MAX_NODES:
        draw_graph = _sample_graph(draw_graph, config.HTML_MAX_NODES, config.MIN_RELATED_IN_STATIC)
        print(
            f"    HTML_MAX_NODESの設定により、HTML用に"
            f"{draw_graph.number_of_nodes()}件へ間引いて描画します。"
        )

    # cdn_resources="in_line": 描画に必要なJavaScriptライブラリ(vis-network)を
    # 別ファイル(libフォルダ)として書き出すのではなく、HTMLファイル自体に
    # 埋め込む。これにより、network_graph.html 1ファイルだけで完結し、
    # 他の場所に移動したりlibフォルダが無い状態で開いたりしても、
    # 正しく表示されるようになる(デフォルトの"local"だと、HTMLファイルと
    # libフォルダの相対位置がズレた際に描画できなくなる問題があった)。
    net = Network(
        height="900px", width="100%", directed=True,
        bgcolor="#ffffff", font_color="#222222", notebook=False,
        cdn_resources="in_line",
    )

    node_count = draw_graph.number_of_nodes()
    fixed_layout = config.HTML_FIXED_LAYOUT

    # ── ノード配置 ───────────────────────────────────────────────
    # 固定配置モード: Python側で座標を事前計算し、HTMLに書き込む。
    #   ブラウザ側の物理演算は無効にするため、開いた直後からノードが動かない。
    # 物理演算モード: 座標は指定せず、ブラウザ上の物理演算で配置させる(ノードが動く)。
    positions = None
    if fixed_layout:
        print(
            f"    HTML用のノード配置を事前計算しています"
            f"({node_count}ノード、{config.HTML_LAYOUT_ITERATIONS}回反復)。"
            f"ノード数が多い場合は数分かかります..."
        )
        started = time.time()
        raw_positions = _compute_layout(draw_graph, iterations=config.HTML_LAYOUT_ITERATIONS)
        # networkxの座標は-1〜1程度の範囲に収まっているため、vis-networkの
        # ピクセル座標系に合わせて拡大する。拡大率はノード数の平方根に比例させ、
        # ノード数が増えても1ノードあたりの余白が極端に狭くならないようにする。
        scale = config.HTML_LAYOUT_SCALE_FACTOR * (max(node_count, 1) ** 0.5)
        # vis-networkはy軸が下向き、matplotlib(PNG/SVG)は上向きのため、
        # yの符号を反転して、PNG/SVGと同じ向きの配置になるようにする。
        positions = {
            node: (float(x) * scale, -float(y) * scale)
            for node, (x, y) in raw_positions.items()
        }
        print(f"    配置の計算が完了しました(所要時間: {time.time() - started:.0f}秒)")

    # ── vis-networkのオプション ─────────────────────────────────
    # 注意: pyvisのset_options()は、それ以前にbarnes_hut()等で設定した物理演算の
    # 内容を破棄して丸ごと置き換える仕様のため、オプションは1つの辞書に
    # まとめて一度だけ渡す。
    #
    # 共通の軽量化設定:
    # - edges.smooth=False: 曲線ではなく直線で描画する(エッジが多いとカーブ計算が重いため)
    # - interaction.hideEdgesOnDrag / hideEdgesOnZoom: ドラッグ・ズーム中は
    #   一時的にエッジを隠し、操作中の体感速度を向上させる(操作を止めれば再表示)
    options = {
        "edges": {"smooth": False},
        "interaction": {
            "hideEdgesOnDrag": True,
            "hideEdgesOnZoom": True,
            "dragNodes": not (fixed_layout and config.HTML_LOCK_NODES),
        },
    }
    if fixed_layout:
        options["physics"] = {"enabled": False}
    elif node_count > config.LARGE_GRAPH_THRESHOLD:
        # 大規模グラフでは物理演算を軽量なモードにする
        options["physics"] = {
            "solver": "barnesHut",
            "barnesHut": {
                "gravitationalConstant": -3000,
                "springLength": 150,
                "springConstant": 0.001,
            },
            "stabilization": {"enabled": True, "iterations": 150},
        }
    else:
        # pyvisのnet.barnes_hut()の既定値と同じ値を明示する
        # (指定しないとvis-network側の既定値になり、反発力が大きく変わってしまうため)。
        options["physics"] = {
            "solver": "barnesHut",
            "barnesHut": {
                "gravitationalConstant": -80000,
                "centralGravity": 0.3,
                "springLength": 95,
                "springConstant": 0.04,
                "damping": 0.09,
                "avoidOverlap": 0,
            },
            "stabilization": {"enabled": True, "iterations": 150},
        }
    net.set_options(json.dumps(options))

    sizes_dict = _compute_node_sizes(draw_graph, source=g)

    for node, attrs in draw_graph.nodes(data=True):
        node_type = attrs.get("node_type", "Related")
        color = config.TARGET_NODE_COLOR if node_type == "Target" else config.RELATED_NODE_COLOR

        # ツールチップ(マウスホバー時)には、省略せず完全なscreen_nameを表示する
        title_lines = [f"screen_name: {node}", f"node_type: {node_type}"]
        if attrs.get("following_count") is not None:
            title_lines.append(f"following_count: {attrs['following_count']}")
        if attrs.get("followers_count") is not None:
            title_lines.append(f"followers_count: {attrs['followers_count']}")
        if node_type == "Target" and attrs.get("account_created_at"):
            title_lines.append(f"account_created_at: {attrs['account_created_at']}")
        title = "\n".join(title_lines)

        node_kwargs = {}
        if positions is not None:
            # 固定配置モード: 事前計算した座標を指定し、物理演算の対象から外す
            x, y = positions[node]
            node_kwargs = {"x": x, "y": y, "physics": False}

        net.add_node(
            node,
            # 画面上の常時表示ラベルは、Target Accountを数字のみに短縮する
            label=_format_label(node, node_type),
            title=title,
            color=color,
            size=sizes_dict.get(node, config.MIN_NODE_SIZE) / 10,  # pyvisは小さめのスケール
            **node_kwargs,
        )

    for src, dst in draw_graph.edges():
        net.add_edge(src, dst, color=config.EDGE_COLOR, arrows="to")

    html_path = output_dir / "network_graph.html"
    try:
        # net.write_html()は内部で open(path, "w+") を文字コード指定なしで
        # 呼び出しており、Windows(日本語環境)ではシステム既定の文字コード
        # (cp932)が使われてしまう。埋め込まれたライブラリのコード内に
        # cp932で表現できない文字(著作権マーク等)が含まれていると、
        # UnicodeEncodeErrorで書き込みに失敗する。
        # そのため、net.write_html()は使わず、HTML文字列自体は
        # generate_html()で取得した上で、文字コードを明示的にUTF-8に
        # 指定して自前で書き込む。
        html_content = net.generate_html(notebook=False)

        if positions is not None:
            # 固定配置モードでは物理演算(安定化後の自動フィット)が走らないため、
            # そのままだと初期表示が原点付近の一部しか映さない可能性がある。
            # 描画直後に全体が収まるよう、network.fit() を呼ぶ処理を追加する。
            fit_call = "drawGraph();\n              network.fit({animation: false});"
            marker = "drawGraph();\n        </script>"
            if marker in html_content:
                html_content = html_content.replace(
                    marker, fit_call + "\n        </script>", 1
                )
            else:
                print("    [警告] 初期表示の調整用スクリプトを挿入できませんでした。"
                      "表示後にグラフが画面外にある場合は、ブラウザ上でズームアウトしてください。")

        with open(html_path.resolve(), "w", encoding="utf-8") as f:
            f.write(html_content)
        print(f"    network_graph.html を保存しました: {html_path}")
    except OSError as e:
        print(
            f"    [警告] network_graph.html の保存に失敗しました: {e}\n"
            f"    保存先の絶対パス: {html_path.resolve()}\n"
            f"    処理は継続します(他の出力ファイルには影響しません)。"
        )


def save_graph_data(g: nx.DiGraph, output_dir) -> None:
    """GraphML / GEXF形式でグラフデータそのものを保存する"""
    g_clean = _clean_none_attrs(g)

    if config.GENERATE_GRAPHML:
        path = output_dir / "network.graphml"
        try:
            nx.write_graphml(g_clean, str(path.resolve()))
            print(f"  network.graphml を保存しました: {path}")
        except OSError as e:
            print(f"  [警告] network.graphml の保存に失敗しました: {e}（保存先: {path.resolve()}）")

    if config.GENERATE_GEXF:
        path = output_dir / "network.gexf"
        try:
            nx.write_gexf(g_clean, str(path.resolve()))
            print(f"  network.gexf を保存しました: {path}")
        except OSError as e:
            print(f"  [警告] network.gexf の保存に失敗しました: {e}（保存先: {path.resolve()}）")


def _clean_none_attrs(g: nx.DiGraph) -> nx.DiGraph:
    """
    GraphML/GEXF書き出し用に、属性値の型を揃えたコピーを作る。

    following_count等は、Target Accountでは整数、Related Accountや
    取得に失敗したアカウントではNoneになっており、同じ属性キーの中で
    型が混在している。GEXFはこの型の不一致を厳密にチェックする実装の
    バージョンがあり、"Attribute X has type long but value string was given"
    のようなエラーで書き出しに失敗することがある。

    そのため、ここですべてのノードのすべての属性値を文字列に統一する
    (Noneは空文字列に変換する)。表示用のメタデータとしてのみ使われる
    値であり、グラフの構造(ノード・エッジ)自体には影響しない。
    """
    g2 = g.copy()
    for _, attrs in g2.nodes(data=True):
        for k, v in list(attrs.items()):
            attrs[k] = "" if v is None else str(v)
    return g2
