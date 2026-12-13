#!/bin/bash
# 看門狗（每 2 分鐘）：圖和資料讀不到就重啟；重啟仍壞就還原上次驗證過的版本。
# 紀錄在 $LOG，會寫下壞掉當時哪些檔案和上次部署不同，用來找出是誰動了檔案。
set -u
APP_ROOT="${APP_ROOT:-/root/works/all-in-one/Andy/programs/traffic-risk}"
STATE="${STATE:-/root/works/all-in-one/Andy/programs/traffic-risk-state}"
PORT="${PORT:-8012}"
PREFIX="${PREFIX-/III_Demo/Andy/traffic}"
LOG="${LOG:-/var/log/andy-traffic-risk-watch.log}"
UVICORN="${UVICORN:-$APP_ROOT/.venv/bin/uvicorn}"
CHECK="$STATE/preflight_site.sh"
BASE="http://127.0.0.1:$PORT"
DIRS="web static pipeline cities risk features clean"
say() { echo "$(date -Iseconds) $*" >>"$LOG"; }
healthy() { bash "$CHECK" "$BASE" >>"$STATE/last_check.txt" 2>&1; }
up() { [[ "$(curl -s -o /dev/null -m 5 -w '%{http_code}' "$BASE/api/health")" == 200 ]]; }
stop_app() { pkill -f "uvicorn web.server:app .*--port $PORT" 2>/dev/null || true; sleep 2; }
start_app() {
  # systemd／supervisor 若有在管，會自己拉起來；沒有才自己啟動，避免兩邊搶同一個埠
  for _ in 1 2 3 4 5 6; do up && return 0; sleep 1; done
  if command -v supervisorctl >/dev/null 2>&1; then supervisorctl start andy-traffic-risk >>"$LOG" 2>&1 || true; sleep 3; fi
  if ! up; then
    cd "$APP_ROOT" || return 1
    nohup "$UVICORN" web.server:app --host 127.0.0.1 --port "$PORT" --root-path "$PREFIX" >>"${LOG%.log}-app.log" 2>&1 </dev/null 9>&- &
  fi
  for _ in $(seq 1 60); do up && return 0; sleep 1; done
  return 1
}

mkdir -p "$STATE"
if [[ "${1:-}" == restart ]]; then stop_app; start_app; exit $?; fi  # 部署腳本用（已持有鎖）

exec 9>"$STATE/lock"
flock -n 9 || exit 0  # 正在部署或上一輪還沒跑完
: >"$STATE/last_check.txt"
healthy && exit 0
sleep 10; healthy && exit 0
say "網站異常：$(grep BAD "$STATE/last_check.txt" | sort -u | tr '\n' ' ')"
if [[ -f "$STATE/last_good/SHA1" ]]; then
  say "與上次部署不同的檔案：$(cd "$APP_ROOT" && sha1sum -c --quiet "$STATE/last_good/SHA1" 2>/dev/null | head -20 | tr '\n' ' ')"
fi
stop_app; start_app
if healthy; then say "重啟後恢復"; exit 0; fi
if [[ ! -f "$STATE/last_good/SHA1" ]]; then say "重啟仍異常，且沒有可還原的版本"; exit 1; fi
broken="$STATE/broken_$(date +%Y%m%d_%H%M%S)"; mkdir -p "$broken"
for d in $DIRS; do
  cp -a "$STATE/last_good/$d" "$APP_ROOT/.$d.restore" || { say "還原失敗：複製 $d"; exit 1; }
done
for d in $DIRS; do
  [[ -d "$APP_ROOT/$d" ]] && mv "$APP_ROOT/$d" "$broken/$d"
  mv "$APP_ROOT/.$d.restore" "$APP_ROOT/$d"
done
[[ -d "$broken/features/yolo_annotated" ]] && cp -an "$broken/features/yolo_annotated" "$APP_ROOT/features/"
ls -dt "$STATE"/broken_* 2>/dev/null | tail -n +3 | xargs -r rm -rf
stop_app; start_app
if healthy; then say "已還原上次驗證過的版本，恢復正常"; else say "還原後仍異常，需要人工檢查"; exit 1; fi
