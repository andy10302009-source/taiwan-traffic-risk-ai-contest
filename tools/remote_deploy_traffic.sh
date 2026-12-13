#!/bin/bash
set -euo pipefail

APP_ROOT="/root/works/all-in-one/Andy/programs/traffic-risk"
PREFIX="/III_Demo/Andy/traffic"
PORT=8012
NGINX_CONF="/root/works/all-in-one/deploy/nginx-aio.conf"
LOG="/var/log/andy-traffic-risk.log"
VENV="$APP_ROOT/.venv"
SERVICE_SRC="$APP_ROOT/tools/remote_traffic_risk.service"

echo "== [1/5] venv =="
cd "$APP_ROOT"
if [[ ! -x "$VENV/bin/python" ]]; then
  python3 -m venv "$VENV"
fi
# shellcheck disable=SC1091
source "$VENV/bin/activate"
pip install -q --upgrade pip wheel
pip install -q \
  "fastapi>=0.110" "uvicorn[standard]>=0.27" "python-multipart>=0.0.9" \
  "pandas>=2.2" "numpy>=1.26" "pyarrow>=15.0" \
  "scikit-learn>=1.4" "statsmodels>=0.14" "lightgbm>=4.3" \
  "shapely>=2.0" "pyproj>=3.6" \
  "requests>=2.31" "tqdm>=4.66" "matplotlib>=3.8" "seaborn>=0.13" \
  "openpyxl>=3.1" "opencv-python-headless>=4.9" \
  2>&1 | tee /tmp/pip-traffic-core.log | tail -20
pip install -q "geopandas>=1.0" "osmnx>=1.9" "shap>=0.45" "ultralytics>=8.2" \
  2>&1 | tee /tmp/pip-traffic-opt.log | tail -20 || echo "WARN: optional deps partial"

echo "== [2/5] verify subpath-safe HTML (relative static + base bootstrap) =="
python3 - <<'PY'
from pathlib import Path
root = Path("/root/works/all-in-one/Andy/programs/traffic-risk/static")
bad = []
for name in ("index.html", "traffic.html", "vision.html"):
    text = (root / name).read_text(encoding="utf-8")
    if "document.write('<base href=" not in text and 'document.write("<base href=' not in text:
        bad.append(f"{name}: missing <base> bootstrap")
    # Absolute /static in src/href will break under /III_Demo/... when deploy patch is skipped
    import re
    for m in re.finditer(r'\b(?:href|src)=(["\'])(/static/[^"\']+)\1', text):
        bad.append(f"{name}: absolute {m.group(2)}")
if bad:
    raise SystemExit("HTML not subpath-safe:\n- " + "\n- ".join(bad))
print("HTML subpath checks OK")
PY

echo "== [3/5] nginx location =="
MARKER="# --- Andy traffic-risk ---"
if ! grep -q "$MARKER" "$NGINX_CONF"; then
  python3 - <<'PY'
from pathlib import Path
conf = Path("/root/works/all-in-one/deploy/nginx-aio.conf")
text = conf.read_text(encoding="utf-8")
block = """
    # --- Andy traffic-risk ---
    location = /III_Demo/Andy/traffic {
        return 301 /III_Demo/Andy/traffic/;
    }
    location /III_Demo/Andy/traffic/ {
        proxy_pass http://127.0.0.1:8012/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Prefix /III_Demo/Andy/traffic;
        proxy_read_timeout 300s;
        client_max_body_size 200m;
    }
    location = /Andy/traffic {
        return 301 /III_Demo/Andy/traffic/;
    }
    location /Andy/traffic/ {
        proxy_pass http://127.0.0.1:8012/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;
        client_max_body_size 200m;
    }

"""
anchor = "    location /III_Demo/ {"
if block.strip() in text:
    print("nginx already has block")
elif anchor in text:
    text = text.replace(anchor, block + anchor, 1)
    conf.write_text(text, encoding="utf-8")
    print("nginx block inserted")
else:
    raise SystemExit("nginx anchor not found")
PY
  nginx -t
  nginx -s reload
else
  echo "nginx marker already present"
fi

echo "== [4/5] persist process (container: nohup；有 systemd 才用 service) =="
mkdir -p /var/log /tmp
touch "$LOG" || LOG="/tmp/andy-traffic-risk.log"
# stop legacy
pkill -f "uvicorn web.server:app --host 127.0.0.1 --port ${PORT}" 2>/dev/null || true
pkill -f "uvicorn web.server:app --host 0.0.0.0 --port ${PORT}" 2>/dev/null || true
sleep 1

if command -v systemctl >/dev/null 2>&1 && systemctl list-units >/dev/null 2>&1; then
  if [[ -f "$SERVICE_SRC" ]]; then
    cp "$SERVICE_SRC" /etc/systemd/system/andy-traffic-risk.service
  fi
  systemctl daemon-reload || true
  systemctl enable andy-traffic-risk.service || true
  systemctl restart andy-traffic-risk.service || true
  sleep 2
  systemctl --no-pager --full status andy-traffic-risk.service | head -n 25 || true
else
  echo "no systemd → nohup uvicorn :$PORT (PuTTY 仍不必為外網常開)"
  cd "$APP_ROOT"
  nohup "$VENV/bin/uvicorn" web.server:app \
    --host 127.0.0.1 --port "$PORT" \
    --root-path "$PREFIX" \
    >> "$LOG" 2>&1 &
  echo $! > /tmp/traffic-risk.pid
  # tiny watchdog cron-less loop helper
  cat > /usr/local/bin/ensure-andy-traffic-risk.sh <<EOF
#!/bin/bash
PORT=$PORT
PREFIX="$PREFIX"
APP_ROOT="$APP_ROOT"
VENV="$VENV"
LOG="$LOG"
if ! ss -lntp 2>/dev/null | grep -q ":${PORT} "; then
  cd "\$APP_ROOT" || exit 0
  nohup "\$VENV/bin/uvicorn" web.server:app --host 127.0.0.1 --port "\$PORT" --root-path "\$PREFIX" >> "\$LOG" 2>&1 &
  echo \$! > /tmp/traffic-risk.pid
fi
EOF
  chmod +x /usr/local/bin/ensure-andy-traffic-risk.sh
  # best-effort cron every 2 min
  (crontab -l 2>/dev/null | grep -v ensure-andy-traffic-risk; echo "*/2 * * * * /usr/local/bin/ensure-andy-traffic-risk.sh") | crontab - 2>/dev/null || true
  sleep 2
fi

echo "== [5/5] verify =="
ss -lntp | grep ":$PORT" || true
curl -sS -o /dev/null -w "local_health:%{http_code}\n" "http://127.0.0.1:$PORT/api/health" || true
curl -sS -o /dev/null -w "nginx_health:%{http_code}\n" "http://127.0.0.1:8888${PREFIX}/api/health" || true
curl -sS -o /dev/null -w "nginx_home:%{http_code}\n" "http://127.0.0.1:8888${PREFIX}/" || true
# Critical: static must be under prefix, not domain root
curl -sS -o /dev/null -w "static_leaflet:%{http_code}\n" "http://127.0.0.1:8888${PREFIX}/static/vendor/leaflet.js" || true
html=$(curl -sS "http://127.0.0.1:8888${PREFIX}/" || true)
if echo "$html" | grep -q 'document.write.*base href'; then
  echo "html_base:OK"
else
  echo "html_base:MISSING"
fi
if echo "$html" | grep -E 'src="/static/|href="/static/' >/dev/null; then
  echo "html_abs_static:BAD (will break public site)"
  exit 3
else
  echo "html_abs_static:OK"
fi
tail -n 30 "$LOG" || true
echo "DONE URL=https://ailtcui.2tvnow.com${PREFIX}/"
echo "NOTE: 外網由 nginx:8888 + systemd :${PORT} 維持；PuTTY 隧道僅本機除錯用，不必為上架常開。"
