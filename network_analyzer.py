"""
network_analyzer.py

構築済みのグラフに対して、基本的なネットワーク分析指標を計算し、
CSVとして出力するモジュール。

- degree / in_degree / out_degree
- betweenness_centrality
- pagerank
- Weakly Connected Components (weak_component_id)
- Strongly Connected Components (strong_component_id)
"""

import csv
import networkx as nx


def analyze(g: nx.DiGraph) -> dict:
    """
    グラフを分析し、各ノードの指標を計算する。
    戻り値は {"metrics": {...}, "weak_components": [...], "strong_components": [...]}
    """
    print("ネットワーク分析指標を計算しています...")

    degree = dict(g.degree())
    in_degree = dict(g.in_degree())
    out_degree = dict(g.out_degree())

    # 媒介中心性は計算コストが高いため、ノード数が多い場合は
    # 近似計算(サンプリング)に切り替える
    node_count = g.number_of_nodes()
    try:
        if node_count > 2000:
            print(
                f"  ノード数が{node_count}件と多いため、"
                f"媒介中心性は近似計算(サンプリング)を使用します。"
            )
            k = min(500, node_count)
            betweenness = nx.betweenness_centrality(g, k=k, seed=42)
        else:
            betweenness = nx.betweenness_centrality(g)
    except ModuleNotFoundError as e:
        print(
            f"  [警告] 媒介中心性の計算に必要なパッケージが不足しています({e})。"
            f"0で埋めて処理を続行します。`pip install scipy` 等をお試しください。"
        )
        betweenness = {n: 0.0 for n in g.nodes()}

    try:
        pagerank = nx.pagerank(g)
    except nx.PowerIterationFailedConvergence:
        print("  [警告] PageRankの計算が収束しませんでした。0で埋めます。")
        pagerank = {n: 0.0 for n in g.nodes()}
    except ModuleNotFoundError as e:
        print(
            f"  [警告] PageRankの計算に必要なパッケージが不足しています({e})。"
            f"0で埋めて処理を続行します。`pip install scipy` をお試しください。"
        )
        pagerank = {n: 0.0 for n in g.nodes()}

    # Weakly Connected Components
    weak_components = list(nx.weakly_connected_components(g))
    weak_component_id = {}
    for i, component in enumerate(weak_components):
        for node in component:
            weak_component_id[node] = i

    # Strongly Connected Components
    strong_components = list(nx.strongly_connected_components(g))
    strong_component_id = {}
    for i, component in enumerate(strong_components):
        for node in component:
            strong_component_id[node] = i

    metrics = {}
    for node, attrs in g.nodes(data=True):
        metrics[node] = {
            "screen_name": node,
            "node_type": attrs.get("node_type", "Related"),
            "degree": degree.get(node, 0),
            "in_degree": in_degree.get(node, 0),
            "out_degree": out_degree.get(node, 0),
            "betweenness_centrality": betweenness.get(node, 0.0),
            "pagerank": pagerank.get(node, 0.0),
            "weak_component_id": weak_component_id.get(node, -1),
            "strong_component_id": strong_component_id.get(node, -1),
        }

    print(
        f"  Weakly Connected Components: {len(weak_components)}個, "
        f"Strongly Connected Components: {len(strong_components)}個"
    )

    return {
        "metrics": metrics,
        "weak_components": weak_components,
        "strong_components": strong_components,
    }


def save_metrics_csv(analysis_result: dict, path) -> None:
    metrics = analysis_result["metrics"]
    fieldnames = [
        "screen_name",
        "node_type",
        "degree",
        "in_degree",
        "out_degree",
        "betweenness_centrality",
        "pagerank",
        "weak_component_id",
        "strong_component_id",
    ]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in metrics.values():
            writer.writerow(row)
    print(f"  network_metrics.csv を保存しました: {path}")


def save_component_metrics_csv(analysis_result: dict, path) -> None:
    """コンポーネントごとのノード数をCSVとして出力する"""
    rows = []
    for i, component in enumerate(analysis_result["weak_components"]):
        rows.append({"component_type": "weak", "component_id": i, "node_count": len(component)})
    for i, component in enumerate(analysis_result["strong_components"]):
        rows.append({"component_type": "strong", "component_id": i, "node_count": len(component)})

    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=["component_type", "component_id", "node_count"])
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    print(f"  component_metrics.csv を保存しました: {path}")