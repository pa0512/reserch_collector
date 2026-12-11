"""
network_builder.py

読み込んだCSVデータから、NetworkXの有向グラフ(DiGraph)を構築する。

エッジの向き:
  following.csv の "target_screen_name, following_screen_name" は
      target_screen_name -> following_screen_name
  (targetがfollowing_screen_nameをフォローしている)

  followers.csv の "target_screen_name, follower_screen_name" は
      follower_screen_name -> target_screen_name
  (follower_screen_nameがtargetをフォローしている)

  同じ有向関係がfollowing.csvとfollowers.csvの両方から得られる場合でも、
  add_edgeは同じ(u, v)ペアに対して上書きするだけなので、
  自動的に重複エッジは作られない。
"""

import pandas as pd
import networkx as nx


def build_graph(
    accounts: pd.DataFrame, following: pd.DataFrame, followers: pd.DataFrame
) -> nx.DiGraph:
    g = nx.DiGraph()

    # 1. Target Accountをノードとして追加(属性も付与)
    for _, row in accounts.iterrows():
        g.add_node(
            row["screen_name"],
            node_type="Target",
            account_created_at=row.get("account_created_at", "") or "",
            profile_link=row.get("profile_link", "") or "",
            following_count=_safe_int(row.get("following_count")),
            followers_count=_safe_int(row.get("followers_count")),
        )

    # 2. following.csv からエッジを追加(target -> following)
    for _, row in following.iterrows():
        src = row["target_screen_name"]
        dst = row["following_screen_name"]
        _ensure_node(g, src)
        _ensure_node(g, dst)
        g.add_edge(src, dst)

    # 3. followers.csv からエッジを追加(follower -> target)
    for _, row in followers.iterrows():
        target = row["target_screen_name"]
        follower = row["follower_screen_name"]
        _ensure_node(g, target)
        _ensure_node(g, follower)
        g.add_edge(follower, target)

    print(
        f"グラフ構築完了: ノード数={g.number_of_nodes()}, "
        f"エッジ数={g.number_of_edges()}"
    )
    target_count = sum(1 for _, d in g.nodes(data=True) if d.get("node_type") == "Target")
    related_count = g.number_of_nodes() - target_count
    print(f"  Target Account: {target_count}件, Related Account: {related_count}件")

    return g


def _ensure_node(g: nx.DiGraph, screen_name: str) -> None:
    """
    ノードがまだ存在しない場合、Related Accountとして追加する。
    既にTarget Accountとして存在する場合は何もしない
    (後からaccounts.csvに追加された場合、自動的にTargetとして扱われる)。
    """
    if screen_name not in g:
        g.add_node(
            screen_name,
            node_type="Related",
            account_created_at="",
            profile_link="",
            following_count=None,
            followers_count=None,
        )


def _safe_int(value):
    if value is None:
        return None
    value = str(value).strip()
    if value == "" or value.lower() == "nan":
        return None
    value = value.replace(",", "")  # "1,234" のようなカンマ区切りにも対応
    try:
        return int(float(value))
    except ValueError:
        return None