(() => {
  // Under /III_Demo/Andy/traffic/, strip prefix so "/" means app home (not All-in-One / 長照 portal).
  const PAGE =
    typeof window.appPath === "function"
      ? window.appPath()
      : (location.pathname || "/");
  const resolveHref =
    typeof window.resolveAppHref === "function"
      ? window.resolveAppHref
      : (p) => p || "/";
  let currentJobId = null;
  let pollTimer = null;

  async function loadDistricts(cityId, selectedDistrict = "") {
    const sel = document.getElementById("districtSelect");
    const wrap = document.getElementById("districtWrap");
    if (!sel || !wrap) return [];
    try {
      const data = await api(`/api/cities/${cityId}/districts`);
      const ds = data.districts || [];
      sel.innerHTML =
        `<option value="">全市（較慢）</option>` +
        ds
          .map((d) => {
            const label = cityId === "tainan" && d === "永康區" ? "永康區（預設）" : d;
            return `<option value="${d}">${label}</option>`;
          })
          .join("");
      let pick = String(selectedDistrict || "").replace("（預設）", "").replace("（示範範圍）", "").trim();
      // 臺南未指定行政區時預設永康
      if (!pick && cityId === "tainan" && ds.includes("永康區")) pick = "永康區";
      if (pick && ds.includes(pick)) sel.value = pick;
      wrap.style.display = "block";
      return ds;
    } catch (e) {
      wrap.style.display = "none";
      return [];
    }
  }

  async function applyCityDistrict(cityId, district, { reload = true, allowUnready = true } = {}) {
    const res = await fetch("/api/cities/active", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        city_id: cityId,
        district: district || null,
        allow_unready: !!allowUnready,
      }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.detail || "切換縣市失敗");
    // 改縣市會清空專案：同步 UI
    const projSel = document.getElementById("projectSelect");
    if (projSel) projSel.value = "none";
    const hint = document.getElementById("projectHint");
    if (hint) hint.textContent = "空白＝不使用專案｜資料跟上方縣市／行政區";
    if (reload) location.reload();
    return body;
  }

  function el(html) {
    const d = document.createElement("div");
    d.innerHTML = html.trim();
    return d.firstElementChild;
  }

  function looksLikeCode(s) {
    const t = String(s || "").trim();
    return !t || /^(IX|S|SEG|R)?[\d_\-]{3,}$/i.test(t) || /^[A-Z]{1,3}\d{3,}$/i.test(t);
  }

  function selectedSegmentId() {
    const place = document.getElementById("place");
    if (place && place.value) return place.value;
    const build = document.getElementById("buildPlaces");
    if (build && build.selectedOptions && build.selectedOptions.length) {
      return build.selectedOptions[0].value;
    }
    return null;
  }

  function selectedName() {
    const place = document.getElementById("place");
    if (place && place.value && place.selectedOptions && place.selectedOptions[0]) {
      const t = String(place.selectedOptions[0].textContent || "").trim();
      if (t && !looksLikeCode(t)) return t;
      if (t) return t;
    }
    const build = document.getElementById("buildPlaces");
    if (build && build.selectedOptions && build.selectedOptions.length) {
      const t = String(build.selectedOptions[0].textContent || "").trim();
      if (t) return t;
    }
    return "（尚未選地點）";
  }

  function syncStatusLine(extra) {
    const st = document.getElementById("agentStatus");
    const mode = document.getElementById("agentMode");
    const modeText = mode ? mode.textContent : "";
    if (st) {
      const base = extra || modeText || "規則引擎模式";
      st.textContent = `${base}｜${selectedName()}`;
    }
  }

  function layerState() {
    const out = {};
    const map = {
      layer: "layer",
      ped: "f_ped",
      moto: "f_moto",
      night: "f_night",
      school: "f_school",
      ix: "f_ix",
      seg: "f_seg",
    };
    Object.entries(map).forEach(([key, id]) => {
      const n = document.getElementById(id) || document.getElementById(key);
      if (!n) return;
      out[key] = n.type === "checkbox" ? !!n.checked : n.value;
    });
    return out;
  }

  const CONFIRM_TYPES = new Set([
    "navigate",
    "open_import",
    "add_construction",
    "set_construction",
    "set_city",
    "set_project",
    "start_city_run",
  ]);
  const undoStack = [];
  let pendingConfirm = null;
  let lastModeLabel = "規則引擎模式";

  function actionSummary(a) {
    if (!a || !a.type) return "";
    if (a.type === "navigate") {
      const labels = { "/": "版面①", "/traffic": "版面②", "/vision": "版面③" };
      return `切到 ${labels[a.page] || a.page || "其他頁"}`;
    }
    if (a.type === "open_import") return "開啟匯入區";
    if (a.type === "add_construction") return `加入建設「${a.name || a.segment_id || ""}」`;
    if (a.type === "set_construction") return `設定建設選集（${(a.segment_ids || []).length} 處）`;
    if (a.type === "set_city") return `切換縣市 ${a.city_id || ""}`;
    if (a.type === "set_project") return "切換專案";
    if (a.type === "start_city_run") return "開始計算";
    if (a.type === "set_budget_tier") return `預算 ${a.tier} 萬`;
    if (a.type === "focus_segment") return `對焦 ${a.name || a.segment_id || ""}`;
    return a.type;
  }

  function showConfirmBar(text) {
    return new Promise((resolve) => {
      const bar = document.getElementById("agentConfirm");
      const msg = document.getElementById("agentConfirmMsg");
      if (!bar || !msg) {
        resolve(window.confirm(text));
        return;
      }
      pendingConfirm = resolve;
      msg.textContent = text;
      bar.classList.add("show");
    });
  }

  function hideConfirmBar(ok) {
    const bar = document.getElementById("agentConfirm");
    if (bar) bar.classList.remove("show");
    if (pendingConfirm) {
      const r = pendingConfirm;
      pendingConfirm = null;
      r(!!ok);
    }
  }

  function pushUndo(entry) {
    if (!entry) return;
    undoStack.push(entry);
    if (undoStack.length > 12) undoStack.shift();
    const btn = document.getElementById("agentUndo");
    if (btn) btn.disabled = !undoStack.length;
  }

  async function undoLast() {
    const entry = undoStack.pop();
    const btn = document.getElementById("agentUndo");
    if (btn) btn.disabled = !undoStack.length;
    if (!entry) {
      await appendMsg("bot", "沒有可復原的步驟。");
      return;
    }
    if (typeof entry.run === "function") {
      await entry.run();
    } else if (entry.actions) {
      await applyActions(entry.actions, { skipConfirm: true, skipUndo: true });
    }
    await appendMsg("bot", `已復原：${entry.label || "上一步"}`);
    pulseSelector("#map,.map-box,#flowMaps,.flow-maps", 2200);
    syncStatusLine(lastModeLabel);
  }

  function paintFacts(facts) {
    const box = document.getElementById("agentFacts");
    if (!box) return;
    if (!facts || !facts.length) {
      box.innerHTML = "";
      return;
    }
    box.innerHTML = facts
      .map((f) => `<div class="agent-fact"><span class="k">${esc(f.label)}</span><span class="v">${esc(f.value)}</span></div>`)
      .join("");
  }

  let typewriterToken = 0;

  function appendMsg(role, text, { typewriter = false } = {}) {
    const log = document.getElementById("agentLog");
    if (!log) return Promise.resolve();
    const row = document.createElement("div");
    row.className = `agent-msg ${role}`;
    const label = document.createElement("span");
    label.className = "agent-msg-label";
    label.textContent = role === "user" ? "你" : "回答";
    const body = document.createElement("div");
    body.className = "agent-msg-body";
    row.appendChild(label);
    row.appendChild(body);
    log.appendChild(row);
    log.scrollTop = log.scrollHeight;

    const full = String(text ?? "");
    if (!typewriter || role === "user") {
      body.textContent = full;
      log.scrollTop = log.scrollHeight;
      return Promise.resolve();
    }

    const myToken = ++typewriterToken;
    body.classList.add("typing");
    return new Promise((resolve) => {
      let i = 0;
      const step = () => {
        if (myToken !== typewriterToken) {
          body.classList.remove("typing");
          resolve();
          return;
        }
        i = Math.min(full.length, i + (full.length > 180 ? 3 : 2));
        body.textContent = full.slice(0, i);
        log.scrollTop = log.scrollHeight;
        if (i >= full.length) {
          body.classList.remove("typing");
          resolve();
          return;
        }
        setTimeout(step, 16);
      };
      step();
    });
  }

  const PENDING_KEY = "agent_pending_actions";

  function sleep(ms) {
    return new Promise((r) => setTimeout(r, ms));
  }

  function savePendingActions(actions, fromIndex) {
    const rest = (actions || []).slice(fromIndex);
    if (!rest.length) return;
    try {
      sessionStorage.setItem(PENDING_KEY, JSON.stringify(rest));
    } catch (_) {}
  }

  function loadPendingActions() {
    try {
      const raw = sessionStorage.getItem(PENDING_KEY);
      if (!raw) return [];
      sessionStorage.removeItem(PENDING_KEY);
      const arr = JSON.parse(raw);
      return Array.isArray(arr) ? arr : [];
    } catch (_) {
      return [];
    }
  }

  function pulseSelector(selector, ms) {
    if (!selector) return;
    const nodes = [];
    String(selector)
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean)
      .forEach((s) => {
        document.querySelectorAll(s).forEach((n) => nodes.push(n));
      });
    nodes.slice(0, 6).forEach((n) => {
      n.classList.add("agent-pulse");
      try {
        n.scrollIntoView({ behavior: "smooth", block: "nearest" });
      } catch (_) {}
      setTimeout(() => n.classList.remove("agent-pulse"), ms || 3600);
    });
  }

  async function applySetDistrict(district) {
    const wrap = document.getElementById("districtWrap");
    const sel = document.getElementById("districtSelect");
    if (!sel) return;
    if (wrap) wrap.style.display = "";
    const d = district || "";
    if (d && ![...sel.options].some((o) => o.value === d)) {
      sel.add(new Option(d, d));
    }
    sel.value = d;
    sel.dispatchEvent(new Event("change"));
  }

  async function applyStartCityRun(a) {
    const city = a.city_id || document.getElementById("citySelect")?.value;
    if (!city) return;
    const district = a.district || document.getElementById("districtSelect")?.value || null;
    const years = Array.isArray(a.train_years) && a.train_years.length ? a.train_years : trainYearsFromUI();
    const predict = a.predict_year || document.getElementById("predictYear")?.value || "115";
    const sel = document.getElementById("projectSelect");
    let projectId = sel && sel.value !== "none" ? sel.value : null;
    setProgress(1, "助手啟動計算…");
    const res = await fetch("/api/jobs/city-run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        city_id: city,
        train_years: years.length ? years : ["112", "113"],
        predict_year: predict,
        project_id: projectId,
        district: district || null,
      }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      setProgress(0, body.detail || "無法開始");
      await appendMsg("bot", `計算無法啟動：${body.detail || res.statusText}`, { typewriter: true });
      return;
    }
    if (sel && body.project_id) {
      await refreshProjects().catch(() => {});
      sel.value = body.project_id;
    }
    startPoll(body.job_id, body.project_id);
  }

  async function applyOneAction(a, allActions, index) {
    if (!a || !a.type) return false;

    if (a.type === "set_project") {
      await fetch("/api/projects/active", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ project_id: a.project_id || null }),
      });
      savePendingActions(allActions, index + 1);
      location.reload();
      return true;
    }

    if (a.type === "navigate" && a.page && a.page !== PAGE) {
      savePendingActions(allActions, index + 1);
      location.href = resolveHref(a.page);
      return true;
    }

    if (a.type === "set_city" && a.city_id) {
      const citySel = document.getElementById("citySelect");
      if (citySel) {
        // 不觸發 change：該事件會立刻整頁重載，後續的匯入／計算動作就會遺失
        citySel.value = a.city_id;
        await loadDistricts(a.city_id, a.district || "");
      }
      const res = await fetch("/api/cities/active", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          city_id: a.city_id,
          allow_unready: a.allow_unready !== false,
          district: a.district || null,
        }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        await appendMsg("bot", `切換縣市失敗：${err.detail || res.statusText}`);
        return true;
      }
      if (a.district) await applySetDistrict(a.district);
      // 若後面還有匯入／計算／對焦，先不整頁重載
      const rest = (allActions || []).slice(index + 1);
      const soft =
        a.reload !== true &&
        (a.reload === false ||
          rest.some((x) =>
            ["open_import", "start_city_run", "set_district", "spotlight", "focus_segment"].includes(x.type)
          ));
      if (!soft) {
        savePendingActions(allActions, index + 1);
        location.reload();
        return true;
      }
      // 不重載時，專案選單要跟上伺服器目前的作用中專案，避免匯入到別的專案
      await refreshProjects().catch(console.error);
      return false;
    }

    if (a.type === "set_district") {
      await applySetDistrict(a.district || "");
      return false;
    }

    if (a.type === "open_import") {
      const box = document.getElementById("projectBlock") || document.getElementById("cityBlock");
      if (box) box.scrollIntoView({ behavior: "smooth", block: "nearest" });
      const file = document.getElementById("importFile");
      if (file) file.focus();
      pulseSelector("#projectBlock,#importFile,#btnImport", 4000);
      return false;
    }

    if (a.type === "open_algo") {
      const algoRoot = document.querySelector(".side-algo") || document.querySelector(".sidebar");
      const details =
        [...(algoRoot?.querySelectorAll("details") || [])].find((d) =>
          /主算法|算法/.test(d.querySelector("summary")?.textContent || "")
        ) || algoRoot?.querySelector("details");
      if (details) details.open = true;
      const mark = a.mark || "eb";
      const target =
        document.querySelector(`[data-agent="${mark}"]`) ||
        details ||
        document.querySelector(".side-algo");
      if (target) {
        target.scrollIntoView({ behavior: "smooth", block: "nearest" });
        target.classList.add("agent-pulse");
        setTimeout(() => target.classList.remove("agent-pulse"), a.ms || 4200);
      }
      return false;
    }

    if (a.type === "open_honesty") {
      const card = document.getElementById("honestyCard");
      if (card) {
        if (card.tagName === "DETAILS") card.open = true;
        card.scrollIntoView({ behavior: "smooth", block: "nearest" });
        card.classList.add("agent-pulse");
        setTimeout(() => card.classList.remove("agent-pulse"), a.ms || 4200);
      }
      return false;
    }

    if (a.type === "spotlight") {
      pulseSelector(a.selector, a.ms || 3600);
      return false;
    }

    if (a.type === "scroll_to" && a.selector) {
      const n = document.querySelector(a.selector);
      if (n) n.scrollIntoView({ behavior: "smooth", block: "nearest" });
      return false;
    }

    if (a.type === "start_tour") {
      startSiteTour({ force: true });
      return false;
    }

    if (a.type === "start_city_run") {
      await applyStartCityRun(a);
      return false;
    }

    if (a.type === "toggle_layer" && a.id) {
      const id = a.id.startsWith("f_") ? a.id : `f_${a.id}`;
      const n = document.getElementById(id) || document.getElementById(a.id);
      if (n && n.type === "checkbox") {
        const prev = n.checked;
        n.checked = a.value == null ? !n.checked : !!a.value;
        n.dispatchEvent(new Event("change"));
        if (!a._skipUndo) {
          pushUndo({
            label: `篩選 ${a.id}`,
            run: async () => {
              n.checked = prev;
              n.dispatchEvent(new Event("change"));
            },
          });
        }
      }
      return false;
    }

    if (a.delay_ms) await sleep(Number(a.delay_ms) || 0);

    if (typeof window.applyAgentActions === "function") {
      const beforePlace = selectedSegmentId();
      const beforeBuild = (() => {
        const sel = document.getElementById("buildPlaces");
        return sel ? [...sel.selectedOptions].map((o) => o.value) : [];
      })();
      const beforeTier = document.getElementById("tier")?.value || document.getElementById("budget")?.value;
      await window.applyAgentActions([a]);
      if (!a._skipUndo) {
        if (a.type === "add_construction" && a.segment_id) {
          pushUndo({
            label: `加入建設 ${a.name || a.segment_id}`,
            actions: [{ type: "remove_construction", segment_id: a.segment_id }],
          });
        } else if (a.type === "set_budget_tier" && beforeTier != null) {
          pushUndo({
            label: `預算 ${a.tier}`,
            actions: [{ type: "set_budget_tier", tier: Number(beforeTier) }],
          });
        } else if (a.type === "set_construction") {
          pushUndo({
            label: "建設選集",
            actions: [{ type: "set_construction", segment_ids: beforeBuild }],
          });
        } else if (a.type === "focus_segment" && beforePlace && beforePlace !== a.segment_id) {
          pushUndo({
            label: `對焦 ${a.name || a.segment_id}`,
            actions: [{ type: "focus_segment", segment_id: beforePlace }],
          });
        }
      }
      pulseSelector("#map,.map-box,#flowMaps,.flow-maps", 2400);
      return false;
    }

    if ((a.type === "focus_segment" || a.type === "add_construction") && a.segment_id) {
      const place = document.getElementById("place");
      if (place) {
        const sid = String(a.segment_id);
        let label = String(a.name || "").trim();
        if (!label || looksLikeCode(label)) {
          const build = document.getElementById("buildPlaces");
          const bopt = build && [...build.options].find((o) => o.value === sid);
          label = (bopt && bopt.textContent) || "";
          if (!label || looksLikeCode(label)) label = "（交叉路口／路段）";
        }
        let opt = [...place.options].find((o) => o.value === sid);
        if (!opt) place.add(new Option(label, sid));
        else opt.textContent = label;
        place.value = sid;
        place.dispatchEvent(new Event("change"));
        api(`/api/segment/${encodeURIComponent(sid)}`)
          .then((data) => {
            const nice = String((data && data.name) || "").trim();
            if (!nice || looksLikeCode(nice)) return;
            const o = [...place.options].find((x) => x.value === sid);
            if (o) o.textContent = nice;
            syncStatusLine(lastModeLabel);
          })
          .catch(() => {});
      }
      pulseSelector("#map,.map-box,#flowMaps,.flow-maps", 2800);
    }
    return false;
  }

  async function applyActions(actions, opts = {}) {
    if (!actions || !actions.length) return;
    const list = actions.map((a) => ({ ...a, _skipUndo: !!opts.skipUndo }));
    if (!opts.skipConfirm) {
      const needs = list.filter((a) => {
        if (!CONFIRM_TYPES.has(a.type)) return false;
        if (a.type === "navigate" && (!a.page || a.page === PAGE)) return false;
        return true;
      });
      if (needs.length) {
        const summary = needs.map(actionSummary).filter(Boolean).join("；");
        const ok = await showConfirmBar(`即將執行：${summary}。確定？`);
        if (!ok) {
          await appendMsg("bot", "已取消操作。");
          return;
        }
      }
    }
    for (let i = 0; i < list.length; i++) {
      const stop = await applyOneAction(list[i], list, i);
      if (stop) return;
    }
    if (list.some((a) => ["focus_segment", "add_construction", "spotlight", "set_flow_view"].includes(a.type))) {
      pulseSelector("#map,.map-box,#flowMaps,.flow-maps", 2200);
    }
  }

  function needsPlaceFirst(msg) {
    return /解釋此地|建議改善|加入建設|納入建設|一鍵建設/.test(msg || "");
  }

  async function runLocalQuick(q) {
    const msg = String(q || "").trim();
    if (!msg) return false;
    if (msg.includes("定位漏網") || msg === "漏網西勢路") {
      appendMsg("user", msg);
      const ok = typeof window.focusMissedCase === "function" ? await window.focusMissedCase() : false;
      appendMsg(
        "bot",
        ok
          ? "已定位漏網主案例，並同步前後對照圖（左熱點／右模型）。"
          : "目前沒有漏網主案例資料。"
      );
      return true;
    }
    if (msg.includes("示範預算") || msg.includes("預算5000")) {
      appendMsg("user", msg);
      if (typeof window.runDemoBudget5000 === "function") await window.runDemoBudget5000();
      appendMsg("bot", "已切到示範預算 5,000 萬，清單與地圖綠框已更新。可按「列印勘查清單」帶走。");
      return true;
    }
    if (msg.includes("誠實限制") || msg.includes("誠實卡") || msg.includes("決策原型限制")) {
      appendMsg("user", msg);
      const card = document.getElementById("honestyCard");
      if (card) {
        if (card.tagName === "DETAILS") card.open = true;
        card.classList.add("agent-pulse");
        card.scrollIntoView({ behavior: "smooth", block: "nearest" });
        setTimeout(() => card.classList.remove("agent-pulse"), 2800);
      }
      appendMsg(
        "bot",
        "已開啟「算法與做法 → 決策原型限制」：無全市 AADT→不是每輛車的風險；CMF 未臺南校正；件數＜5 不解讀；影像非主模型。"
      );
      return true;
    }
    if (msg.includes("第二示範") || msg.includes("臺北中山") || msg.includes("台北中山")) {
      appendMsg("user", msg);
      appendMsg("bot", "切換第二示範區：臺北中山（預載專案），頁面即將重載…");
      try {
        const data = await api("/api/projects");
        const hit = (data.projects || []).find(
          (p) =>
            p.city_id === "taipei" &&
            p.district === "中山區" &&
            (p.pack_ready || p.status === "ready")
        );
        if (hit) {
          await fetch("/api/projects/active", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ project_id: hit.id }),
          });
        } else {
          await fetch("/api/cities/active", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ city_id: "taipei", district: "中山區", allow_unready: false }),
          });
        }
        setTimeout(() => location.reload(), 600);
      } catch (e) {
        appendMsg("bot", "切換失敗，請改按側欄「示範② 臺北中山」。");
      }
      return true;
    }
    if (msg.includes("規則到通報") || msg.includes("規則→通報")) {
      appendMsg("user", msg);
      const box = document.getElementById("ruleStoryPanel");
      if (box) {
        box.classList.add("agent-pulse");
        box.scrollIntoView({ behavior: "smooth", block: "start" });
        setTimeout(() => box.classList.remove("agent-pulse"), 2800);
      }
      if (typeof window.refreshAlertCopyStory === "function") window.refreshAlertCopyStory();
      appendMsg("bot", "已展開「一條規則→通報文案」故事卡（③延伸，非主模型）。");
      return true;
    }
    if (
      msg === "公式" ||
      msg === "公式解釋" ||
      msg.includes("解釋公式") ||
      msg.includes("公式一覽") ||
      msg.includes("算法說明")
    ) {
      // 走 API，讓後端回完整口述稿並開側欄；此處只擋「公式」誤進 LLM 慢路徑的體感
      return false;
    }
    if (msg.includes("開始導覽") || msg === "導覽" || msg.includes("完整導覽")) {
      appendMsg("user", msg);
      appendMsg(
        "bot",
        msg.includes("完整")
          ? "開始完整導覽：①重點（公式／誠實／漏網）→②呈現（Capture／車流）→③Demo。"
          : "開始本頁導覽；若要跨三頁請按「完整導覽」。"
      );
      startSiteTour({ force: true });
      return true;
    }
    return false;
  }

  async function send(text) {
    const msg = (text || "").trim();
    if (!msg) return;
    if (needsPlaceFirst(msg) && !selectedSegmentId() && !/加入.+做建設|大同|永平|中華|南台|西勢/.test(msg)) {
      appendMsg("user", msg);
      await appendMsg("bot", "請先在地圖或地點清單選一個路段／路口，再按「解釋此地／建議改善」。", {
        typewriter: true,
      });
      pulseSelector("#place,#sidePlace,#map,.map-box", 2800);
      syncStatusLine(lastModeLabel);
      return;
    }
    appendMsg("user", msg);
    const input = document.getElementById("agentInput");
    if (input) input.value = "";
    syncStatusLine("思考中…");
    const projSel = document.getElementById("projectSelect");
    const citySel = document.getElementById("citySelect");
    try {
      const res = await fetch("/api/agent/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: msg,
          selected_segment_id: selectedSegmentId(),
          page: PAGE,
          active_project_id: projSel && projSel.value && projSel.value !== "none" ? projSel.value : null,
          city_id: citySel ? citySel.value : null,
          layers: layerState(),
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      syncStatusLine("回答中…");
      await appendMsg("bot", data.reply || "（無回覆）", { typewriter: true });
      paintFacts(data.facts || []);
      await applyActions(data.ui_actions || []);
      const ls = data.llm_status || {};
      let llmTag;
      if (data.llm) {
        llmTag = `LLM｜${data.llm_model || ls.model || ""}`;
        setModeBadge(true, llmTag);
      } else {
        llmTag = "規則引擎模式";
        setModeBadge(false, llmTag);
        if (data.llm_error) {
          // 不把模糊錯誤塞進主狀態；僅附註於 facts 若需要
        }
      }
      lastModeLabel = llmTag;
      syncStatusLine(llmTag);
    } catch (e) {
      console.error(e);
      await appendMsg("bot", `連線失敗：${e.message || e}。目前可繼續用規則引擎模式。`, {
        typewriter: true,
      });
      setModeBadge(false, "規則引擎模式");
      lastModeLabel = "規則引擎模式";
      syncStatusLine("規則引擎模式");
    }
  }

  function setModeBadge(isLlm, label) {
    const mode = document.getElementById("agentMode");
    if (!mode) return;
    mode.textContent = label || (isLlm ? "LLM" : "規則引擎模式");
    mode.classList.toggle("llm", !!isLlm);
    mode.classList.toggle("rule", !isLlm);
  }

  async function initCitySelect() {
    const sel = document.getElementById("citySelect");
    const distSel = document.getElementById("districtSelect");
    const hint = document.getElementById("cityHint");
    if (!sel) return;
    try {
      const data = await api("/api/cities");
      sel.innerHTML = (data.cities || [])
        .map(
          (c) =>
            `<option value="${c.id}" ${c.active ? "selected" : ""}>
              ${c.label}${c.ready ? "" : "（未就緒｜可計算）"}
            </option>`
        )
        .join("");
      const active = data.active || {};
      const dist0 = active.district || "";
      await loadDistricts(active.id, dist0);
      if (hint) {
        const scope =
          active.id === "tainan" && (!dist0 || dist0 === "永康區")
            ? "永康區（預設）"
            : active.focus_label || dist0 || "—";
        hint.textContent = `同時限一市｜範圍：${scope}｜與專案分開；選專案才會改這裡`;
        // 所選區還沒算過時，明講目前看到的是哪一區的資料
        api("/api/meta")
          .then((m) => {
            if (m.pending_note) hint.textContent = `${m.pending_note}｜要看這一區請按「開始計算」`;
          })
          .catch(() => {});
      }
      sel.addEventListener("change", async () => {
        const id = sel.value;
        const city = (data.cities || []).find((c) => c.id === id);
        await loadDistricts(id, id === "tainan" ? "永康區" : "");
        const district = document.getElementById("districtSelect")?.value || "";
        if (city && !city.ready) {
          if (hint) {
            hint.textContent = `${city.label}：請選行政區後按「開始計算」（會清空專案選單）`;
          }
          try {
            await applyCityDistrict(id, district, { reload: false, allowUnready: true });
          } catch (err) {
            alert(err.message || err);
          }
          return;
        }
        try {
          await applyCityDistrict(id, district, { reload: true, allowUnready: true });
        } catch (err) {
          alert(err.message || err);
        }
      });
      if (distSel && !distSel._ykBound) {
        distSel._ykBound = true;
        distSel.addEventListener("change", async () => {
          const id = sel.value;
          const district = distSel.value || "";
          try {
            await applyCityDistrict(id, district, { reload: true, allowUnready: true });
          } catch (err) {
            alert(err.message || err);
          }
        });
      }
    } catch (e) {
      console.error(e);
      if (hint) hint.textContent = "縣市列表載入失敗";
    }
  }

  function trainYearsFromUI() {
    return ["112", "113", "114"].filter((y) => {
      const n = document.getElementById(`ty${y}`);
      return n && n.checked;
    });
  }

  async function refreshProjects() {
    const sel = document.getElementById("projectSelect");
    const hint = document.getElementById("projectHint");
    if (!sel) return;
    const data = await api("/api/projects");
    const active = data.active_project_id;
    sel.innerHTML =
      `<option value="none"${active ? "" : " selected"}>（空白）</option>` +
      (data.projects || [])
        .map(
          (p) =>
            `<option value="${p.id}" ${p.id === active ? "selected" : ""}>${esc(p.name)}${
              p.pack_ready || p.status === "ready" ? " ✓" : ` [${p.status}]`
            }${p.city_id || p.district ? `｜${esc([p.city_label || p.city_id, p.district].filter(Boolean).join("／"))}` : ""}</option>`
        )
        .join("");
    if (!active) sel.value = "none";
    if (hint) {
      const cur = (data.projects || []).find((p) => p.id === active);
      hint.textContent = cur
        ? `作用中：${cur.name}${cur.district ? "／" + cur.district : ""}｜已同步上方縣市／行政區`
        : "空白＝不使用專案｜預設跟上方「臺南市／永康區（預設）」";
    }
    // 若有作用中專案：上方縣市／行政區對齊專案（載入時校正）
    if (active) {
      const cur = (data.projects || []).find((p) => p.id === active);
      if (cur && cur.city_id) {
        const citySel = document.getElementById("citySelect");
        if (citySel && citySel.value !== cur.city_id) citySel.value = cur.city_id;
        await loadDistricts(cur.city_id, cur.district || "");
      }
    }
    await refreshRowSummary();
  }

  async function refreshRowSummary() {
    const box = document.getElementById("importSummary");
    const sel = document.getElementById("projectSelect");
    if (!box || !sel || sel.value === "none") {
      if (box) box.textContent = "";
      return;
    }
    try {
      const a = await api(`/api/projects/${sel.value}/rows?kind=accidents`);
      const c = await api(`/api/projects/${sel.value}/rows?kind=construction`);
      const ae = (a.rows || []).filter((r) => r.enabled).length;
      const ce = (c.rows || []).filter((r) => r.enabled).length;
      const ai = (a.rows || []).filter((r) => r.has_issues).length;
      const ci = (c.rows || []).filter((r) => r.has_issues).length;
      let errN = 0;
      try {
        const er = await api(`/api/projects/${sel.value}/import-errors`);
        errN = (er.errors || []).length;
      } catch (_) {}
      box.innerHTML = `<button type="button" class="linkish import-summary-btn" id="btnOpenImportRows" title="開啟匯入資料">事故 ${ae}/${(a.rows || []).length} 啟用｜施工 ${ce}/${(c.rows || []).length} 啟用</button>
        <span class="muted">｜問題 ${ai + ci}｜匯入錯誤 ${errN}</span>
        <button type="button" class="linkish" id="btnFilterRows">篩選／刪除列</button>`;
      const open = () => openRowEditor(sel.value);
      document.getElementById("btnOpenImportRows")?.addEventListener("click", open);
      document.getElementById("btnFilterRows")?.addEventListener("click", open);
    } catch (e) {
      box.textContent = "";
    }
  }

  function ensureRowModal() {
    if (document.getElementById("importRowsModal")) return;
    const modal = el(`
      <div class="import-modal" id="importRowsModal" hidden>
        <div class="import-modal-card" role="dialog" aria-modal="true" aria-labelledby="importModalTitle">
          <div class="import-modal-head">
            <strong id="importModalTitle">匯入資料</strong>
            <button type="button" class="btn ghost" id="btnCloseImportModal">關閉</button>
          </div>
          <div class="import-modal-tabs">
            <button type="button" class="tab on" data-kind="accidents">事故</button>
            <button type="button" class="tab" data-kind="construction">施工</button>
            <button type="button" class="tab" data-kind="errors">匯入錯誤</button>
          </div>
          <div class="import-filters" id="importFilters">
            <label>狀態
              <select id="fltEnabled">
                <option value="">全部</option>
                <option value="1">已啟用</option>
                <option value="0">已停用</option>
              </select>
            </label>
            <label>品質
              <select id="fltQuality">
                <option value="">全部</option>
                <option value="issues">有問題</option>
                <option value="clean">無問題</option>
                <option value="fit">擬合／測試標記</option>
                <option value="error_mark">錯誤訊息標記</option>
                <option value="dup">重複座標</option>
              </select>
            </label>
            <label>年份 <input id="fltYear" type="text" placeholder="如 114" /></label>
            <label>類型／工法 <input id="fltType" type="text" placeholder="關鍵字" /></label>
            <label>行政區 <input id="fltDistrict" type="text" placeholder="如 中山區" /></label>
            <label>關鍵字 <input id="fltKeyword" type="text" placeholder="備註／路名／id" /></label>
            <button type="button" class="btn ghost" id="btnApplyFilter">套用篩選</button>
          </div>
          <div class="import-actions">
            <button type="button" class="btn ghost" id="btnSelAllVisible">全選可見</button>
            <button type="button" class="btn ghost" id="btnEnableSel">啟用選取</button>
            <button type="button" class="btn ghost" id="btnDisableSel">停用選取</button>
            <button type="button" class="btn ghost" id="btnDelSel">刪除選取</button>
            <button type="button" class="btn" id="btnDelFit">刪除擬合／測試</button>
            <button type="button" class="btn" id="btnDelErrMark">刪除錯誤標記列</button>
            <button type="button" class="btn" id="btnDelIssues">刪除有問題列</button>
            <button type="button" class="btn ghost" id="btnDelFilterMatch">刪除符合篩選</button>
            <button type="button" class="btn ghost" id="btnClearImportErr">清空錯誤訊息</button>
          </div>
          <p class="muted" id="importModalHint" style="margin:0.2rem 0;font-size:0.75rem"></p>
          <div class="import-table-wrap">
            <table class="import-table" id="importRowsTable">
              <thead></thead>
              <tbody></tbody>
            </table>
          </div>
        </div>
      </div>`);
    document.body.appendChild(modal);
    modal.addEventListener("click", (e) => {
      if (e.target === modal) closeRowEditor();
    });
    document.getElementById("btnCloseImportModal")?.addEventListener("click", closeRowEditor);
  }

  let rowEditorState = { projectId: null, kind: "accidents", rows: [], errors: [] };

  function closeRowEditor() {
    const modal = document.getElementById("importRowsModal");
    if (modal) modal.hidden = true;
  }

  function currentFilterBody(action) {
    const q = document.getElementById("fltQuality")?.value || "";
    return {
      kind: rowEditorState.kind === "errors" ? "accidents" : rowEditorState.kind,
      action: action || "preview",
      enabled: document.getElementById("fltEnabled")?.value || null,
      has_issues: q === "issues" ? true : q === "clean" ? false : null,
      fit_or_test: q === "fit" ? true : null,
      error_marked: q === "error_mark" ? true : null,
      duplicates_only: q === "dup" ? true : null,
      year: document.getElementById("fltYear")?.value?.trim() || null,
      type_or_treatment: document.getElementById("fltType")?.value?.trim() || null,
      district: document.getElementById("fltDistrict")?.value?.trim() || null,
      keyword: document.getElementById("fltKeyword")?.value?.trim() || null,
    };
  }

  function rowMatchesLocalFilter(r) {
    const en = document.getElementById("fltEnabled")?.value || "";
    if (en === "1" && !r.enabled) return false;
    if (en === "0" && r.enabled) return false;
    const q = document.getElementById("fltQuality")?.value || "";
    if (q === "issues" && !r.has_issues) return false;
    if (q === "clean" && r.has_issues) return false;
    if (q === "fit" && !r.is_fit_or_test) return false;
    if (q === "error_mark" && !r.is_error_marked) return false;
    if (q === "dup" && !(r.issues || []).includes("重複座標")) return false;
    const year = document.getElementById("fltYear")?.value?.trim();
    if (year && String(r.year || "") !== year) return false;
    const typ = document.getElementById("fltType")?.value?.trim();
    if (typ && !`${r.type || ""}${r.treatment || ""}`.includes(typ)) return false;
    const dist = document.getElementById("fltDistrict")?.value?.trim();
    if (dist && !(r.district || "").includes(dist)) return false;
    const kw = (document.getElementById("fltKeyword")?.value || "").trim().toLowerCase();
    if (kw) {
      const blob = [r.row_id, r.note, r.type, r.treatment, r.road, r.city, r.district, r.date, r.year]
        .map((x) => String(x || "").toLowerCase())
        .join(" ");
      if (!blob.includes(kw)) return false;
    }
    return true;
  }

  function renderRowTable() {
    const table = document.getElementById("importRowsTable");
    const hint = document.getElementById("importModalHint");
    if (!table) return;
    const thead = table.querySelector("thead");
    const tbody = table.querySelector("tbody");
    if (rowEditorState.kind === "errors") {
      thead.innerHTML = `<tr><th>#</th><th>原因</th><th>欄位摘要</th></tr>`;
      const errs = rowEditorState.errors || [];
      tbody.innerHTML = errs.length
        ? errs
            .map(
              (e) => `<tr class="row-error">
            <td>${e.row_index ?? ""}</td>
            <td>${esc(e.reason || "")}</td>
            <td class="muted">${esc(JSON.stringify(e.sample || {}))}</td>
          </tr>`
            )
            .join("")
        : `<tr><td colspan="3" class="muted">目前沒有匯入錯誤訊息</td></tr>`;
      if (hint) hint.textContent = `匯入錯誤 ${errs.length} 筆（匯入時略過的列）`;
      return;
    }
    const isAcc = rowEditorState.kind === "accidents";
    thead.innerHTML = `<tr>
      <th><input type="checkbox" id="chkAllRows" /></th>
      <th>id</th><th>啟用</th>
      ${isAcc ? "<th>類型</th><th>年</th><th>行政區</th>" : "<th>路名</th><th>工法</th><th>成本</th>"}
      <th>備註</th><th>問題</th>
    </tr>`;
    const rows = (rowEditorState.rows || []).filter(rowMatchesLocalFilter);
    tbody.innerHTML = rows.length
      ? rows
          .map((r) => {
            const issues = (r.issues || []).join("；");
            return `<tr class="${r.has_issues ? "row-issue" : ""}" data-id="${esc(r.row_id)}">
            <td><input type="checkbox" class="rowChk" value="${esc(r.row_id)}" /></td>
            <td>${esc(r.row_id)}</td>
            <td>${r.enabled ? "ON" : "off"}</td>
            ${
              isAcc
                ? `<td>${esc(r.type || "")}</td><td>${esc(r.year || "")}</td><td>${esc(r.district || "")}</td>`
                : `<td>${esc(r.road || "")}</td><td>${esc(r.treatment || "")}</td><td>${esc(r.cost || "")}</td>`
            }
            <td>${esc(r.note || "")}</td>
            <td class="issue-cell">${esc(issues || "—")}</td>
          </tr>`;
          })
          .join("")
      : `<tr><td colspan="8" class="muted">沒有符合篩選的列</td></tr>`;
    if (hint) {
      hint.textContent = `顯示 ${rows.length}／${(rowEditorState.rows || []).length} 筆｜勾選後可啟用／停用／刪除；也可一鍵刪除擬合／測試或有問題列`;
    }
    document.getElementById("chkAllRows")?.addEventListener("change", (e) => {
      tbody.querySelectorAll(".rowChk").forEach((c) => {
        c.checked = !!e.target.checked;
      });
    });
  }

  function selectedRowIds() {
    return [...document.querySelectorAll("#importRowsTable .rowChk:checked")].map((c) => c.value);
  }

  async function patchSelected(op) {
    const ids = selectedRowIds();
    if (!ids.length) {
      alert("請先勾選列");
      return;
    }
    const body = { kind: rowEditorState.kind, updates: [], delete_ids: [] };
    if (op === "delete") body.delete_ids = ids;
    else body.updates = ids.map((row_id) => ({ row_id, enabled: op === "enable" }));
    const res = await fetch(`/api/projects/${rowEditorState.projectId}/rows`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const err = await res.json().catch(() => ({}));
    if (!res.ok) {
      alert(err.detail || "更新失敗");
      return;
    }
    await reloadRowEditorData();
    await refreshRowSummary();
  }

  async function runFilterAction(action, extra) {
    if (rowEditorState.kind === "errors") {
      alert("請切到事故或施工分頁再批次處理");
      return;
    }
    const body = { ...currentFilterBody(action), ...(extra || {}) };
    if (action !== "preview") {
      const prev = await fetch(`/api/projects/${rowEditorState.projectId}/rows/filter`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...body, action: "preview" }),
      });
      const p = await prev.json().catch(() => ({}));
      if (!prev.ok) {
        alert(p.detail || "篩選失敗");
        return;
      }
      if (!p.matched) {
        alert("沒有符合條件的列");
        return;
      }
      if (!confirm(`將對 ${p.matched} 筆執行「${action}」，確定？`)) return;
    }
    const res = await fetch(`/api/projects/${rowEditorState.projectId}/rows/filter`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      alert(data.detail || "操作失敗");
      return;
    }
    if (action === "preview") {
      alert(`符合篩選：${data.matched || 0} 筆`);
      return;
    }
    await reloadRowEditorData();
    await refreshRowSummary();
  }

  async function reloadRowEditorData() {
    const { projectId, kind } = rowEditorState;
    if (kind === "errors") {
      const er = await api(`/api/projects/${projectId}/import-errors`);
      rowEditorState.errors = er.errors || [];
    } else {
      const data = await api(`/api/projects/${projectId}/rows?kind=${kind}`);
      rowEditorState.rows = data.rows || [];
    }
    renderRowTable();
  }

  async function openRowEditor(projectId, initialKind) {
    ensureRowModal();
    rowEditorState.projectId = projectId;
    rowEditorState.kind = initialKind || "accidents";
    const modal = document.getElementById("importRowsModal");
    modal.hidden = false;
    modal.querySelectorAll(".import-modal-tabs .tab").forEach((t) => {
      t.classList.toggle("on", t.getAttribute("data-kind") === rowEditorState.kind);
      t.onclick = async () => {
        rowEditorState.kind = t.getAttribute("data-kind");
        modal.querySelectorAll(".import-modal-tabs .tab").forEach((x) => x.classList.remove("on"));
        t.classList.add("on");
        const filters = document.getElementById("importFilters");
        if (filters) filters.style.display = rowEditorState.kind === "errors" ? "none" : "";
        await reloadRowEditorData();
      };
    });
    document.getElementById("btnApplyFilter").onclick = () => renderRowTable();
    document.getElementById("btnSelAllVisible").onclick = () => {
      document.querySelectorAll("#importRowsTable .rowChk").forEach((c) => {
        c.checked = true;
      });
    };
    document.getElementById("btnEnableSel").onclick = () => patchSelected("enable");
    document.getElementById("btnDisableSel").onclick = () => patchSelected("disable");
    document.getElementById("btnDelSel").onclick = () => {
      if (confirm("確定刪除勾選列？")) patchSelected("delete");
    };
    const clearScope = {
      has_issues: null,
      enabled: null,
      error_marked: null,
      duplicates_only: null,
      year: null,
      type_or_treatment: null,
      district: null,
      keyword: null,
      fit_or_test: null,
    };
    document.getElementById("btnDelFit").onclick = () =>
      runFilterAction("delete", { ...clearScope, fit_or_test: true });
    document.getElementById("btnDelErrMark").onclick = () =>
      runFilterAction("delete", { ...clearScope, error_marked: true });
    document.getElementById("btnDelIssues").onclick = () =>
      runFilterAction("delete", { ...clearScope, has_issues: true });
    document.getElementById("btnDelFilterMatch").onclick = () => runFilterAction("delete");
    document.getElementById("btnClearImportErr").onclick = async () => {
      await fetch(`/api/projects/${projectId}/import-errors`, { method: "DELETE" });
      if (rowEditorState.kind === "errors") await reloadRowEditorData();
      await refreshRowSummary();
    };
    const filters = document.getElementById("importFilters");
    if (filters) filters.style.display = rowEditorState.kind === "errors" ? "none" : "";
    await reloadRowEditorData();
  }

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function setProgress(pct, msg) {
    const bar = document.getElementById("jobBar");
    const lab = document.getElementById("jobLabel");
    if (bar) bar.style.width = `${Math.max(0, Math.min(100, pct))}%`;
    if (lab) lab.textContent = msg || `${Math.round(pct)}%`;
  }

  function stopPoll() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function startPoll(jobId, projectId) {
    stopPoll();
    currentJobId = jobId;
    pollTimer = setInterval(async () => {
      try {
        const j = await api(`/api/jobs/${jobId}`);
        const p = j.progress || {};
        setProgress(p.percent || 0, `${p.step || ""}｜${p.message || j.status}`);
        if (j.status === "done") {
          stopPoll();
          setProgress(100, "完成｜切換專案中…");
          await fetch("/api/projects/active", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ project_id: projectId || j.project_id }),
          });
          location.reload();
        }
        if (j.status === "error") {
          stopPoll();
          setProgress(p.percent || 0, `失敗：${j.error || p.message}`);
          alert(j.error || "計算失敗");
        }
      } catch (e) {
        console.error(e);
      }
    }, 1500);
  }

  async function initProjectBlock() {
    const sel = document.getElementById("projectSelect");
    if (!sel) return;
    await refreshProjects();
    sel.addEventListener("change", async () => {
      const id = sel.value === "none" ? null : sel.value;
      const res = await fetch("/api/projects/active", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ project_id: id }),
      });
      if (!res.ok) {
        alert("切換專案失敗");
        return;
      }
      location.reload();
    });

    document.getElementById("btnNewProject")?.addEventListener("click", async () => {
      const name = prompt("專案名稱", `匯入 ${new Date().toLocaleDateString()}`);
      if (!name) return;
      await fetch("/api/projects", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, type: "import_overlay" }),
      });
      await refreshProjects();
    });

    document.getElementById("btnDelProject")?.addEventListener("click", async () => {
      const id = sel.value;
      if (!id || id === "none") return;
      if (!confirm("確定整包刪除此專案？（不影響原永康檔）")) return;
      await fetch(`/api/projects/${id}`, { method: "DELETE" });
      location.reload();
    });

    document.getElementById("btnImport")?.addEventListener("click", async () => {
      let id = sel.value;
      if (!id || id === "none") {
        const created = await (
          await fetch("/api/projects", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: `匯入 ${new Date().toLocaleDateString()}`, type: "import_overlay" }),
          })
        ).json();
        id = created.id;
        await fetch("/api/projects/active", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ project_id: id }),
        });
        await refreshProjects();
        sel.value = id;
      }
      const rawKind = document.getElementById("importKind")?.value || "accidents";
      const [kindPart, modePart] = rawKind.split("|");
      const kind = kindPart === "construction" ? "construction" : "accidents";
      const replace = modePart === "replace";
      const file = document.getElementById("importFile")?.files?.[0];
      if (!file) {
        alert("請選擇 CSV／Excel");
        return;
      }
      const fd = new FormData();
      fd.append("file", file);
      const qs = new URLSearchParams({ kind, replace: replace ? "true" : "false" });
      const res = await fetch(`/api/projects/${id}/import?${qs}`, {
        method: "POST",
        body: fd,
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        alert(body.detail || "匯入失敗");
        return;
      }
      const skipped = body.skipped || 0;
      alert(
        `匯入成功：+${body.added}（合計 ${body.total}，略過 ${skipped}）${
          skipped ? "\n略過列可在「篩選／刪除列 → 匯入錯誤」查看" : ""
        }`
      );
      await refreshRowSummary();
      if (typeof window.refreshMap === "function") window.refreshMap();
      await openRowEditor(id, skipped ? "errors" : kind);
    });

    document.getElementById("btnCityRun")?.addEventListener("click", async () => {
      const city = document.getElementById("citySelect")?.value;
      const district = document.getElementById("districtSelect")?.value || null;
      if (!city) return;
      const years = trainYearsFromUI();
      if (!years.length) {
        alert("請至少勾選一個訓練年");
        return;
      }
      const predict = document.getElementById("predictYear")?.value || "115";
      let projectId = sel.value !== "none" ? sel.value : null;
      setProgress(1, "排程中…");
      const res = await fetch("/api/jobs/city-run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          city_id: city,
          train_years: years,
          predict_year: predict,
          project_id: projectId,
          district,
        }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        setProgress(0, body.detail || "無法開始");
        alert(body.detail || "無法開始計算");
        return;
      }
      await refreshProjects();
      if (body.project_id) sel.value = body.project_id;
      startPoll(body.job_id, body.project_id);
    });
  }

  function mountPanel(anchor) {
    if (document.getElementById("agentPanel")) return;
    const side = document.querySelector(".sidebar") || document.getElementById("sidebar");
    let host = anchor;
    if (!host || !side || !side.contains(host)) {
      host =
        side?.querySelector("#sidePlace") ||
        side?.querySelector("#place")?.closest(".side-section") ||
        side?.querySelector("#place")?.closest("label.field") ||
        side?.querySelector("#btnReload") ||
        side?.querySelector(".page-nav") ||
        side;
    }
    if (!host) return;
    const qb = quickButtonsForPage();
    const primaryHtml = qb.primary
      .map((b) => `<button type="button" data-q="${b.q}">${b.label}</button>`)
      .join("");
    const moreHtml = qb.more
      .map((b) => `<button type="button" data-q="${b.q}">${b.label}</button>`)
      .join("");
    const panel = el(`
      <div class="agent-panel" id="agentPanel">
        <div class="agent-head">
          <strong>AI 助手</strong>
          <div class="agent-head-actions">
            <span class="agent-mode rule" id="agentMode">規則引擎模式</span>
            <button type="button" class="agent-undo-btn" id="agentUndo" disabled title="復原上一步">復原</button>
            <button type="button" class="agent-toggle" id="agentToggle" title="收合／展開">收合</button>
          </div>
        </div>
        <div class="agent-body" id="agentBody">
          <div class="agent-status-line" id="agentStatus">目前：${selectedName()}</div>
          <div class="agent-quick" id="agentQuick">
            ${primaryHtml}
            <button type="button" class="more-toggle" id="agentMoreBtn">更多</button>
            <div class="agent-quick-more" id="agentQuickMore">${moreHtml}</div>
          </div>
          <div class="agent-confirm" id="agentConfirm">
            <span id="agentConfirmMsg"></span>
            <button type="button" class="btn" id="agentConfirmOk">確定</button>
            <button type="button" class="btn ghost" id="agentConfirmCancel">取消</button>
          </div>
          <div class="agent-log" id="agentLog"></div>
          <div class="agent-facts" id="agentFacts"></div>
          <div class="agent-input-row">
            <input type="text" id="agentInput" placeholder="問路段、改善、專案、縣市…" />
            <button type="button" class="btn" id="agentSend">送出</button>
          </div>
        </div>
      </div>`);
    if (host === side) side.appendChild(panel);
    else host.insertAdjacentElement("afterend", panel);

    document.getElementById("agentSend").addEventListener("click", () => send(document.getElementById("agentInput").value));
    document.getElementById("agentInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") send(document.getElementById("agentInput").value);
    });
    document.getElementById("agentUndo")?.addEventListener("click", () => undoLast().catch(console.error));
    document.getElementById("agentToggle")?.addEventListener("click", () => {
      panel.classList.toggle("collapsed");
      const t = document.getElementById("agentToggle");
      if (t) t.textContent = panel.classList.contains("collapsed") ? "展開" : "收合";
    });
    document.getElementById("agentMoreBtn")?.addEventListener("click", () => {
      const more = document.getElementById("agentQuickMore");
      const btn = document.getElementById("agentMoreBtn");
      if (!more) return;
      more.classList.toggle("open");
      if (btn) btn.textContent = more.classList.contains("open") ? "收起" : "更多";
    });
    document.getElementById("agentConfirmOk")?.addEventListener("click", () => hideConfirmBar(true));
    document.getElementById("agentConfirmCancel")?.addEventListener("click", () => hideConfirmBar(false));
    panel.querySelectorAll("[data-q]").forEach((b) => {
      b.addEventListener("click", () => {
        const q = b.getAttribute("data-q") || "";
        runLocalQuick(q).then((handled) => {
          if (!handled) send(q);
        });
      });
    });
    const place = document.getElementById("place");
    if (place) {
      place.addEventListener("change", () => syncStatusLine(lastModeLabel));
    }
    const build = document.getElementById("buildPlaces");
    if (build) {
      build.addEventListener("change", () => syncStatusLine(lastModeLabel));
    }
    appendMsg(
      "bot",
      "更多→「完整導覽」會依序帶過①重點頁→②呈現頁→③Demo頁（含試做與跨頁接續）。",
      { typewriter: true }
    );
    refreshLlmStatus().catch(() => {});
  }

  function lockShellLayout() {
    const shell = document.querySelector(".shell");
    if (!shell) return;
    shell.classList.remove("one-col");
    // 桌面寬度維持雙欄
    if (window.innerWidth > 980) {
      shell.style.gridTemplateColumns = "";
    }
  }

  const TOUR_RESUME_KEY = "site_full_tour_resume";

  function normTourPage(p) {
    const x = String(p || "/").split("?")[0].replace(/\/+$/, "") || "/";
    if (x.startsWith("/traffic")) return "/traffic";
    if (x.startsWith("/vision")) return "/vision";
    return "/";
  }

  function currentTourPage() {
    return normTourPage(PAGE);
  }

  /** 完整導覽＝依序帶過 ①重點 → ②呈現 → ③Demo 三頁（旁白可直接口述） */
  function buildFullSiteTourSteps() {
    const pick = (...sels) => sels.find((s) => document.querySelector(s)) || sels[0];
    const on = (page) => currentTourPage() === normTourPage(page);
    const steps = [];

    // ========== 01｜版面① 重點 ==========
    steps.push({
      phase: "01",
      phaseLabel: "①重點",
      page: "/",
      sel: ".page-nav",
      title: "完整導覽：先看版面①",
      body: "三段：①主作品重點 → ②回測／車流呈現 → ③影像 Demo。評審主軸在①；接下來先講問題定義。",
      say: "我們從版面①開始：這是主作品。",
    });
    steps.push({
      phase: "01",
      phaseLabel: "①重點",
      page: "/",
      sel: on("/") ? pick("#brandSub", ".st-title", ".page-nav") : ".page-nav",
      title: "①在解什麼問題",
      body: "口述：用訓練年事故估風險，排「有限預算先修哪」；114 只回測、不進訓練，避免考試先看答案。",
    });
    steps.push({
      phase: "01",
      phaseLabel: "①重點",
      page: "/",
      sel: on("/") ? pick(".side-algo", "#honestyCard", ".sidebar") : ".page-nav",
      title: "①公式：跨區基準＋EB",
      body: "口述：先用其他行政區學出這種路口平常大概幾件（μ），再用 EB 融合本地點自己的歷年件數。試做會打開公式區。",
      action: "open_algo_eb",
      auto: true,
    });
    steps.push({
      phase: "01",
      phaseLabel: "①重點",
      page: "/",
      sel: on("/") ? pick("#honestyCard", ".side-algo") : ".page-nav",
      title: "①誠實：決策原型限制",
      body: "口述：無全市 AADT→不是每輛車的風險；CMF 未臺南校正；件數＜5 不解讀；影像非主模型。",
      action: "open_honesty",
      auto: true,
    });
    steps.push({
      phase: "01",
      phaseLabel: "①重點",
      page: "/",
      sel: on("/") ? pick("#sideControls", "#layer", "#budget", ".sidebar") : ".page-nav",
      title: "①側欄：圖層／預算／篩選",
      body: "切風險圖層、拖預算、勾篩選（剩 N 點會顯示）。縣市／專案匯入也在左側；可示範切「臺北中山」證明可換區。",
    });
    steps.push({
      phase: "01",
      phaseLabel: "①重點",
      page: "/",
      sel: on("/") ? pick("#map", "#mapCaptureChip", "#mapTitle") : ".page-nav",
      title: "①主地圖＋Capture 晶片",
      body: "點路口／路段看風險；Capture 晶片是回測摘要（前 k% 涵蓋答案年事故，不是準確率）。",
      action: "nudge_budget",
      auto: false,
    });
    steps.push({
      phase: "01",
      phaseLabel: "①重點",
      page: "/",
      sel: on("/") ? pick(".detail-grid", "#detailCause", "#detailImprove") : ".page-nav",
      title: "①原因 × 改善",
      body: "左事故型態原因、右建議工法。樣本不足會標「先勘查」。選好地點後可按「試做」叫助手解釋此地。",
      action: "ask_explain",
      auto: false,
    });
    steps.push({
      phase: "01",
      phaseLabel: "①重點",
      page: "/",
      sel: on("/") ? pick("#budgetTable", "#budgetMeta", "#btnCsv") : ".page-nav",
      title: "①預算改善清單",
      body: "依效益／成本貪婪打包（Δ≈EB_annual·p·(1−CMF)）；可匯出 CSV。示範 5,000 萬一鍵高亮。",
      action: "nudge_budget",
      auto: true,
    });
    steps.push({
      phase: "01",
      phaseLabel: "①重點",
      page: "/",
      sel: on("/") ? pick("#btnMissed", "#missedBox", "#map") : ".page-nav",
      title: "①試做：漏網",
      body: "試做定位漏網：去年不熱、模型卻排前面——證明不是只看去年熱點。",
      action: "click_missed",
      auto: true,
    });
    steps.push({
      phase: "01",
      phaseLabel: "①重點",
      page: "/",
      sel: ".page-nav",
      title: "①結束 → 前往②",
      body: "下一步打開②：用 Capture 數字與假車流，證明①排序有用（呈現段）。",
      action: "goto_traffic",
      auto: false,
    });

    // ========== 02｜版面② 呈現 ==========
    steps.push({
      phase: "02",
      phaseLabel: "②呈現",
      page: "/traffic",
      sel: ".page-nav",
      title: "進入版面②：呈現／回測",
      body: "這一頁講證據：Capture 涵蓋答案年，並用假車流呈現建設前後差異（示意）。",
      say: "進入②：用數字與車流呈現，證明排序有用。",
    });
    steps.push({
      phase: "02",
      phaseLabel: "②呈現",
      page: "/traffic",
      sel: on("/traffic") ? pick("#capMetrics", "#mapCaptureChip", "#tier") : ".page-nav",
      title: "②Capture 數字（可口述）",
      body: "看側欄 Capture@10%：模型 vs 熱點 vs 隨機。模型高於熱點＝比「只跟去年熱點」更會抓答案年事故。",
      action: "pulse_cap",
      auto: true,
    });
    steps.push({
      phase: "02",
      phaseLabel: "②呈現",
      page: "/traffic",
      sel: on("/traffic") ? pick("#buildPlaces", "#flowMetrics", "#selectedTags") : ".page-nav",
      title: "②建設清單",
      body: "多選建設地點；指標顯示施工前後差異。點地圖也可加入。",
      action: "reload_budget",
      auto: false,
    });
    steps.push({
      phase: "02",
      phaseLabel: "②呈現",
      page: "/traffic",
      sel: on("/traffic") ? pick("#flowViewRadios", "#flowMaps", "#mapBefore") : ".page-nav",
      title: "②假車流：施工前",
      body: "試做切施工前。提醒：假車流是示意，不是真實路況感測。",
      action: "flow_before",
      auto: true,
    });
    steps.push({
      phase: "02",
      phaseLabel: "②呈現",
      page: "/traffic",
      sel: on("/traffic") ? pick("#flowViewRadios", "#mapAfter", "#flowMaps") : ".page-nav",
      title: "②試做：施工後",
      body: "試做切施工後：同預算下塞車／風險示意改善，對評審講「建設前後差在哪」。",
      action: "flow_after",
      auto: true,
    });
    steps.push({
      phase: "02",
      phaseLabel: "②呈現",
      page: "/traffic",
      sel: on("/traffic") ? pick("#mapPred", "#map114", "#compareCard") : ".page-nav",
      title: "②預測 vs 答案年",
      body: "左預測、右答案年。點任一側同步標示，方便講對上／漏網。",
    });
    steps.push({
      phase: "02",
      phaseLabel: "②呈現",
      page: "/traffic",
      sel: on("/traffic") ? pick("#residUnderTable", "#capChart", "#residChart") : ".page-nav",
      title: "②低估表／Capture 圖",
      body: "試做點最大低估第一列，地圖標出路名；圖表離線時仍可講側欄數字。",
      action: "click_under_row",
      auto: true,
    });
    steps.push({
      phase: "02",
      phaseLabel: "②呈現",
      page: "/traffic",
      sel: ".page-nav",
      title: "②結束 → 前往③",
      body: "下一步打開③：影像風險 Demo（延伸，決策仍回①預算清單）。",
      action: "goto_vision",
      auto: false,
    });

    // ========== 03｜版面③ Demo ==========
    steps.push({
      phase: "03",
      phaseLabel: "③Demo",
      page: "/vision",
      sel: ".page-nav",
      title: "進入版面③：影像 Demo",
      body: "延伸展示：畫面代理風險／模擬通報。不是①的 EB，決策仍以①為主。",
      say: "進入③延伸 Demo：規則到通報，不是主模型。",
    });
    steps.push({
      phase: "03",
      phaseLabel: "③Demo",
      page: "/vision",
      sel: on("/vision") ? pick("#ruleStoryPanel", "#alertCopyBox") : ".page-nav",
      title: "③一條規則→通報",
      body: "口述：人車衝突每次 +3，分數≥9→高；播到事故或按產生文案，只寫 log、非真 110。",
      action: "pulse_rule_story",
      auto: true,
    });
    steps.push({
      phase: "03",
      phaseLabel: "③Demo",
      page: "/vision",
      sel: on("/vision") ? pick("#sharedRisk", "#riskBadge", "#riskMetrics") : ".page-nav",
      title: "③風險徽章",
      body: "高亮代理風險區。強調：這是示意規則，不是①的 NB＋EB。",
      action: "pulse_risk",
      auto: true,
    });
    steps.push({
      phase: "03",
      phaseLabel: "③Demo",
      page: "/vision",
      sel: on("/vision") ? pick("#linkedBox", "#rulesBox") : ".page-nav",
      title: "③對讀①路段卡",
      body: "對讀＝目前分析範圍的①路段；示範片路口可能不同，評審問時要講清楚。",
      action: "pulse_linked",
      auto: true,
    });
    steps.push({
      phase: "03",
      phaseLabel: "③Demo",
      page: "/vision",
      sel: on("/vision") ? pick("#modeLocal", "#clipCards", "#modeYt") : ".page-nav",
      title: "③本地／YouTube",
      body: "外網不穩優先「本地模擬」；YouTube 僅示意。評審可略過上傳。",
    });
    steps.push({
      phase: "03",
      phaseLabel: "③Demo",
      page: "/vision",
      sel: ".page-nav",
      title: "三頁導覽完成",
      body: "已帶過①公式／誠實／漏網 →②Capture／車流 →③規則通報。可回①講預算，或再按完整導覽。",
      action: "pulse_nav",
      auto: true,
    });

    return steps;
  }

  function saveTourResume(index) {
    try {
      sessionStorage.setItem(TOUR_RESUME_KEY, JSON.stringify({ i: index, ts: Date.now() }));
    } catch (_) {}
  }

  function loadTourResume() {
    try {
      const raw = sessionStorage.getItem(TOUR_RESUME_KEY);
      if (!raw) return null;
      sessionStorage.removeItem(TOUR_RESUME_KEY);
      const data = JSON.parse(raw);
      if (!data || data.i == null) return null;
      if (data.ts && Date.now() - data.ts > 10 * 60 * 1000) return null;
      return data;
    } catch (_) {
      return null;
    }
  }

  function tourStepsForPage() {
    return buildFullSiteTourSteps();
  }

  function goTourPage(href, nextIndex) {
    saveTourResume(nextIndex);
    // 清掉可能擋住的確認列
    try {
      hideConfirmBar(false);
    } catch (_) {}
    location.href = resolveHref(href);
  }

  function waitForTourTarget(checkFn, { timeoutMs = 8000, intervalMs = 200 } = {}) {
    return new Promise((resolve) => {
      const t0 = Date.now();
      const tick = () => {
        try {
          if (checkFn()) {
            resolve(true);
            return;
          }
        } catch (_) {}
        if (Date.now() - t0 >= timeoutMs) {
          resolve(false);
          return;
        }
        setTimeout(tick, intervalMs);
      };
      tick();
    });
  }

  async function waitPage2TourReady() {
    if (!PAGE.startsWith("/traffic")) return true;
    if (window.__p2Ready) return true;
    const ok = await waitForTourTarget(
      () =>
        window.__p2Ready ||
        !!document.querySelector("#mapBefore .leaflet-container, #flowMaps .leaflet-container") ||
        !!document.querySelector("#residUnderTable tbody tr"),
      { timeoutMs: 10000, intervalMs: 250 }
    );
    return ok;
  }

  async function runTourAction(step) {
    if (!step || !step.action) return;
    const a = step.action;
    try {
      if (a === "flow_before" || a === "flow_after" || a === "flow_duo" || a === "click_under_row" || a === "reload_budget" || a === "pulse_cap") {
        await waitPage2TourReady();
      }
      if (a === "click_missed") {
        document.getElementById("btnMissed")?.click();
      } else if (a === "select_first_place") {
        const sel = document.getElementById("place");
        if (sel) {
          const opt = [...sel.options].find((o) => o.value);
          if (opt) {
            sel.value = opt.value;
            sel.dispatchEvent(new Event("change"));
          }
        }
        pulseSelector("#map,#detailCause,#detailImprove", 2600);
      } else if (a === "nudge_budget") {
        const bud = document.getElementById("budget");
        const demo = document.getElementById("btnDemoBudget");
        if (demo) demo.click();
        else if (bud) {
          const v = Number(bud.value) || 1000;
          bud.value = String(Math.min(10000, v + 50));
          bud.dispatchEvent(new Event("input"));
          bud.dispatchEvent(new Event("change"));
        }
        pulseSelector("#budgetTable,#budget", 2600);
      } else if (a === "ask_explain") {
        if (selectedSegmentId()) {
          await send("解釋此地");
          ensureTourButtonsVisible();
          setTimeout(() => ensureTourButtonsVisible(), 500);
        } else {
          await appendMsg("bot", "請先點地圖選地點，再按「試做這步」或主列「解釋此地」。");
          ensureTourButtonsVisible();
        }
      } else if (a === "open_algo_eb" || a === "open_algo") {
        await applyOneAction({ type: "open_algo", mark: "eb", ms: 4200 }, [], 0);
        pulseSelector('.side-algo,[data-agent="eb"]', 2800);
      } else if (a === "open_honesty") {
        await applyOneAction({ type: "open_honesty", ms: 4200 }, [], 0);
        pulseSelector("#honestyCard", 2800);
      } else if (a === "reload_budget") {
        document.getElementById("btnReload")?.click();
        pulseSelector("#buildPlaces,#sideSelectedTags,#tier", 2600);
      } else if (a === "flow_before" || a === "flow_after" || a === "flow_duo") {
        const view = a === "flow_before" ? "before" : a === "flow_after" ? "after" : "duo";
        const fv = document.getElementById("flowView");
        if (fv) {
          fv.value = view;
          fv.dispatchEvent(new Event("change"));
        }
        const radio = document.querySelector(`#flowViewRadios input[value="${view}"]`);
        if (radio) {
          radio.checked = true;
          radio.dispatchEvent(new Event("change"));
        }
        pulseSelector("#flowMaps,#flowViewRadios", 2600);
      } else if (a === "click_under_row") {
        const row = document.querySelector("#residUnderTable tbody tr.resid-under-row, #residUnderTable tbody tr");
        if (row) row.click();
        pulseSelector("#residUnderTable,#map114,#mapPred", 2600);
      } else if (a === "pulse_agent") {
        pulseSelector("#agentPanel,#agentQuick", 2800);
      } else if (a === "pulse_risk") {
        pulseSelector("#sharedRisk,#riskBadge,#riskMetrics", 2800);
      } else if (a === "pulse_linked") {
        pulseSelector("#linkedBox,#rulesBox", 2800);
      } else if (a === "pulse_cap") {
        pulseSelector("#capMetrics,#mapCaptureChip,#budgetSense", 3000);
      } else if (a === "pulse_rule_story") {
        pulseSelector("#ruleStoryPanel,#alertCopyBox", 3000);
        if (typeof window.refreshAlertCopyStory === "function") window.refreshAlertCopyStory();
      } else if (a === "pulse_nav") {
        pulseSelector(".page-nav", 2800);
      } else if (a === "goto_traffic") {
        goTourPage("/traffic", tourState.i + 1);
      } else if (a === "goto_vision") {
        goTourPage("/vision", tourState.i + 1);
      } else if (a === "goto_home") {
        goTourPage("/", tourState.i + 1);
      }
    } catch (e) {
      console.warn("tour action", e);
    }
  }

  let tourState = { i: 0, steps: [], active: false };

  function endSiteTour(markSeen) {
    const overlay = document.getElementById("siteTourOverlay");
    if (overlay) {
      if (overlay._tourResize) {
        try {
          window.removeEventListener("resize", overlay._tourResize);
        } catch (_) {}
      }
      overlay.remove();
    }
    document.querySelectorAll(".tour-spotlight").forEach((n) => n.classList.remove("tour-spotlight"));
    tourState = { i: 0, steps: [], active: false };
    if (markSeen) {
      try {
        localStorage.setItem(`tour_seen_${PAGE.split("?")[0] || "/"}`, "1");
      } catch (_) {}
    }
  }

  function ensureTourButtonsVisible() {
    const overlay = document.getElementById("siteTourOverlay");
    if (!overlay) return;
    const card = overlay.querySelector(".site-tour-card");
    const nextBtn = overlay.querySelector("#tourNext");
    const prevBtn = overlay.querySelector("#tourPrev");
    const skipBtn = overlay.querySelector("#tourSkip");
    const tryBtn = overlay.querySelector("#tourTry");
    const actions = overlay.querySelector(".site-tour-actions");
    [nextBtn, prevBtn, skipBtn, actions].forEach((n) => {
      if (!n) return;
      n.hidden = false;
      n.style.display = "";
      n.style.visibility = "visible";
      n.style.opacity = "1";
    });
    if (nextBtn) {
      nextBtn.disabled = false;
      nextBtn.textContent = "下一步";
    }
    if (!card) return;
    // 整張卡片（含按鈕列）必須留在視窗內
    const pad = 12;
    const rect = card.getBoundingClientRect();
    let top = parseFloat(card.style.top) || rect.top;
    let left = parseFloat(card.style.left) || rect.left;
    if (card.style.transform && card.style.transform.includes("translate")) {
      // 置中模式改為明確座標，避免之後算錯
      left = Math.max(pad, (window.innerWidth - rect.width) / 2);
      card.style.transform = "";
    }
    const h = rect.height || card.offsetHeight || 220;
    const w = rect.width || card.offsetWidth || 360;
    if (top + h > window.innerHeight - pad) top = Math.max(pad, window.innerHeight - h - pad);
    if (top < pad) top = pad;
    if (left + w > window.innerWidth - pad) left = Math.max(pad, window.innerWidth - w - pad);
    if (left < pad) left = pad;
    card.style.top = `${Math.round(top)}px`;
    card.style.left = `${Math.round(left)}px`;
    if (tryBtn && tourState.steps[tourState.i]) {
      tryBtn.hidden = !tourState.steps[tourState.i].action;
    }
  }

  function paintTourStep() {
    const steps = tourState.steps;
    const i = tourState.i;
    const overlay = document.getElementById("siteTourOverlay");
    if (!overlay || !steps.length) return;
    document.querySelectorAll(".tour-spotlight").forEach((n) => n.classList.remove("tour-spotlight"));
    const step = steps[i];
    const target = document.querySelector(step.sel);
    const card = overlay.querySelector(".site-tour-card");
    const title = overlay.querySelector(".site-tour-title");
    const body = overlay.querySelector(".site-tour-body");
    const prog = overlay.querySelector(".site-tour-progress");
    const phaseEl = overlay.querySelector(".site-tour-phase");
    const tryBtn = overlay.querySelector("#tourTry");
    const phase = step.phase || "";
    const phaseLabel = step.phaseLabel || "";
    if (phaseEl) {
      phaseEl.textContent = phase ? `${phase} ${phaseLabel}` : "";
      phaseEl.dataset.phase = phase || "";
      phaseEl.hidden = !phase;
    }
    if (title) title.textContent = step.title;
    if (body) body.textContent = step.body;
    if (step.say && step._said !== i) {
      step._said = i;
      appendMsg("bot", step.say).catch(() => {});
    }
    if (prog) {
      const same = steps.filter((s) => s.phase === phase);
      const idxInPhase = same.findIndex((s) => s === step) + 1;
      prog.textContent = phase
        ? `總進度 ${i + 1}/${steps.length}｜本段 ${idxInPhase}/${same.length}`
        : `${i + 1} / ${steps.length}`;
    }
    if (tryBtn) {
      tryBtn.hidden = !step.action;
      tryBtn.disabled = false;
    }
    if (card) {
      card.dataset.phase = phase || "";
      card.style.transform = "";
    }
    if (target) {
      target.classList.add("tour-spotlight");
      try {
        target.scrollIntoView({ behavior: "smooth", block: "nearest", inline: "nearest" });
      } catch (_) {}
      const r = target.getBoundingClientRect();
      if (card) {
        // 先放在目標下方；若會裁切按鈕，稍後 ensureTourButtonsVisible 會上移
        let top = r.bottom + 12;
        let left = r.left;
        if (top > window.innerHeight * 0.55) {
          // 目標偏下時改放上方，避免「下一步」出界
          top = Math.max(12, r.top - 12 - 200);
        }
        card.style.top = `${top}px`;
        card.style.left = `${left}px`;
      }
    } else if (card) {
      card.style.top = "72px";
      card.style.left = `${Math.max(12, (window.innerWidth - 360) / 2)}px`;
      card.style.transform = "";
    }
    ensureTourButtonsVisible();
    requestAnimationFrame(() => ensureTourButtonsVisible());
    setTimeout(() => ensureTourButtonsVisible(), 320);
    // Demo 步驟自動互動一次（結束後再把導覽卡拉回可視區）
    if (step.action && step.auto && step._ran !== i) {
      step._ran = i;
      setTimeout(() => {
        runTourAction(step)
          .catch(() => {})
          .finally(() => {
            ensureTourButtonsVisible();
            setTimeout(() => ensureTourButtonsVisible(), 400);
          });
      }, 380);
    }
  }

  function startSiteTour({ force, resumeIndex } = {}) {
    const steps = tourStepsForPage();
    if (!steps.length) {
      appendMsg("bot", "這一頁暫時找不到可導覽的區塊，請稍後再試或直接問我「本頁在做什麼」。", {
        typewriter: true,
      });
      return;
    }
    endSiteTour(false);
    let startI = Number.isFinite(resumeIndex) ? Math.max(0, Math.min(steps.length - 1, resumeIndex)) : 0;
    // 若目前頁與步驟目標頁不符，先跳到正確頁再續導覽
    const needPage = normTourPage(steps[startI].page);
    if (needPage !== currentTourPage()) {
      saveTourResume(startI);
      location.href = resolveHref(
        needPage === "/traffic" ? "/traffic" : needPage === "/vision" ? "/vision" : "/"
      );
      return;
    }
    tourState = { i: startI, steps, active: true, full: true };
    const overlay = el(`
      <div class="site-tour-overlay" id="siteTourOverlay" role="dialog" aria-modal="true" aria-label="網站使用導覽">
        <div class="site-tour-card">
          <div class="site-tour-top">
            <span class="site-tour-phase" hidden></span>
            <div class="site-tour-progress"></div>
          </div>
          <strong class="site-tour-title"></strong>
          <p class="site-tour-body"></p>
          <div class="site-tour-actions">
            <button type="button" class="btn ghost" id="tourSkip">結束</button>
            <button type="button" class="btn ghost" id="tourPrev">上一步</button>
            <button type="button" class="btn secondary" id="tourTry" hidden>試做這步</button>
            <button type="button" class="btn" id="tourNext">下一步</button>
          </div>
        </div>
      </div>`);
    document.body.appendChild(overlay);
    document.getElementById("tourSkip")?.addEventListener("click", () => endSiteTour(true));
    document.getElementById("tourPrev")?.addEventListener("click", () => {
      if (tourState.i > 0) {
        tourState.i -= 1;
        paintTourStep();
      }
    });
    document.getElementById("tourTry")?.addEventListener("click", () => {
      const step = tourState.steps[tourState.i];
      runTourAction(step)
        .catch(console.error)
        .finally(() => {
          ensureTourButtonsVisible();
          setTimeout(() => ensureTourButtonsVisible(), 450);
        });
    });
    document.getElementById("tourNext")?.addEventListener("click", () => {
      ensureTourButtonsVisible();
      if (tourState.i >= tourState.steps.length - 1) {
        endSiteTour(true);
        appendMsg(
          "bot",
          "完整導覽結束：已帶過①重點→②呈現→③Demo 三頁。可回①繼續講預算，或再按「完整導覽」。",
          { typewriter: true }
        );
        return;
      }
      const cur = tourState.steps[tourState.i];
      // 橋接步驟：先執行換頁
      if (cur && (cur.action === "goto_traffic" || cur.action === "goto_vision" || cur.action === "goto_home")) {
        runTourAction(cur).catch(console.error);
        return;
      }
      const nextI = tourState.i + 1;
      const next = tourState.steps[nextI];
      if (next && normTourPage(next.page) !== currentTourPage()) {
        const href =
          normTourPage(next.page) === "/traffic"
            ? "/traffic"
            : normTourPage(next.page) === "/vision"
              ? "/vision"
              : "/";
        goTourPage(href, nextI);
        return;
      }
      tourState.i = nextI;
      paintTourStep();
    });
    // 視窗尺寸變化時也把按鈕留在畫面內
    const onResize = () => {
      if (tourState.active) ensureTourButtonsVisible();
    };
    window.addEventListener("resize", onResize);
    overlay._tourResize = onResize;
    paintTourStep();
    ensureTourButtonsVisible();
    if (force) {
      try {
        localStorage.removeItem(`tour_seen_${PAGE.split("?")[0] || "/"}`);
      } catch (_) {}
    }
  }

  async function refreshLlmStatus() {
    try {
      const data = await api("/api/agent/status");
      if (data.ok) {
        lastModeLabel = `LLM 就緒｜${data.model || ""}`;
        setModeBadge(true, lastModeLabel);
      } else {
        lastModeLabel = "規則引擎模式";
        setModeBadge(false, lastModeLabel);
      }
      syncStatusLine(lastModeLabel);
    } catch (_) {
      lastModeLabel = "規則引擎模式";
      setModeBadge(false, lastModeLabel);
      syncStatusLine(lastModeLabel);
    }
  }

  function findAnchor() {
    const sidePlace = document.getElementById("sidePlace");
    if (sidePlace) return sidePlace;
    const place = document.getElementById("place");
    if (place) {
      return place.closest(".side-section") || place.closest("label.field") || place.parentElement;
    }
    const btn = document.getElementById("btnReload");
    if (btn) return btn;
    return document.querySelector(".sidebar .page-nav");
  }

  function ensurePlaceOnTraffic() {
    // traffic.html 已內建 #place；僅補搜尋框
    if (!document.getElementById("place")) {
      const host = document.getElementById("sideControls") || document.getElementById("btnReload");
      if (!host) return;
      const wrap = el(`
        <section class="side-section" id="sidePlace">
          <label class="field">關注地點
            <select id="place"><option value="">（從地圖或建設清單點選帶入）</option></select>
          </label>
        </section>`);
      host.insertAdjacentElement("afterend", wrap);
    }
  }

  function wireBuildSearch() {
    const search = document.getElementById("buildSearch");
    const sel = document.getElementById("buildPlaces");
    if (!search || !sel || search.dataset.wired) return;
    search.dataset.wired = "1";
    search.addEventListener("input", () => {
      const q = search.value.trim().toLowerCase();
      [...sel.options].forEach((o) => {
        const hit = !q || String(o.textContent || "").toLowerCase().includes(q) || String(o.value).toLowerCase().includes(q);
        o.hidden = !hit;
      });
    });
  }

  function pageKind() {
    const p = (PAGE.split("?")[0] || "/").replace(/\/+$/, "") || "/";
    if (p.startsWith("/traffic")) return 2;
    if (p.startsWith("/vision")) return 3;
    return 1;
  }

  function quickButtonsForPage() {
    const k = pageKind();
    if (k === 2) {
      return {
        primary: [
          { q: "解釋Capture", label: "解釋Capture" },
          { q: "開始導覽", label: "導覽" },
          { q: "解釋此地", label: "解釋此地" },
          { q: "本頁在做什麼", label: "本頁" },
        ],
        more: [
          { q: "完整導覽", label: "完整導覽" },
          { q: "施工前假車流", label: "施工前車流" },
          { q: "施工後假車流", label: "施工後車流" },
          { q: "加入建設", label: "加入建設" },
          { q: "建議改善", label: "建議改善" },
          { q: "公式解釋", label: "公式" },
          { q: "常見問題", label: "常見問題" },
        ],
      };
    }
    if (k === 3) {
      return {
        primary: [
          { q: "規則到通報文案", label: "規則→通報" },
          { q: "開始導覽", label: "導覽" },
          { q: "本頁在做什麼", label: "本頁" },
          { q: "切到①", label: "回①" },
        ],
        more: [
          { q: "完整導覽", label: "完整導覽" },
          { q: "常見問題", label: "常見問題" },
          { q: "公式解釋", label: "公式" },
          { q: "決策原型限制", label: "限制" },
          { q: "切到②", label: "去②" },
        ],
      };
    }
    return {
      primary: [
        { q: "公式解釋", label: "公式" },
        { q: "完整導覽", label: "完整導覽" },
        { q: "解釋Capture", label: "解釋Capture" },
        { q: "決策原型限制", label: "限制" },
      ],
      more: [
        { q: "定位漏網", label: "定位漏網" },
        { q: "示範預算5000萬", label: "示範預算" },
        { q: "解釋此地", label: "解釋此地" },
        { q: "建議改善", label: "建議改善" },
        { q: "開始導覽", label: "本頁導覽" },
        { q: "第二示範臺北中山", label: "第二示範" },
        { q: "常見問題", label: "常見問題" },
        { q: "匯入資料", label: "匯入" },
        { q: "本頁在做什麼", label: "本頁" },
      ],
    };
  }

  function ensureCityBlock() {
    if (document.getElementById("citySelect")) return;
    const block = el(`
      <div class="city-block" id="cityBlock">
        <label class="field">分析縣市（同時限一市）
          <select id="citySelect"></select>
        </label>
        <p class="muted" id="cityHint"></p>
        <div id="districtWrap" style="display:none">
          <label class="field">行政區
            <select id="districtSelect"></select>
          </label>
        </div>
        <div class="project-block" id="projectBlock">
          <label class="field"><span>專案資料夾<span class="muted" style="font-weight:500">（空白＝不使用）</span></span>
            <select id="projectSelect" title="空白＝不使用專案；選專案會同步上方縣市／行政區">
              <option value="none">（空白）</option>
            </select>
          </label>
          <div class="project-actions">
            <button type="button" class="btn ghost" id="btnNewProject">新建</button>
            <button type="button" class="btn ghost" id="btnDelProject">整包刪</button>
          </div>
          <p class="muted" id="projectHint"></p>
          <div class="import-row">
            <select id="importKind" title="匯入類型與寫入方式">
              <option value="accidents">事故／最新事件（追加）</option>
              <option value="accidents|replace">事故（覆蓋既有）</option>
              <option value="construction">施工／建設（追加）</option>
              <option value="construction|replace">施工（覆蓋既有）</option>
              <option value="accidents|events">最新事件點（追加到事故）</option>
              <option value="construction|works">建設改善點（追加到施工）</option>
            </select>
            <input type="file" id="importFile" accept=".csv,.xlsx,.xls" />
            <button type="button" class="btn" id="btnImport">匯入</button>
          </div>
          <div class="muted" id="importSummary" style="margin:0.25rem 0;font-size:0.78rem"></div>
          <div class="run-row">
            <span class="muted" style="font-size:0.78rem">訓練 110–113 年，114 年只當答案</span>
            <button type="button" class="btn" id="btnCityRun">開始計算</button>
          </div>
          <details class="muted" style="font-size:0.78rem"><summary>有匯入自己的事故時：選年份</summary>
          <div class="run-row">
            <label><input type="checkbox" id="ty112" checked />112</label>
            <label><input type="checkbox" id="ty113" checked />113</label>
            <label><input type="checkbox" id="ty114" title="114 常作回測答案年；勾選也會自動自 y_train 剔除" />114</label>
            <label>預測
              <select id="predictYear"><option value="115" selected>115</option><option value="114">114</option></select>
            </label>
          </div>
          <p style="margin:0.15rem 0">匯入的事故通常只有部分年份，會改用舊版算法。</p>
          </details>
          <div class="job-progress"><div id="jobBar"></div></div>
          <p class="muted" id="jobLabel" style="margin:0.15rem 0;font-size:0.75rem">計算進度</p>
        </div>
      </div>`);
    const controls = document.getElementById("sideControls");
    if (controls) {
      controls.insertAdjacentElement("afterbegin", block);
      return;
    }
    const nav = document.querySelector(".sidebar .page-nav");
    if (!nav) return;
    const sep = nav.nextElementSibling;
    if (sep && sep.classList.contains("sep")) {
      sep.insertAdjacentElement("afterend", block);
    } else {
      nav.insertAdjacentElement("afterend", block);
    }
  }

  function isPage1() {
    const p = (PAGE.split("?")[0] || "/").replace(/\/+$/, "") || "/";
    return p === "/" || p === "/index" || p.endsWith("/index.html");
  }

  document.addEventListener("DOMContentLoaded", () => {
    lockShellLayout();
    // 分析縣市／專案匯入控制列：只在 ① 頁左側 sidebar
    if (isPage1()) {
      ensureCityBlock();
      initCitySelect();
      initProjectBlock().catch(console.error);
    }
    if (PAGE.startsWith("/traffic")) ensurePlaceOnTraffic();
    wireBuildSearch();
    const anchor = findAnchor();
    mountPanel(anchor);
    lockShellLayout();
    // 跨頁動作佇列（例如先切②再對焦路段）
    setTimeout(() => {
      const pending = loadPendingActions();
      if (pending.length) applyActions(pending, { skipConfirm: true }).catch(console.error);
    }, 700);
    // 完整導覽跨頁接續（①→②→③）；②等地圖／表就緒再續，避免空圖 spotlight
    setTimeout(async () => {
      const resume = loadTourResume();
      if (!resume || resume.i == null) return;
      if (PAGE.startsWith("/traffic")) {
        await waitPage2TourReady();
      }
      const phaseHint = PAGE.startsWith("/traffic")
        ? "②呈現：先看 Capture 數字，再試做車流前後。"
        : PAGE.startsWith("/vision")
          ? "③Demo：規則→通報是延伸，決策仍回①。"
          : "繼續完整導覽…";
      startSiteTour({ force: true, resumeIndex: resume.i });
      appendMsg("bot", `跨頁接續｜${phaseHint}`, { typewriter: true }).catch(() => {});
    }, 900);
  });

  window.agentSend = send;
  window.agentSelectedSegmentId = selectedSegmentId;
  window.agentSyncStatus = () => syncStatusLine(lastModeLabel);
  window.agentPulseMaps = () => pulseSelector("#map,.map-box,#flowMaps,.flow-maps", 2400);
})();
