#!/bin/bash
set -euo pipefail

APP_ROOT="/root/works/all-in-one/Andy/programs/traffic-risk"
PREFIX="/III_Demo/Andy/traffic"
PORT=8012
NGINX_CONF="/root/works/all-in-one/deploy/nginx-aio.conf"
LOG="/tmp/traffic-risk.log"
VENV="$APP_ROOT/.venv"

echo "== [1/6] venv (skip apt; python3-venv already installed) =="
cd "$APP_ROOT"
if [[ ! -x "$VENV/bin/python" ]]; then
  python3 -m venv "$VENV"
fi
# shellcheck disable=SC1091
source "$VENV/bin/activate"
pip install -q --upgrade pip wheel
# Web-serving deps first (skip heaviest optional train-time stack if install fails later)
pip install -q \
  "fastapi>=0.110" "uvicorn[standard]>=0.27" "python-multipart>=0.0.9" \
  "pandas>=2.2" "numpy>=1.26" "pyarrow>=15.0" \
  "scikit-learn>=1.4" "statsmodels>=0.14" "lightgbm>=4.3" \
  "shapely>=2.0" "pyproj>=3.6" \
  "requests>=2.31" "tqdm>=4.66" "matplotlib>=3.8" "seaborn>=0.13" \
  "openpyxl>=3.1" "opencv-python-headless>=4.9" \
  2>&1 | tee /tmp/pip-traffic-core.log | tail -20

# Optional geo / vision (best-effort)
pip install -q "geopandas>=1.0" "osmnx>=1.9" "shap>=0.45" "ultralytics>=8.2" \
  2>&1 | tee /tmp/pip-traffic-opt.log | tail -20 || echo "WARN: optional deps partial"

echo "== [2/6] path-prefix patch for static =="
# Inject APP_BASE helper (idempotent)
BASE_JS="$APP_ROOT/static/js/base.js"
cat > "$BASE_JS" <<'EOF'
window.APP_BASE = "/III_Demo/Andy/traffic";
(function () {
  const b = window.APP_BASE || "";
  if (!b || window.__APP_BASE_FETCH_PATCHED__) return;
  window.__APP_BASE_FETCH_PATCHED__ = true;
  const orig = window.fetch.bind(window);
  function rewrite(url) {
    if (typeof url !== "string") return url;
    if (!url.startsWith("/") || url.startsWith("//")) return url;
    if (url === b || url.startsWith(b + "/")) return url;
    if (
      url.startsWith("/api") ||
      url.startsWith("/static") ||
      url.startsWith("/media") ||
      url.startsWith("/traffic") ||
      url.startsWith("/vision") ||
      url === "/"
    ) {
      return url === "/" ? b + "/" : b + url;
    }
    return url;
  }
  window.fetch = function (input, init) {
    if (typeof input === "string") input = rewrite(input);
    else if (input && typeof input.url === "string") {
      const u = rewrite(input.url);
      if (u !== input.url) input = new Request(u, input);
    }
    return orig(input, init);
  };
})();
EOF

# Ensure HTML loads base.js first; rewrite absolute asset/nav links
python3 - <<'PY'
import re
from pathlib import Path
root = Path("/root/works/all-in-one/Andy/programs/traffic-risk/static")
prefix = "/III_Demo/Andy/traffic"
base_tag = f'<script src="{prefix}/static/js/base.js"></script>'

def abs_url(path: str) -> str:
    if path.startswith(prefix):
        return path
    if path.startswith("/"):
        return prefix + path
    return path

for name in ("index.html", "traffic.html", "vision.html"):
    p = root / name
    text = p.read_text(encoding="utf-8")
    # strip previous prefix so re-run is idempotent
    text = text.replace(prefix, "")

    def repl_attr(m):
        attr, quote, url = m.group(1), m.group(2), m.group(3)
        if url.startswith(("http://", "https://", "//", "#")):
            return m.group(0)
        if url.startswith(("/static/", "/api/", "/media", "/traffic", "/vision")) or url == "/":
            return f"{attr}={quote}{abs_url(url)}{quote}"
        return m.group(0)

    text = re.sub(r'\b(href|src)=(["\'])([^"\']+)\2', repl_attr, text)
    if "static/js/base.js" not in text:
        text = text.replace("<head>", "<head>\n  " + base_tag, 1)
    p.write_text(text, encoding="utf-8")
    print("patched", name)
PY

echo "== [3/6] nginx location =="
MARKER="# --- Andy traffic-risk ---"
if ! grep -q "$MARKER" "$NGINX_CONF"; then
  # Insert BEFORE location /III_Demo/ { so longer prefix wins cleanly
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
else
  echo "nginx marker already present"
fi

nginx -t
nginx -s reload

echo "== [4/6] register Andy programs / putty grid =="
mkdir -p /root/works/all-in-one/portal/static/andy/programs/traffic-risk
mkdir -p /root/works/all-in-one/Andy/programs/putty

cat > /root/works/all-in-one/portal/static/andy/programs/traffic-risk/index.html <<'EOF'
<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>交通路口風險 · traffic-risk</title>
  <style>
    body{font-family:"Noto Sans TC",sans-serif;background:#0f1410;color:#e8eee6;padding:24px;line-height:1.5}
    a{display:block;margin:8px 0;color:#b7e0bc}
    .muted{color:#9aab9a;font-size:.92rem}
    code{color:#b7e0bc}
  </style>
</head>
<body>
  <h1>台灣交通路口風險與改善排序</h1>
  <p class="muted">Andy / programs / <code>traffic-risk</code> · 非 III_Demo 根目錄</p>
  <a href="/III_Demo/Andy/traffic/">外網／隧道 · 主站（事故與建設）</a>
  <a href="/III_Demo/Andy/traffic/traffic">車流模擬與回測</a>
  <a href="/III_Demo/Andy/traffic/vision">影像風險與通報</a>
  <a href="/III_Demo/Andy/traffic/api/health">API health</a>
  <a href="/III_Demo/Andy/traffic/docs">API docs</a>
  <a href="http://127.0.0.1:18087/III_Demo/Andy/traffic/">本機 PuTTY 隧道 :18087</a>
</body>
</html>
EOF

# Workspace-visible portal page (do NOT overwrite traffic-risk app tree)
mkdir -p /root/works/all-in-one/Andy/programs/_portal_pages
cp /root/works/all-in-one/portal/static/andy/programs/traffic-risk/index.html \
  /root/works/all-in-one/Andy/programs/_portal_pages/traffic-risk.html

# Update programs index.html (add section if missing)
IDX="/root/works/all-in-one/Andy/programs/index.html"
if [[ -f "$IDX" ]] && ! grep -q "traffic-risk" "$IDX"; then
  python3 - <<'PY'
from pathlib import Path
p = Path("/root/works/all-in-one/Andy/programs/index.html")
text = p.read_text(encoding="utf-8")
section = """
      <section class="card">
        <h2>4) 交通路口風險（traffic-risk）</h2>
        <p class="meta">FastAPI 競賽站 · 路徑獨立於 III_Demo 根目錄。</p>
        <div class="grid">
          <a class="btn" href="/III_Demo/Andy/traffic/">主站 · /III_Demo/Andy/traffic/</a>
          <a class="btn" href="/III_Demo/Andy/traffic/traffic">車流回測</a>
          <a class="btn" href="/III_Demo/Andy/traffic/vision">影像風險</a>
          <a class="btn" href="/III_Demo/static/andy/programs/traffic-risk/index.html">Portal 靜態入口</a>
          <a class="btn" href="http://127.0.0.1:18087/III_Demo/Andy/traffic/">本機隧道 :18087</a>
        </div>
        <p class="meta">程式目錄：<code>Andy/programs/traffic-risk</code> · uvicorn :8012</p>
      </section>
"""
anchor = '      <section class="card">\n        <h2>PuTTY / III_Demo 隧道</h2>'
if anchor in text:
    text = text.replace(anchor, section + "\n" + anchor, 1)
else:
    text = text.replace("</main>", section + "\n    </main>", 1)
p.write_text(text, encoding="utf-8")
# sync portal copy
portal = Path("/root/works/all-in-one/portal/static/andy/programs/index.html")
portal.write_text(text, encoding="utf-8")
print("index.html updated")
PY
fi

# Append putty urls
URLS="/root/works/all-in-one/Andy/programs/putty/urls.txt"
if [[ -f "$URLS" ]] && ! grep -q "Andy/traffic" "$URLS"; then
  cat >> "$URLS" <<'EOF'

# Andy traffic-risk (全國 AI 專題)
https://ailtcui.2tvnow.com/III_Demo/Andy/traffic/
http://127.0.0.1:18087/III_Demo/Andy/traffic/
http://127.0.0.1:18087/III_Demo/static/andy/programs/traffic-risk/index.html
EOF
  cp "$URLS" /root/works/all-in-one/portal/static/andy/programs/putty/urls.txt 2>/dev/null || true
fi

echo "== [5/6] start uvicorn :$PORT =="
pkill -f 'uvicorn web.server:app --host 0.0.0.0 --port 8012' 2>/dev/null || true
sleep 1
cd "$APP_ROOT"
nohup "$VENV/bin/uvicorn" web.server:app \
  --host 127.0.0.1 --port "$PORT" \
  --root-path "$PREFIX" \
  > "$LOG" 2>&1 &
echo $! > /tmp/traffic-risk.pid
sleep 3

echo "== [6/6] verify =="
ss -lntp | grep ":$PORT" || true
curl -sS -o /dev/null -w "local_health:%{http_code}\n" "http://127.0.0.1:$PORT/api/health" || true
curl -sS -o /dev/null -w "nginx_path:%{http_code}\n" "http://127.0.0.1:8888/III_Demo/Andy/traffic/api/health" || true
curl -sS -o /dev/null -w "nginx_home:%{http_code}\n" "http://127.0.0.1:8888/III_Demo/Andy/traffic/" || true
tail -n 40 "$LOG" || true
echo "DONE URL=https://ailtcui.2tvnow.com/III_Demo/Andy/traffic/"
echo "TUNNEL=http://127.0.0.1:18087/III_Demo/Andy/traffic/"
echo "PORTAL=https://ailtcui.2tvnow.com/III_Demo/static/andy/programs/traffic-risk/"
