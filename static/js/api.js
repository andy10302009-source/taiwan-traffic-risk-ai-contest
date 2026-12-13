/** 短 TTL 記憶體快取：加速地圖／meta 重複請求與頁面重繪 */
const _apiCache = new Map();
const _API_TTL_MS = 45000;

function _cacheKey(path) {
  return String(path || "");
}

function apiCacheClear(prefix) {
  if (!prefix) {
    _apiCache.clear();
    return;
  }
  const p = String(prefix);
  for (const k of [..._apiCache.keys()]) {
    if (k.startsWith(p) || k.includes(p)) _apiCache.delete(k);
  }
}

/** 會被編輯的資料（專案、匯入列、通報、縣市、助手狀態）一律讀最新，不進快取 */
const _API_LIVE = /\/api\/(projects|alerts|jobs|agent|cities|cache)/;
let _apiGen = 0;

/** 任何寫入（匯入、切換縣市／專案、助手動作…）都會讓快取失效，含不重載頁面的切換 */
(function clearCacheOnWrite() {
  const rawFetch = window.fetch;
  window.fetch = async function (input, init) {
    const method = String((init && init.method) || (input && input.method) || "GET").toUpperCase();
    if (method === "GET" || method === "HEAD") return rawFetch.call(this, input, init);
    try {
      return await rawFetch.call(this, input, init);
    } finally {
      _apiGen += 1;
      _apiCache.clear();
    }
  };
})();

/** 讀資料遇到斷線或 5xx（伺服器剛好在重啟）先等一下再試，不要整頁空掉 */
async function _fetchRetry(path, fetchOpts, waits) {
  for (let i = 0; ; i++) {
    try {
      const res = await fetch(path, fetchOpts || undefined);
      if (res.status < 500 || i >= waits.length) return res;
    } catch (e) {
      if (i >= waits.length) throw e;
    }
    await new Promise((r) => setTimeout(r, waits[i]));
  }
}

async function api(path, opts) {
  const o = opts || {};
  const key = _cacheKey(path);
  const noCache = !!o.noCache || _API_LIVE.test(path);
  const gen = _apiGen;
  if (!noCache && !o.method) {
    const hit = _apiCache.get(key);
    if (hit && hit.exp > Date.now()) return hit.data;
  }
  const isGet = !o.fetchOpts || !o.fetchOpts.method || String(o.fetchOpts.method).toUpperCase() === "GET";
  const res = await _fetchRetry(path, o.fetchOpts, isGet ? [1000, 3000, 6000] : []);
  if (!res.ok) throw new Error(`${res.status} ${path}`);
  const data = await res.json();
  if (!noCache && !o.method && gen === _apiGen) {
    _apiCache.set(key, { exp: Date.now() + (o.ttlMs || _API_TTL_MS), data });
    // 避免快取無限膨脹
    if (_apiCache.size > 80) {
      const first = _apiCache.keys().next().value;
      _apiCache.delete(first);
    }
  }
  return data;
}

window.apiCacheClear = apiCacheClear;

/** 匯入資料／專案名稱等使用者文字，放進 innerHTML 前先跳脫 */
function escHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/** Chart.js（本機 vendor／defer）：短等載入；失敗不擋整頁 */
function whenChartReady() {
  if (window.Chart) return Promise.resolve(true);
  return new Promise((resolve) => {
    const finish = () => resolve(!!window.Chart);
    if (document.readyState === "complete") {
      setTimeout(finish, 120);
      return;
    }
    window.addEventListener(
      "load",
      () => {
        if (window.Chart) finish();
        else setTimeout(finish, 200);
      },
      { once: true }
    );
  });
}

/** 畫圖失敗只影響該圖，不讓整頁初始化中斷 */
function drawChart(canvasId, config) {
  const handle = {
    chart: null,
    destroyed: false,
    destroy() {
      this.destroyed = true;
      if (this.chart) this.chart.destroy();
    },
  };
  whenChartReady().then((ok) => {
    const canvas = document.getElementById(canvasId);
    if (!canvas || handle.destroyed) return;
    if (ok) {
      // 填滿外框：預設固定長寬比會讓圖只占一半寬
      config.options = { maintainAspectRatio: false, ...config.options };
      handle.chart = new Chart(canvas, config);
      return;
    }
    if (canvas.dataset.offlineNote) return;
    canvas.dataset.offlineNote = "1";
    const p = document.createElement("p");
    p.className = "muted";
    p.textContent = "圖表元件未載入（可能離線），其餘數字與地圖不受影響。";
    canvas.insertAdjacentElement("beforebegin", p);
    canvas.style.display = "none";
  }).catch(console.error);
  return handle;
}

const GRADIENTS = {
  "112": { 0.2: "#edf8e9", 0.4: "#bae4b3", 0.6: "#74c476", 0.8: "#31a354", 1.0: "#006d2c" },
  "113": { 0.2: "#f1eef6", 0.4: "#bdc9e1", 0.6: "#74a9cf", 0.8: "#2b8cbe", 1.0: "#045a8d" },
  "114": { 0.2: "#f7f4f9", 0.4: "#c994c7", 0.6: "#df65b0", 0.8: "#dd1c77", 1.0: "#980043" },
  model: { 0.2: "#fdd0a2", 0.4: "#fd8d3c", 0.6: "#f16913", 0.8: "#d94801", 1.0: "#7f2704" },
};

const PALETTE = {
  "112": ["#edf8e9", "#bae4b3", "#74c476", "#31a354", "#006d2c"],
  "113": ["#f1eef6", "#bdc9e1", "#74a9cf", "#2b8cbe", "#045a8d"],
  "114": ["#f7f4f9", "#c994c7", "#df65b0", "#dd1c77", "#980043"],
  model: ["#fdd0a2", "#fd8d3c", "#f16913", "#d94801", "#7f2704"],
};

function layerKey(layer) {
  if (String(layer).startsWith("112")) return "112";
  if (String(layer).startsWith("113")) return "113";
  if (String(layer).startsWith("114")) return "114";
  return "model";
}

function colorFor(intensity, layer) {
  const pal = PALETTE[layerKey(layer)];
  if (intensity >= 0.95) return pal[4];
  if (intensity >= 0.8) return pal[3];
  if (intensity >= 0.6) return pal[2];
  if (intensity >= 0.4) return pal[1];
  return pal[0];
}
