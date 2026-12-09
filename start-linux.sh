#!/bin/sh
set -eu
umask 077
cd "$(dirname "$0")"
test "$(id -u)" != 0 || { echo '请用专用普通用户启动'; exit 1; }
test -n "${DISPLAY:-}" || { echo '请在网页网关连接的图形会话里启动'; exit 1; }
test -x .venv/bin/python || { echo '请先按 README 安装 Python 依赖'; exit 1; }
.venv/bin/python -c 'import playwright.sync_api,yaml'
if ! curl -fsS --max-time 2 http://127.0.0.1:18764/account-id 2>/dev/null | grep -qx main; then
  mkdir -p work/logs
  nohup .venv/bin/python -X utf8 work/serve_dashboard.py >>work/logs/dashboard.log 2>&1 &
  n=0
  until curl -fsS --max-time 1 http://127.0.0.1:18764/account-id 2>/dev/null | grep -qx main; do
    n=$((n+1))
    test "$n" -lt 15 || { echo '启动失败，请检查 work/logs/dashboard.log'; exit 1; }
    sleep 1
  done
fi
xdg-open http://127.0.0.1:18764/accounts
