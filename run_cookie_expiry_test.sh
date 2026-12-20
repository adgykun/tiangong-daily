#!/bin/sh
# 一次性任务：2026-12-21 北京时间 00:05（UTC 16:05）自动复测天工 Cookie 是否跨天有效。
# 设计要点：
#   - 幂等：结果文件已存在则直接退出，重复启动无副作用；
#   - 自守护：到点执行失败会重试（最多 6 次，间隔 5 分钟）；
#   - 独立运行：调用方应使用 setsid/nohup 使其脱离当前 shell。
# 手动触发：sh run_cookie_expiry_test.sh --now

set -u

DIR="$(cd "$(dirname "$0")" && pwd)"
LOG="$DIR/cookie-expiry-test.log"
RESULT="$DIR/cookie-expiry-result.json"

if [ "${1:-}" != "--now" ] && [ -f "$RESULT" ]; then
  echo "[cookie-expiry] result already exists; nothing to do" >> "$LOG"
  exit 0
fi

TARGET_EPOCH=$(date -u -d "2026-12-20 16:05:00" +%s 2>/dev/null \
  || date -u -j -f "%Y-%m-%d %H:%M:%S" "2026-12-20 16:05:00" +%s)

run_check() {
  cd "$DIR" || return 1
  if TIANGONG_COOKIE_FILE="$HOME/.tiangong-cookie" .venv/bin/python tiangong_daily.py > "$RESULT" 2>> "$LOG"; then
    echo "[cookie-expiry] Cookie STILL VALID across midnight" >> "$LOG"
    return 0
  fi
  echo "[cookie-expiry] check failed rc=$? (cookie likely expired across midnight)" >> "$LOG"
  return 1
}

if [ "${1:-}" = "--now" ]; then
  echo "[cookie-expiry] manual --now run" >> "$LOG"
  run_check
  exit $?
fi

WAIT=$((TARGET_EPOCH - $(date +%s)))
[ "$WAIT" -lt 0 ] && WAIT=0
echo "[cookie-expiry] sleeping ${WAIT}s until 2026-12-21 00:05 Beijing" >> "$LOG"
sleep "$WAIT"

# 到点后最多重试 6 次（覆盖瞬时网络抖动）
attempts=0
while [ "$attempts" -lt 6 ]; do
  attempts=$((attempts + 1))
  if run_check; then
    exit 0
  fi
  [ -f "$RESULT" ] && exit 0
  echo "[cookie-expiry] retry $attempts/6 in 300s" >> "$LOG"
  sleep 300
done
echo "[cookie-expiry] all retries exhausted" >> "$LOG"
exit 1