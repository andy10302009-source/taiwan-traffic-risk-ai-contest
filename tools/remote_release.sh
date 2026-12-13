#!/bin/bash
# 在伺服器上執行：驗證壓縮檔 → 另開埠試跑 → 一次切換 → 再驗證，失敗就退回原版。
# 用法：remote_release.sh <壓縮檔> <sha256>
set -euo pipefail
export APP_ROOT="${APP_ROOT:-/root/works/all-in-one/Andy/programs/traffic-risk}"
export STATE="${STATE:-/root/works/all-in-one/Andy/programs/traffic-risk-state}"
export PORT="${PORT:-8012}"
TEST_PORT="${TEST_PORT:-8013}"
UVICORN="${UVICORN:-$APP_ROOT/.venv/bin/uvicorn}"
WATCH="${WATCH:-/usr/local/bin/ensure-andy-traffic-risk.sh}"
export UVICORN
TAR="$1"; SUM="$2"
DIRS="web static pipeline cities risk features clean"
mkdir -p "$STATE"
exec 9>"$STATE/lock"
flock -w 180 9 || { echo "另一個部署或看門狗還在跑，請稍後再試"; exit 1; }

echo "== [1/5] 檢查上傳檔完整 =="
echo "$SUM  $TAR" | sha256sum -c -
NEW="$STATE/new"; OLD="$STATE/previous"
rm -rf "$NEW"; mkdir -p "$NEW"
tar -xzf "$TAR" -C "$NEW"
for d in $DIRS; do [[ -d "$NEW/$d" ]] || { echo "壓縮檔缺少 $d"; exit 1; }; done
(cd "$NEW" && sha1sum -c --quiet SHA1)
cp "$NEW/tools/preflight_site.sh" "$STATE/preflight_site.sh"

echo "== [2/5] 另開埠 $TEST_PORT 試跑新版（線上不受影響） =="
ln -s "$APP_ROOT/raw" "$NEW/raw"
if curl -s -o /dev/null -m 3 "http://127.0.0.1:$TEST_PORT/"; then echo "埠 $TEST_PORT 已被占用"; exit 1; fi
(cd "$NEW" && exec "$UVICORN" web.server:app --host 127.0.0.1 --port "$TEST_PORT" >"$STATE/trial.log" 2>&1 9>&-) &
trial=$!
for _ in $(seq 1 60); do curl -s -o /dev/null -m 2 "http://127.0.0.1:$TEST_PORT/api/health" && break; sleep 1; done
ok=0; bash "$STATE/preflight_site.sh" "http://127.0.0.1:$TEST_PORT" || ok=1
kill "$trial" 2>/dev/null || true; wait "$trial" 2>/dev/null || true
if [[ $ok != 0 ]]; then echo "新版試跑沒過，線上維持原版"; tail -n 30 "$STATE/trial.log"; exit 1; fi
rm "$NEW/raw"

echo "== [3/5] 切換 =="
rm -rf "$OLD"; mkdir -p "$OLD/user_projects"
[[ -d "$APP_ROOT/features/yolo_annotated" ]] && cp -an "$APP_ROOT/features/yolo_annotated" "$NEW/features/"
LAST="$STATE/last_good.new"; rm -rf "$LAST"; mkdir -p "$LAST"
for d in $DIRS SHA1; do cp -a "$NEW/$d" "$LAST/$d"; done
rm -rf "$LAST/features/yolo_annotated"
mkdir -p "$APP_ROOT/user_projects" "$NEW/user_projects"
projects=$(cd "$NEW/user_projects" && ls -d p_* 2>/dev/null || true)
swap() { # swap <來源> <備份>
  for d in $DIRS; do
    [[ -d "$APP_ROOT/$d" ]] && mv "$APP_ROOT/$d" "$2/$d"
    [[ -d "$1/$d" ]] && mv "$1/$d" "$APP_ROOT/$d"
  done
  for p in $projects; do
    [[ -d "$APP_ROOT/user_projects/$p" ]] && mv "$APP_ROOT/user_projects/$p" "$2/user_projects/$p"
    [[ -d "$1/user_projects/$p" ]] && mv "$1/user_projects/$p" "$APP_ROOT/user_projects/$p"
  done
  return 0
}
swap "$NEW" "$OLD"

echo "== [4/5] 重啟並驗證 =="
WATCH_SRC="$NEW/tools/ensure-traffic-risk.sh"
if bash "$WATCH_SRC" restart && bash "$STATE/preflight_site.sh" "http://127.0.0.1:$PORT"; then
  rm -rf "$STATE/last_good"; mv "$LAST" "$STATE/last_good"
else
  echo "切換後驗證失敗，退回原版"
  mkdir -p "$STATE/failed/user_projects"; swap "$OLD" "$STATE/failed"; rm -rf "$STATE/failed" "$LAST"
  bash "$WATCH_SRC" restart || true
  exit 1
fi

echo "== [5/5] 安裝看門狗 =="
install -m 755 "$WATCH_SRC" "$WATCH"
if pgrep -x cron >/dev/null 2>&1 || pgrep -x crond >/dev/null 2>&1; then
  (crontab -l 2>/dev/null | grep -v ensure-andy-traffic-risk || true; echo "*/2 * * * * $WATCH") | crontab -
  echo "看門狗：cron 每 2 分鐘"
else
  # 容器裡常常有 crontab 指令、但 cron 沒在跑，原本的看門狗等於沒作用
  pkill -f "andy-traffic-watch-loop" 2>/dev/null || true
  nohup bash -c "while true; do '$WATCH'; sleep 120; done # andy-traffic-watch-loop" >/dev/null 2>&1 </dev/null 9>&- &
  echo "看門狗：背景迴圈每 2 分鐘（此機沒有 cron；容器重啟後需重新部署或加入開機啟動）"
fi
rm -rf "$NEW" "$TAR"
echo "DONE"
