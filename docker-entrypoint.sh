#!/usr/bin/env bash
# docker-entrypoint.sh
#
# Dockerの箱の中で、最初に実行されるスクリプト。
# 短いコマンド名で、収集・操作画面・環境の確認を実行できるようにする。
#
#   gui      [引数...]  ブラウザの操作画面(gui_server.py)を起動する
#   collect  [引数...]  収集(フリーズ時の自動再起動つき)。引数は main.py に渡される
#   main     [引数...]  収集(自動再起動なし)
#   graph    [引数...]  ネットワークグラフの作成(network_main.py)。ブラウザは使わない
#   check   [引数...]  環境の確認(check_env.py)
#   surveys             調査セットの一覧と、設定の検証
#   backfill [引数...]  プロフィールリンクの取り直し
#   shell               箱の中で、シェル(bash)を開く
#   help                この説明を表示する
#   それ以外            そのコマンドを、そのまま実行する
#
# 画面(ディスプレイ)がない箱の中で、ブラウザを使うコマンドは、仮想ディスプレイ(Xvfb)の中で
# 実行する。ヘッドレスで実行したい場合は、環境変数 X_SCRAPER_HEADLESS=1 を付ける。
set -euo pipefail

APP_DIR="${APP_DIR:-/app}"
cd "$APP_DIR"
export PYTHONUTF8=1

usage() {
  cat <<'MSG'
使い方: docker compose run --rm app <コマンド> [引数...]

  gui                                           ブラウザの操作画面を起動(http://localhost:8765/)
  collect  [--prefix 英字 | --survey 名前] [--max-accounts N]   収集(フリーズ時に自動再起動)
  main     [--prefix 英字 | --survey 名前] [--max-accounts N]   収集(自動再起動なし)
           (collect / main では、--from-csv inputs/ファイル.csv --column 列名 で、一覧の名前だけを調べる)
  graph    [--prefix 英字 | --survey 名前] [--thesis-figure-only]   ネットワークグラフの作成
  check   [--check-network]                    環境の確認
  surveys                                       調査セットの一覧と検証
  backfill [--prefix 英字 | --survey 名前]      プロフィールリンクの取り直し
  shell                                         箱の中でシェルを開く

例:
  docker compose run --rm app check
  docker compose up gui                         (操作画面。ブラウザで http://localhost:8765/ を開く)
  docker compose run --rm app collect --max-accounts 3
  docker compose run --rm app collect --prefix StephanieL --max-accounts 3
  docker compose run --rm app graph --survey amanda --thesis-figure-only
MSG
}

# ブラウザを使うコマンドを、画面がなければ、仮想ディスプレイの中で実行する
run_with_display() {
  if [ -z "${DISPLAY:-}" ] && [ "${X_SCRAPER_HEADLESS:-}" != "1" ]; then
    exec xvfb-run -a --server-args="-screen 0 1280x1024x24" python "$@"
  fi
  exec python "$@"
}

cmd="${1:-help}"
if [ $# -gt 0 ]; then shift; fi

case "$cmd" in
  gui)             run_with_display gui_server.py --host 0.0.0.0 "$@" ;;
  collect)         run_with_display run_with_watchdog.py "$@" ;;
  main)            run_with_display main.py "$@" ;;
  graph)           MPLBACKEND=Agg exec python -u network_main.py "$@" ;;
  backfill)        run_with_display backfill_profile_links.py "$@" ;;
  check)           exec python check_env.py "$@" ;;
  surveys)         exec python survey_config.py "$@" ;;
  shell|bash)      exec bash ;;
  help|-h|--help)  usage ;;
  *)               exec "$cmd" "$@" ;;
esac
