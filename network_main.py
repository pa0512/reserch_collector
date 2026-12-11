"""
network_main.py

ネットワーク分析・可視化プログラムのエントリーポイント。

実行の流れ:
    1. CSV読み込み       (csv_loader.py)
    2. グラフ構築         (network_builder.py)
    3. ネットワーク分析   (network_analyzer.py)
    4. 可視化・データ保存 (network_visualizer.py)

実行方法:
    python network_main.py                    # 既定の調査セット(accounts.csv -> output/)
    python network_main.py --survey 名前      # 指定した調査セット(accounts_名前.csv -> output_名前/)
    python network_main.py --prefix 英字      # --prefix で収集した記録から作る(accounts_英字(小文字).csv -> output_英字(小文字)/)
    python network_main.py --from-csv inputs/reserch.csv --column 列名   # 一覧から収集した記録から作る(accounts_reserch.csv -> output_reserch/)
    python network_main.py --list-surveys     # 定義済みの調査セットを一覧表示
    python network_main.py --thesis-figure-only   # 論文用の図(network_graph_thesis.png/.pdf)だけを，短時間で作る

    調査セットは surveys.py に定義する。調査セットごとに、入力のCSVと出力先のフォルダが
    分かれるため、別の調査のグラフと混ざったり、上書きしたりしない。
"""

import argparse
from pathlib import Path

import config
import csv_loader
import network_builder
import network_analyzer
import network_visualizer
import survey_config


def main() -> None:
    parser = argparse.ArgumentParser(description="調査セットのCSVから、ネットワークグラフを作成します")
    survey_config.add_survey_arguments(parser)
    parser.add_argument(
        "--thesis-figure-only", action="store_true",
        help="分析とHTML版を省略し，論文用の図(network_graph_thesis.png/.pdf)だけを作る",
    )
    args = parser.parse_args()

    survey = survey_config.resolve_survey(args)
    print(survey_config.describe(survey))
    print()

    # csv_loader.py と、このファイルが参照する入出力先を、調査セットのものに切り替える
    config.ACCOUNTS_CSV = survey.csv_path
    config.OUTPUT_DIR = survey.output_dir

    if not survey.csv_path.exists():
        print(f"{survey.csv_path} が見つかりません。")
        if survey.fixed_list:
            print(f"先に `python main.py --from-csv {survey.source_csv} --column {survey.source_column}` で、"
                  f"アカウントを収集してください。")
        else:
            print(f"先に `python main.py --survey {survey.name}` で、アカウントを収集してください。")
        return

    output_dir = Path(config.OUTPUT_DIR)
    output_dir.mkdir(parents=True, exist_ok=True)

    print("=" * 60)
    print("1. CSVデータを読み込んでいます...")
    print("=" * 60)
    accounts, following, followers = csv_loader.load_all()

    print()
    print("=" * 60)
    print("2. ネットワークグラフを構築しています...")
    print("=" * 60)
    g = network_builder.build_graph(accounts, following, followers)

    if g.number_of_nodes() == 0:
        print("グラフにノードが1つもありません。CSVの内容を確認してください。")
        return

    if args.thesis_figure_only:
        print()
        print("=" * 60)
        print("論文用の図だけを生成します(分析・HTML版は省略)...")
        print("=" * 60)
        network_visualizer.draw_thesis_figure(g, output_dir)
        print()
        print(f"完了しました。出力先: {output_dir.resolve()}")
        return

    print()
    print("=" * 60)
    print("3. ネットワーク分析を行っています...")
    print("=" * 60)
    analysis_result = network_analyzer.analyze(g)
    network_analyzer.save_metrics_csv(analysis_result, output_dir / "network_metrics.csv")
    network_analyzer.save_component_metrics_csv(
        analysis_result, output_dir / "component_metrics.csv"
    )

    print()
    print("=" * 60)
    print("4. 可視化・グラフデータを生成しています...")
    print("=" * 60)
    network_visualizer.draw_static(g, output_dir)
    network_visualizer.draw_thesis_figure(g, output_dir)
    network_visualizer.draw_interactive(g, output_dir)
    network_visualizer.save_graph_data(g, output_dir)

    print()
    print("=" * 60)
    print("完了しました。")
    print(f"出力先: {output_dir.resolve()}")
    print("=" * 60)


if __name__ == "__main__":
    main()
