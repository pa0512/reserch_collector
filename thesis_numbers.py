"""
thesis_numbers.py

卒業論文(4〜6章)の数値を、収集したCSV(accounts.csv)から再計算するスクリプト。

使い方:
    python thesis_numbers.py accounts.csv

必要なもの: Python 3 と networkx(pip install networkx)
結果は、画面に表示され、同じフォルダの thesis_numbers_result.json にも保存されます。

注意: 論文に使う数値は、使うCSVを固定(コピーして保管)して、そのファイルで計算してください。
      収集を続けてCSVが増えると、数値は変わります。
"""
import csv, collections
import csv, re, collections, json, sys
import csv, re, statistics as st, collections, sys, json
import networkx as nx

def basic_and_graph(CSV, out_path=None):
    csv.field_size_limit(2**31-1)
    P = CSV
    rows = list(csv.DictReader(open(P, encoding="utf-8-sig", newline="")))
    out = {}
    names = [r["screen_name"] for r in rows]
    out["n_rows"] = len(rows); out["n_unique"] = len(set(n.lower() for n in names))
    out["pattern_match"] = sum(1 for n in names if re.fullmatch(r"(?i)AmandaGarc\d+", n))
    dig = collections.Counter(len(re.sub(r"\D", "", n)) for n in names); out["digit_len_dist"] = dict(sorted(dig.items()))
    out["created_missing"] = sum(1 for r in rows if not r["account_created_at"])
    cm = collections.Counter(r["account_created_at"] for r in rows if r["account_created_at"])
    def keyf(s):
        m = re.match(r"(\d+)年(\d+)月", s); return (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    out["created_by_month"] = sorted(cm.items(), key=lambda kv: keyf(kv[0]))
    out["created_top3"] = cm.most_common(3)
    def num(v):
        try: return int(v)
        except: return None
    for f in ("following_count", "followers_count"):
        v = [num(r[f]) for r in rows]; ok = [x for x in v if x is not None]
        out[f] = {"missing": len(v) - len(ok), "median": st.median(ok), "mean": round(st.mean(ok), 1), "max": max(ok), "zero": sum(1 for x in ok if x == 0), "le10": sum(1 for x in ok if x <= 10)}
    out["profile_link_nonempty"] = sum(1 for r in rows if r["profile_link"].strip())
    L = lambda cell: [x.strip() for x in (cell or "").split(",") if x.strip()]
    fo = {r["screen_name"]: L(r["following_screen_names"]) for r in rows}
    fr = {r["screen_name"]: L(r["followers_screen_names"]) for r in rows}
    for lab, d, cnt in (("following", fo, "following_count"), ("followers", fr, "followers_count")):
        sizes = [len(d[r["screen_name"]]) for r in rows]
        out[lab + "_collected"] = {"total": sum(sizes), "mean": round(st.mean(sizes), 1), "max": max(sizes), "zero_rows": sum(1 for s in sizes if s == 0),
                                   "at_most_50": sum(1 for s in sizes if s <= 50), "gt_50": sum(1 for s in sizes if s > 50)}
        trunc = [(num(r[cnt]), len(d[r["screen_name"]])) for r in rows if num(r[cnt]) is not None]
        out[lab + "_truncated"] = {"count_gt_collected": sum(1 for c, k in trunc if c > k), "of": len(trunc),
                                   "count_gt50": sum(1 for c, k in trunc if c > 50), "collected_ge_count_when_count_le50": sum(1 for c, k in trunc if c <= 50 and k >= c), "count_le50": sum(1 for c, k in trunc if c <= 50)}
    G = nx.DiGraph(); targets = set(names); G.add_nodes_from(targets)
    for t, lst in fo.items():
        for x in lst:
            if x != t: G.add_edge(t, x)
    for t, lst in fr.items():
        for x in lst:
            if x != t: G.add_edge(x, t)
    out["graph"] = {"nodes": G.number_of_nodes(), "targets": len(targets), "related": G.number_of_nodes() - len(targets), "edges": G.number_of_edges()}
    tt = [(u, v) for u, v in G.edges if u in targets and v in targets]
    out["edges_target_to_target"] = len(tt)
    out["reciprocal_pairs_total"] = sum(1 for u, v in G.edges if G.has_edge(v, u) and u < v)
    out["reciprocal_pairs_target_target"] = sum(1 for u, v in tt if G.has_edge(v, u) and u < v)
    wcc = sorted((len(c) for c in nx.weakly_connected_components(G)), reverse=True)
    scc = sorted((len(c) for c in nx.strongly_connected_components(G)), reverse=True)
    out["wcc"] = {"n": len(wcc), "largest": wcc[:5], "singletons": sum(1 for s in wcc if s == 1)}
    out["scc"] = {"n": len(scc), "largest": scc[:5], "singletons": sum(1 for s in scc if s == 1)}
    tgt_in_wcc = collections.Counter()
    for c in nx.weakly_connected_components(G):
        k = len(c & targets); tgt_in_wcc[k] += 1
    out["wcc_by_target_count"] = dict(sorted(tgt_in_wcc.items())[:12])
    # 対象アカウントを含む弱連結成分のうち、対象が2つ以上含まれるもの
    out["wcc_with_ge2_targets"] = sum(v for k, v in tgt_in_wcc.items() if k >= 2)
    out["targets_in_wcc_with_ge2_targets"] = sum(k * v for k, v in tgt_in_wcc.items() if k >= 2)
    # 共通のフォロー先: 関連アカウントを、いくつの対象がフォローしているか
    followed_by = collections.Counter(); follows_target = collections.Counter()
    for t, lst in fo.items():
        for x in set(lst):
            if x not in targets: followed_by[x] += 1
    for t, lst in fr.items():
        for x in set(lst):
            if x not in targets: follows_target[x] += 1
    dist = collections.Counter(followed_by.values()); out["related_followed_by_k_targets"] = dict(sorted(dist.items())[:10])
    out["related_followed_by_ge2"] = sum(1 for k in followed_by.values() if k >= 2); out["related_total_followed"] = len(followed_by)
    out["max_followed_by_targets"] = max(followed_by.values()) if followed_by else 0
    distr = collections.Counter(follows_target.values()); out["related_following_k_targets"] = dict(sorted(distr.items())[:10])
    out["related_following_ge2"] = sum(1 for k in follows_target.values() if k >= 2); out["max_following_targets"] = max(follows_target.values()) if follows_target else 0
    # 命名: 関連アカウントのうち、英字+数字の型の割合
    shape = re.compile(r"^[A-Za-z]+\d{3,}$")
    rel = [n for n in G.nodes if n not in targets]
    out["related_letters_digits_shape"] = {"n": sum(1 for n in rel if shape.match(n)), "of": len(rel)}
    return out

def hubs_and_scc(CSV, out_path=None):
    csv.field_size_limit(2**31-1)
    rows = list(csv.DictReader(open(CSV, encoding="utf-8-sig", newline="")))
    L = lambda c: [x.strip() for x in (c or "").split(",") if x.strip()]
    names = [r["screen_name"] for r in rows]; T = set(names)
    fo = {r["screen_name"]: L(r["following_screen_names"]) for r in rows}
    fr = {r["screen_name"]: L(r["followers_screen_names"]) for r in rows}
    G = nx.DiGraph(); G.add_nodes_from(T)
    for t, l in fo.items():
        for x in l:
            if x != t: G.add_edge(t, x)
    for t, l in fr.items():
        for x in l:
            if x != t: G.add_edge(x, t)
    out = {}
    # 作成月の集中
    def key(s):
        m = re.match(r"(\d+)年(\d+)月", s); return (int(m.group(1)), int(m.group(2))) if m else None
    ks = [key(r["account_created_at"]) for r in rows]
    win = sum(1 for k in ks if k and (2023, 11) <= k <= (2024, 5)); out["created_2023-11_to_2024-05"] = [win, len(rows), round(win / len(rows) * 100, 1)]
    y2324 = sum(1 for k in ks if k and k[0] in (2023, 2024)); out["created_2023_2024"] = [y2324, round(y2324 / len(rows) * 100, 1)]
    # ハブ: 対象にフォローされている関連アカウント
    fb = collections.Counter()
    for t, l in fo.items():
        for x in set(l):
            if x not in T: fb[x] += 1
    top = [n for n, _ in fb.most_common(10)]; out["hub_followed_by_targets_top10"] = [fb[n] for n in top]
    def lw(H):
        comps = list(nx.weakly_connected_components(H)); big = max(comps, key=len)
        return {"largest_nodes": len(big), "largest_targets": len(big & T), "comps_ge2_targets": sum(1 for c in comps if len(c & T) >= 2),
                "targets_in_comps_ge2": sum(len(c & T) for c in comps if len(c & T) >= 2), "n_comps": len(comps)}
    out["wcc_all"] = lw(G)
    for k in (1, 2, 3, 5, 10, 20):
        H = G.copy(); H.remove_nodes_from(top[:1] if k == 1 else [n for n, _ in fb.most_common(k)]); out[f"after_removing_top{k}_hubs"] = lw(H)
    # 共通フォロー先を介さずにつながる対象: 対象同士の直接の辺
    out["direct_target_edges"] = [(u, v) for u, v in G.edges if u in T and v in T].__len__()
    # 強連結成分
    scc = [c for c in nx.strongly_connected_components(G) if len(c) > 1]
    out["scc_multi"] = {"n": len(scc), "sizes_top5": sorted((len(c) for c in scc), reverse=True)[:5], "targets_in_multi_scc": sum(len(c & T) for c in scc), "multi_scc_with_target": sum(1 for c in scc if c & T)}
    # 相互フォロー(対象と関連アカウント)
    recip = [(u, v) for u, v in G.edges if u in T and v not in T and G.has_edge(v, u)]
    out["reciprocal_target_related"] = {"pairs": len(recip), "targets_involved": len({u for u, v in recip})}
    # 対象のうち、孤立(辺なし)・フォロー先なし
    iso = sum(1 for t in T if G.degree(t) == 0); out["targets_isolated"] = iso
    out["targets_with_following_collected"] = sum(1 for t in T if fo[t]); out["targets_with_followers_collected"] = sum(1 for t in T if fr[t])
    # 最大の塊の次数分布
    in_deg = sorted((d for n, d in G.in_degree() if n not in T), reverse=True)[:10]; out["related_in_degree_top10"] = in_deg
    return out

def isolated_check(CSV, out_path=None):
    csv.field_size_limit(2**31-1)
    rows = list(csv.DictReader(open(CSV, encoding="utf-8-sig", newline="")))
    L = lambda c: [x for x in (c or "").split(",") if x.strip()]
    T = {r["screen_name"] for r in rows}
    def num(v):
        try: return int(v)
        except: return None
    # 対象同士以外にも辺が無い=孤立: 自分のフォロー一覧・フォロワー一覧が空で、他の対象の一覧にも現れない
    appear = set()
    for r in rows:
        appear.update(L(r["following_screen_names"])); appear.update(L(r["followers_screen_names"]))
    iso = [r for r in rows if not L(r["following_screen_names"]) and not L(r["followers_screen_names"])]
    # 他の対象の一覧に現れていたら辺が付くので、真の孤立 = 一覧が空 かつ どの一覧にも現れない
    iso = [r for r in iso if r["screen_name"] not in appear]
    c = collections.Counter()
    for r in iso:
        fg, fr = num(r["following_count"]), num(r["followers_count"])
        if fg is None or fr is None: c["数値が空欄"] += 1
        elif fg == 0 and fr == 0: c["フォロー0かつフォロワー0(一覧が空なのは自然)"] += 1
        elif fg > 0 and fr == 0: c["フォローあり・フォロワー0(フォロー一覧が空なのは取得漏れの疑い)"] += 1
        elif fg == 0 and fr > 0: c["フォロー0・フォロワーあり(フォロワー一覧が空なのは取得漏れの疑い)"] += 1
        else: c["両方あり(両一覧が空なのは取得漏れの疑い)"] += 1
    print("孤立した対象:", len(iso)); [print(" ", k, v) for k, v in c.items()]
    # 一覧が空なのに、プロフィールの数は正の値: 全体
    miss_fg = sum(1 for r in rows if num(r["following_count"]) and num(r["following_count"]) > 0 and not L(r["following_screen_names"]))
    miss_fr = sum(1 for r in rows if num(r["followers_count"]) and num(r["followers_count"]) > 0 and not L(r["followers_screen_names"]))
    print("フォロー数>0なのにフォロー一覧が空:", miss_fg, "/ フォロワー数>0なのにフォロワー一覧が空:", miss_fr)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("使い方: python thesis_numbers.py accounts.csv"); sys.exit(2)
    result = {"基本統計とグラフ": basic_and_graph(sys.argv[1]), "ハブ除去・強連結成分など": hubs_and_scc(sys.argv[1])}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    print("\n--- 孤立した対象の確認 ---")
    isolated_check(sys.argv[1])
    with open("thesis_numbers_result.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
