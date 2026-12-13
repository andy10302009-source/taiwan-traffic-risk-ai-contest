#!/bin/bash
# 檢查一個站是否「圖和資料都讀得到」。用法：preflight_site.sh http://127.0.0.1:8012
# 只看埠有沒有開不夠：資料檔混版時 /api/health 仍是 200，但首頁是空的。
set -u
BASE="${1:?需要網址}"
bad=0
for p in / /traffic /vision /static/js/api.js /api/missed /api/formula-audit /api/capture "/api/map?limit=5" /api/top15; do
  code=$(curl -s -o /dev/null -m 60 -w '%{http_code}' "$BASE$p" || true)
  [[ "$code" == 200 ]] || { echo "BAD $p -> $code"; bad=1; }
done
meta=$(curl -s -m 60 -w '\n%{http_code}' "$BASE/api/meta" || true)
if [[ "${meta##*$'\n'}" != 200 ]]; then
  echo "BAD /api/meta -> ${meta##*$'\n'}"; bad=1
elif grep -q '資料檔版本不一致' <<<"$meta"; then
  echo "BAD /api/meta：risk 與 features 版本不一致"; bad=1
fi
[[ $bad == 0 ]] && echo "OK $BASE"
exit $bad
