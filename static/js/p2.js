(() => {
  let mapBefore, mapAfter, mapPred, map114, meta, flowLegendB, flowLegendA;
  let selectedIds = [];
  let comparePredPts = [];
  let compareRealPts = [];
  let compareFocusId = null;
  let compareLegends = { pred: null, real: null };

  function placeScope() {
    if (!meta) return "";
    const stripNote = (s) =>
      String(s || "")
        .replace(/（[^）]*）/g, "")
        .replace(/\([^)]*\)/g, "")
        .trim();
    const city = stripNote(
      (meta.city && (meta.city.label || meta.city.id)) ||
        (meta.project && meta.project.city_label) ||
        ""
    );
    let dist = stripNote(
      meta.district || (meta.project && meta.project.district) || ""
    );
    const focus = stripNote(
      meta.focus_label || (meta.city && meta.city.focus_label) || ""
    );
    if (!dist && focus) {
      const parts = focus.split(/[／/]/).map((s) => s.trim()).filter(Boolean);
      dist = parts.length > 1 ? parts[parts.length - 1] : parts[0] || "";
      if (city && dist === city) dist = "";
    }
    // 示範預設：臺南市＋永康區
    if (!dist && city === "臺南市") dist = "永康區";
    if (city && dist) {
      if (city.includes(dist)) return city;
      if (dist.includes(city)) return dist;
      return `${city}${dist}`;
    }
    if (focus) return focus.replace(/[／/]/g, "");
    return city || dist || "";
  }

  function applyPlaceLabels() {
    const scope = placeScope() || "本區";
    const sub = document.getElementById("page2Scope");
    if (sub) sub.textContent = scope;
    const prove = document.getElementById("proveTitle");
    if (prove) prove.textContent = `${scope}回測證明｜${(meta && meta.train_label) || "112–113"} 預測 × 114 真實事故`;
    const predLab = document.getElementById("comparePredLabel");
    if (predLab) predLab.innerHTML = `<strong>左：${(meta && meta.train_label) || "112–113"} 預測</strong><span>對照 114</span>`;
    const realLab = document.getElementById("compareRealLabel");
    if (realLab) realLab.innerHTML = `<strong>右：114 真實事故</strong><span class="chip magenta">答案年</span>`;
  }

  function pct(x) {
    return `${((Number(x) || 0) * 100).toFixed(4)}%`;
  }

  function selectedParam() {
    return selectedIds.length ? selectedIds.join(",") : "";
  }

  function flowScenarioParams() {
    const timeEl = document.getElementById("flowTime");
    const weatherEl = document.getElementById("flowWeather");
    return {
      time_slot: (timeEl && timeEl.value) || "day",
      weather: (weatherEl && weatherEl.value) || "clear",
    };
  }

  function flowQs(phase) {
    const tier = document.getElementById("tier").value;
    const sel = selectedParam();
    const sc = flowScenarioParams();
    const p = new URLSearchParams({
      phase,
      tier,
      limit: 1800,
      time_slot: sc.time_slot,
      weather: sc.weather,
    });
    if (sel) p.set("selected", sel);
    return `/api/flow?${p.toString()}`;
  }

  function paintFlowScenarioHint(sc) {
    const hint = document.getElementById("flowScenarioHint");
    if (!hint) return;
    const t = (sc && sc.time_label) || "日間平峰";
    const w = (sc && sc.weather_label) || "晴";
    hint.textContent = `目前情境：${t}｜${w}｜點地圖道路即加入建設；時段／天氣僅示意，非實測。`;
  }

  function paintFlowMetrics(m) {
    const cb = m.cong_mean_before != null ? Number(m.cong_mean_before).toFixed(2) : "—";
    const ca = m.cong_mean_after != null ? Number(m.cong_mean_after).toFixed(2) : "—";
    document.getElementById("flowMetrics").innerHTML = `
      <div class="metric"><div class="k">已選建設</div><div class="v">${m.n_selected}</div></div>
      <div class="metric"><div class="k">事故點</div><div class="v">${m.n_crash_points ?? "—"}</div></div>
      <div class="metric"><div class="k">連線數</div><div class="v">${m.n_links ?? "—"}</div></div>
      <div class="metric"><div class="k">EB 前→後</div><div class="v" style="font-size:1.05rem">${m.eb_before} → ${m.eb_after}</div></div>
      <div class="metric"><div class="k">平均塞車 前→後</div><div class="v" style="font-size:1.05rem">${cb} → ${ca}</div></div>
      <div class="metric"><div class="k">CMF 模擬少件</div><div class="v">${m.delta_sim}</div></div>
      <div class="metric"><div class="k">塞車下降合計</div><div class="v">${m.cong_drop}</div></div>
      <div class="metric"><div class="k">時段</div><div class="v" style="font-size:1.05rem">${m.time_label || "—"}</div></div>
      <div class="metric"><div class="k">天氣</div><div class="v" style="font-size:1.05rem">${m.weather_label || "—"}</div></div>`;
  }

  /** 成效以純文字顯示，不用綠色 chip 堆疊 */
  function effectText(label, level) {
    if (label) return String(label);
    if (level === "effective") return "有效";
    if (level === "limited") return "有限有效";
    if (level === "weak") return "效果不明顯";
    return "";
  }

  function paintChanged(rows) {
    const tb = document.querySelector("#changedTable tbody");
    const hint = document.getElementById("changedHint");
    if (!rows || !rows.length) {
      tb.innerHTML = `<tr><td colspan="9">此檔位尚無施工模擬改動（或選點未達 recommend）</td></tr>`;
      if (hint) {
        hint.textContent = "選定建設並切到「施工後假車流」後，這裡會逐案說明是否有效。";
      }
      return;
    }
    if (hint) {
      hint.textContent = `共 ${rows.length} 處施工模擬｜判定依 EB 降幅與塞車指數（CMF 示意，非實測保證）。`;
    }
    const esc = (s) =>
      String(s == null ? "" : s)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;");
    tb.innerHTML = rows
      .map((r) => {
        const why = esc(r.effect_why || r.note || "—");
        const reason = esc(r.reasons_text || "");
        const eff = esc(effectText(r.effect_label, r.effect_level) || "—");
        return `
      <tr>
        <td>${esc(r.place)}</td>
        <td>${esc(r.treatment || "—")}</td>
        <td>${esc(r.plan || "—")}${reason ? `<div class="muted" style="margin-top:0.25rem">原因：${reason}</div>` : ""}</td>
        <td>${esc(r.cong_before)}</td>
        <td>${esc(r.cong_after)}</td>
        <td>${r.eb}</td>
        <td>${r.eb_after}<div class="muted">少 ${r.delta_eb ?? "—"}（${r.delta_eb_pct ?? "—"}%）</div></td>
        <td>${eff}</td>
        <td>${why}</td>
      </tr>`;
      })
      .join("");
  }

  function looksLikeSegmentCode(s) {
    const t = String(s || "").trim();
    if (!t) return true;
    // IX00043 / S002033 / 純代碼
    if (/^(IX|S|SEG|R)?[\d_\-]{3,}$/i.test(t)) return true;
    if (/^[A-Z]{1,3}\d{3,}$/i.test(t)) return true;
    return false;
  }

  function pickFriendlyLabel(...cands) {
    for (const c of cands) {
      const t = String(c || "").trim();
      if (!t || t === "—" || t === "-" || t === "nan") continue;
      if (looksLikeSegmentCode(t)) continue;
      // 路口_123 這類也換成可讀
      if (/^路口[_-]?\d+/i.test(t)) continue;
      // 後端已補名；舊快取若仍回「未知」則略過改找其他候選
      if (t.includes("未知名")) continue;
      return t;
    }
    return "";
  }

  /** 從建設清單／車流／回測快取找交叉口或路名 */
  function lookupPlaceName(sid) {
    const id = String(sid || "");
    if (!id) return "";
    const build = document.getElementById("buildPlaces");
    if (build) {
      const opt = [...build.options].find((o) => o.value === id);
      const t = pickFriendlyLabel(opt && opt.textContent);
      if (t) return t;
    }
    const packs = [cachedFlowBefore, cachedFlowAfter];
    for (const pack of packs) {
      const hit = (pack && pack.points || []).find((p) => p && String(p.segment_id) === id);
      const t = pickFriendlyLabel(hit && (hit.name || hit.place || hit.junction_name));
      if (t) return t;
    }
    const pred = (typeof comparePredPts !== "undefined" ? comparePredPts : []).find(
      (p) => p && String(p.segment_id) === id
    );
    const real = (typeof compareRealPts !== "undefined" ? compareRealPts : []).find(
      (p) => p && String(p.segment_id) === id
    );
    return pickFriendlyLabel(
      pred && (pred.name || pred.place),
      real && (real.name || real.place),
      lastRoadPoint && String(lastRoadPoint.segment_id) === id && (lastRoadPoint.name || lastRoadPoint.place)
    );
  }

  function ensurePlaceOption(sid, name) {
    const sel = document.getElementById("buildPlaces");
    if (!sel || !sid) return null;
    let opt = [...sel.options].find((o) => o.value === String(sid));
    const label = pickFriendlyLabel(name, lookupPlaceName(sid)) || "（交叉路口／路段）";
    if (!opt) {
      opt = document.createElement("option");
      opt.value = String(sid);
      opt.textContent = label;
      sel.appendChild(opt);
    } else if (pickFriendlyLabel(opt.textContent) !== label && !looksLikeSegmentCode(label)) {
      opt.textContent = label;
    }
    return opt;
  }

  /** 把剛點的路寫入側欄「關注地點（給助手）」——只顯示路名／交叉口名 */
  function syncAgentPlace(sid, name) {
    if (!sid) return;
    const place = document.getElementById("place");
    if (!place) return;
    const id = String(sid);
    let label = pickFriendlyLabel(name, lookupPlaceName(id));
    if (!label) label = "（交叉路口／路段）";
    let opt = [...place.options].find((o) => o.value === id);
    if (!opt) {
      opt = new Option(label, id);
      place.appendChild(opt);
    } else {
      opt.textContent = label;
    }
    place.value = id;
    place.dispatchEvent(new Event("change"));
    const st = document.getElementById("agentStatus");
    if (st) st.textContent = `目前：${label}`;
    // 若當下只拿到代碼，非同步向 API 補交叉口名
    if (looksLikeSegmentCode(name) || !pickFriendlyLabel(name, lookupPlaceName(id))) {
      api(`/api/segment/${encodeURIComponent(id)}`)
        .then((data) => {
          const nice = pickFriendlyLabel(
            data && (data.name || data.place || data.junction_name || (data.segment && data.segment.name))
          );
          if (!nice) return;
          const o = [...place.options].find((x) => x.value === id);
          if (o) o.textContent = nice;
          if (place.value === id) {
            const st2 = document.getElementById("agentStatus");
            if (st2) st2.textContent = `目前：${nice}`;
          }
          const bopt = [...(document.getElementById("buildPlaces")?.options || [])].find(
            (x) => x.value === id
          );
          if (bopt && looksLikeSegmentCode(bopt.textContent)) bopt.textContent = nice;
        })
        .catch(() => {});
    }
  }

  function setConstructionSelected(sid, on, name) {
    const sel = document.getElementById("buildPlaces");
    const listScroll = sel ? sel.scrollTop : 0;
    const opt = ensurePlaceOption(sid, name);
    if (!opt) return;
    opt.selected = !!on;
    readSelected();
    // 點清單／地圖時同步給助手關注地點
    if (on) syncAgentPlace(sid, name || opt.textContent);
    // 地圖點選加入時也不要捲動建設清單
    if (sel) {
      try { sel.scrollTop = listScroll; } catch (_) {}
      requestAnimationFrame(() => {
        try { sel.scrollTop = listScroll; } catch (_) {}
      });
    }
  }

  let flowRefreshTimer = null;
  let flowRefreshing = false;
  let lastRoadPoint = null;
  let keepRoadCard = false;
  let cachedFlowBefore = null;
  let cachedFlowAfter = null;

  function flowSizeMode() {
    // 前後並陳用小圖規格（點徑／圖例）
    const v = document.getElementById("flowView")?.value;
    return v === "duo" ? "small" : "flow";
  }

  function syncFlowLegendsSize() {
    const duo = activeFlowPhase() === "duo";
    const sizeBase = duo ? "small" : "flow";
    // 施工前／後圖例分開
    [
      [mapBefore, "before"],
      [mapAfter, "after"],
    ].forEach(([map, phase]) => {
      if (!map) return;
      const html = flowLegendHtml({ sizeMode: sizeBase, phase });
      try {
        map.getContainer()
          .querySelectorAll(".flow-legend-wrap")
          .forEach((wrap) => {
            wrap.innerHTML = html;
            wrap.style.background = "transparent";
          });
      } catch (_) {}
    });
  }

  function attachFlowLegend(map, sizeOpt) {
    const ctrl = L.control({ position: "bottomleft" });
    ctrl.onAdd = () => {
      const d = L.DomUtil.create("div", "flow-legend-wrap leaflet-control");
      d.style.background = "transparent";
      d.style.border = "none";
      d.style.boxShadow = "none";
      d.style.padding = "0";
      d.innerHTML = flowLegendHtml(sizeOpt);
      return d;
    };
    ctrl.addTo(map);
    return ctrl;
  }

  function scheduleRefreshFlow(opts) {
    const o = opts || {};
    if (o.keepCard) keepRoadCard = true;
    if (flowRefreshTimer) clearTimeout(flowRefreshTimer);
    flowRefreshTimer = setTimeout(() => {
      flowRefreshTimer = null;
      if (flowRefreshing) {
        scheduleRefreshFlow({ keepCard: keepRoadCard });
        return;
      }
      flowRefreshing = true;
      refreshFlow()
        .catch((err) => console.error(err))
        .finally(() => {
          flowRefreshing = false;
        });
    }, o.delay != null ? o.delay : 280);
  }

  /** 切視圖時依同一路口重填對應資訊欄（並陳＝左右各一欄） */
  function syncRoadCardToActivePhase() {
    if (!lastRoadPoint || !lastRoadPoint.segment_id) return;
    paintRoadCardsForSid(String(lastRoadPoint.segment_id), {
      pan: false,
      skipNudge: true,
    });
  }

  function findFlowPoint(pack, sid) {
    if (!pack || !sid) return null;
    return (pack.points || []).find((x) => x && String(x.segment_id) === String(sid)) || null;
  }

  function softPaintSelection(sid, on) {
    const id = String(sid);
    [mapBefore, mapAfter].forEach((map) => {
      if (!map || !map._ykLayers) return;
      map._ykLayers.forEach((layer) => {
        if (!layer || String(layer._ykSid) !== id) return;
        if (typeof layer.setStyle !== "function") return;
        try {
          if (on) {
            layer.setStyle({ color: "#111", fillColor: "#2ca02c", weight: 3, fillOpacity: 0.95 });
          } else {
            // 取消時等 refresh 還原壅塞色；先略降強調
            layer.setStyle({ weight: 2, fillOpacity: 0.85 });
          }
        } catch (_) {}
      });
    });
  }

  function removeConstruction(sid, opts) {
    setConstructionSelected(sid, false);
    softPaintSelection(sid, false);
    scheduleRefreshFlow({ keepCard: true, delay: (opts && opts.delay) || 280 });
  }

  function addConstruction(sid, name, opts) {
    if (!sid) return;
    if (selectedIds.map(String).includes(String(sid))) return;
    setConstructionSelected(sid, true, name);
    softPaintSelection(sid, true);
    scheduleRefreshFlow({ keepCard: true, delay: (opts && opts.delay) || 280 });
  }

  function causeLines(p) {
    const imp = p.improve || {};
    const items = [];
    if (Array.isArray(imp.causes) && imp.causes.length) {
      imp.causes.forEach((c) => {
        if (typeof c === "string") items.push(c);
        else if (c && (c.label || c.text)) {
          const pct = c.pct != null ? `（約 ${c.pct}%）` : "";
          items.push(`${c.label || c.text}${pct}`);
        }
      });
    }
    if (!items.length && Array.isArray(p.reasons) && p.reasons.length) {
      p.reasons.forEach((c) => {
        if (typeof c === "string") items.push(c);
        else if (c && c.label) items.push(`${c.label}${c.pct != null ? `（約 ${c.pct}%）` : ""}`);
      });
    }
    if (!items.length && p.reasons_text) items.push(String(p.reasons_text));
    return items;
  }

  function activeFlowPhase() {
    const v = document.getElementById("flowView")?.value || "before";
    if (v === "after") return "after";
    if (v === "duo") return "duo";
    return "before";
  }

  /** 建議改動（施工前用）：只給工法／計畫，不含模擬成效 */
  function suggestSummary(p, isSel) {
    const plan = p.action_plan || (p.improve && (p.improve.plan || p.improve.scheme)) || "";
    const treat = p.treatment_short || (p.improve && p.improve.short) || "";
    const afterHint =
      activeFlowPhase() === "duo"
        ? "右側資訊欄會顯示施工模擬與是否有效。"
        : "切到「施工後假車流」可看模擬與是否有效。";
    if (isSel) {
      return {
        title: "已列入建設選集",
        note: treat
          ? `預計採「${treat}」${plan ? "：" + plan : ""}。${afterHint}`
          : plan || `已列入建設選集。${afterHint}`,
        treat,
        plan,
      };
    }
    return {
      title: "建議改動",
      note: treat
        ? `可採「${treat}」${plan ? "：" + plan : ""}（點一下可加入建設選集）`
        : plan || "點一下可加入建設選集。",
      treat,
      plan,
    };
  }

  /** 施工模擬（施工後用） */
  function simSummary(p, isSel) {
    const plan = p.action_plan || (p.improve && (p.improve.plan || p.improve.scheme)) || "";
    const treat = p.treatment_short || (p.improve && p.improve.short) || "";
    const effectLabel = p.effect_label || "";
    const effectWhy = p.effect_why || "";
    const effectLevel = p.effect_level || "";
    const changeNote = String(p.change_note || "").trim();
    if (p.changed || changeNote || effectWhy) {
      return {
        title: "施工模擬",
        detail: changeNote || effectWhy,
        treat,
        plan,
        effectLabel,
        effectLevel,
        effectWhy,
      };
    }
    if (isSel) {
      return {
        title: "已列入建設（等待 CMF 模擬）",
        detail: treat
          ? `預計採「${treat}」${plan ? "：" + plan : ""}`
          : plan || "已列入建設選集，模擬結果產生中或尚無改動。",
        treat,
        plan,
        effectLabel: "",
        effectLevel: "",
        effectWhy: "",
      };
    }
    return {
      title: "尚未納入本次施工",
      detail: "點一下地圖可加入建設選集，再看施工模擬與是否有效。",
      treat,
      plan,
      effectLabel: "",
      effectLevel: "",
      effectWhy: "",
    };
  }

  function escHtml(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function showRoadOverlay(card, on) {
    if (!card) return;
    if (on) {
      card.hidden = false;
      card.style.display = "";
      card.classList.remove("muted");
    } else {
      card.hidden = true;
      card.style.display = "none";
      card.innerHTML = "";
      delete card.dataset.sid;
      delete card.dataset.phase;
    }
  }

  /** 圖上浮層：各項重點摘要（對應下方完整內容）；詳情在 #flowSiteDetail */
  function renderRoadCardInto(card, p, phase, isSel) {
    if (!card || !p) return;
    const esc = escHtml;
    const kind = p.unit_type === "intersection" ? "交叉路口" : "路段";
    const causes = causeLines(p);
    const causeOne = causes[0] ? String(causes[0]).slice(0, 28) + (String(causes[0]).length > 28 ? "…" : "") : "—";
    showRoadOverlay(card, true);
    card.dataset.sid = String(p.segment_id || "");
    card.dataset.phase = phase;

    if (phase === "before") {
      const sg = suggestSummary(p, isSel);
      const treat = sg.treat || "待選建設";
      card.innerHTML = `
        <p><b>${esc(p.name)}</b>（${kind}）${isSel ? ' <span class="chip">已選</span>' : ""}</p>
        <ul class="road-sum">
          <li><b>塞車</b> ${esc(p.cong_label || "—")}｜流量 ${p.q ?? "—"}｜r ${p.r ?? "—"}</li>
          <li><b>原因</b> ${esc(causeOne)}</li>
          <li><b>建議</b> ${esc(String(treat).slice(0, 32))}${String(treat).length > 32 ? "…" : ""}</li>
        </ul>
        <p class="muted">完整內容 ↓</p>`;
      return;
    }

    const sm = simSummary(p, isSel);
    const et = effectText(sm.effectLabel, sm.effectLevel) || "待模擬";
    const treat = sm.treat || "—";
    card.innerHTML = `
      <p><b>${esc(p.name)}</b>（${kind}）${isSel ? ' <span class="chip green">已選</span>' : ""}</p>
      <ul class="road-sum">
        <li><b>塞車</b> ${esc(p.cong_label || "—")}｜EB ${p.eb ?? "—"}→${p.eb_after ?? "—"}</li>
        <li><b>工法</b> ${esc(String(treat).slice(0, 32))}${String(treat).length > 32 ? "…" : ""}</li>
        <li><b>成效</b> ${esc(String(et).slice(0, 28))}${String(et).length > 28 ? "…" : ""}</li>
      </ul>
      <p class="muted">完整內容 ↓</p>`;
  }

  /** 地圖下方完整說明：施工建議、塞車、改動與是否有效 */
  function paintFlowSiteDetail(sid, opts) {
    const box = document.getElementById("flowSiteDetail");
    const hint = document.getElementById("flowSiteHint");
    if (!box) return;
    if (!sid) {
      box.classList.add("muted");
      box.innerHTML = "尚未選取地點。";
      return;
    }
    const o = opts || {};
    const isSel = selectedIds.map(String).includes(String(sid)) || !!o.selected;
    const beforeHit = findFlowPoint(cachedFlowBefore, sid);
    const afterHit = findFlowPoint(cachedFlowAfter, sid);
    const p = afterHit || beforeHit || lastRoadPoint;
    if (!p) {
      box.classList.add("muted");
      box.innerHTML = "尚無此點的假車流資料。";
      return;
    }
    const esc = escHtml;
    const kind = p.unit_type === "intersection" ? "交叉路口" : "路段";
    const causes = causeLines(beforeHit || p);
    const causeHtml = causes.length
      ? `<ul style="margin:0.35rem 0 0.55rem;padding-left:1.15rem">${causes.map((c) => `<li>${esc(c)}</li>`).join("")}</ul>`
      : `<p class="muted">尚無事故類型／原因摘要</p>`;
    const sg = suggestSummary(beforeHit || p, isSel);
    const sm = simSummary(afterHit || p, isSel);
    const et = effectText(sm.effectLabel, sm.effectLevel);
    const congB = (beforeHit && beforeHit.cong_label) || p.cong_label || "—";
    const congA = (afterHit && afterHit.cong_label) || "—";
    const qB = (beforeHit && beforeHit.q) ?? p.q ?? "—";
    const qA = (afterHit && afterHit.q) ?? "—";
    const steps = ((beforeHit || p).improve && (beforeHit || p).improve.steps) || [];
    const stepsHtml = steps.length
      ? `<ol class="scheme-steps">${steps.map((s) => `<li>${esc(s)}</li>`).join("")}</ol>`
      : "";
    box.classList.remove("muted");
    box.innerHTML = `
      <p><b>${esc(p.name)}</b>（${kind}）${isSel ? ' <span class="chip">已列入建設選集</span>' : ' <span class="chip">點地圖可加入／取消建設</span>'}</p>
      <div class="metric-row" style="margin:0.45rem 0">
        <div class="metric"><div class="k">塞車（前）</div><div class="v" style="font-size:1.05rem">${esc(congB)}</div></div>
        <div class="metric"><div class="k">塞車（後）</div><div class="v" style="font-size:1.05rem">${esc(congA)}</div></div>
        <div class="metric"><div class="k">流量 前／後</div><div class="v" style="font-size:1.05rem">${qB}／${qA}</div></div>
        <div class="metric"><div class="k">EB 前→後</div><div class="v" style="font-size:1.05rem">${p.eb ?? "—"}→${(afterHit && afterHit.eb_after) ?? p.eb_after ?? "—"}</div></div>
        <div class="metric"><div class="k">風險 r</div><div class="v" style="font-size:1.05rem">${p.r ?? "—"}</div></div>
        <div class="metric"><div class="k">訓練／114</div><div class="v" style="font-size:1.05rem">${p.y_112 ?? "—"}／${p.y_113 ?? "—"}｜${p.y_114 ?? 0}</div></div>
      </div>
      <p><b>事故類型／原因</b></p>
      ${causeHtml}
      <p><b>建議改動</b>｜${esc(sg.title)}</p>
      <p>${esc(sg.note)}</p>
      ${sg.treat ? `<p><b>工法</b>：${esc(sg.treat)}</p>` : ""}
      ${sg.plan ? `<p><b>計畫</b>：${esc(sg.plan)}</p>` : ""}
      ${stepsHtml}
      <p style="margin-top:0.65rem"><b>施工模擬／塞車現象</b>｜${esc(sm.title)}</p>
      <p>${esc(sm.detail || sm.effectWhy || "納入建設並切到「施工後」後，這裡會顯示 CMF 紓解與塞車變化。")}</p>
      ${et ? `<p><b>是否有效</b> ${esc(et)}</p>` : ""}
      ${sm.effectWhy && sm.effectWhy !== sm.detail ? `<p>${esc(sm.effectWhy)}</p>` : ""}
      <p class="muted" style="margin-top:0.45rem">CMF／假車流為示意，非實測保證；完整打包清單見下方「本次施工模擬・改動摘要」。</p>`;
    if (hint) {
      hint.textContent = `目前選取：${p.name}｜圖上為摘要；此區為完整施工建議與塞車說明。`;
    }
  }

  /** 把選取點移出右下摘要小盒（浮層已縮小） */
  function nudgePointClearOfOverlay(map, point) {
    if (!map || !point || point.lat == null || point.lon == null) return;
    try {
      const size = map.getSize();
      if (!size || size.x < 40 || size.y < 40) return;
      const pt = map.latLngToContainerPoint([Number(point.lat), Number(point.lon)]);
      const dangerX = size.x * 0.62;
      const dangerY = size.y * 0.62;
      if (pt.x < dangerX && pt.y < dangerY) return;
      const safe = map.containerPointToLatLng([size.x * 0.42, size.y * 0.45]);
      const cur = L.latLng(Number(point.lat), Number(point.lon));
      const c = map.getCenter();
      map.panTo(
        L.latLng(c.lat + (cur.lat - safe.lat), c.lng + (cur.lng - safe.lng)),
        { animate: true, duration: 0.25 }
      );
    } catch (_) {}
  }

  /** 依 sid 填圖上摘要＋下方完整說明；點選時縮放到道路 */
  function paintRoadCardsForSid(sid, opts) {
    if (!sid) return;
    const o = opts || {};
    const isSel = selectedIds.map(String).includes(String(sid)) || !!o.selected;
    const beforeHit = findFlowPoint(cachedFlowBefore, sid);
    const afterHit = findFlowPoint(cachedFlowAfter, sid);
    const view = activeFlowPhase();
    const cardB = document.getElementById("roadCardBefore");
    const cardA = document.getElementById("roadCardAfter");
    const anchor = afterHit || beforeHit || lastRoadPoint;
    if (anchor) lastRoadPoint = { ...anchor, selected: isSel, segment_id: sid };

    if (view === "before" || view === "duo") {
      renderRoadCardInto(cardB, beforeHit || afterHit || lastRoadPoint, "before", isSel);
    }
    if (view === "after" || view === "duo") {
      renderRoadCardInto(cardA, afterHit || beforeHit || lastRoadPoint, "after", isSel);
    }
    paintFlowSiteDetail(sid, { selected: isSel });

    if (o.pan && anchor) {
      const focusOpts = { maxZoom: 18, pad: 0.65, pointPad: 0.0028, padding: [56, 56] };
      try {
        if (view === "before" || view === "duo") focusMapOn(mapBefore, anchor, focusOpts);
        if (view === "after" || view === "duo") focusMapOn(mapAfter, anchor, focusOpts);
      } catch (err) {
        console.warn("focusMapOn", err);
      }
    }
    if (!o.skipNudge && anchor) {
      setTimeout(() => {
        if (view === "before" || view === "duo") nudgePointClearOfOverlay(mapBefore, anchor);
        if (view === "after" || view === "duo") nudgePointClearOfOverlay(mapAfter, anchor);
      }, o.pan ? 320 : 40);
    }
    // 不自動下滑：完整說明區塊固定在地圖下方，使用者自行看
  }

  function showRoadCard(p, opts) {
    if (!p || !p.segment_id) return;
    const o = opts || {};
    const sid = String(p.segment_id);
    const isSel =
      o.selected != null
        ? !!o.selected
        : selectedIds.map(String).includes(sid) || !!p.selected;
    lastRoadPoint = { ...p, selected: isSel };
    // 點擊當下若快取尚無此點，先寫入對應欄，再 paint 補齊另一側
    const view = activeFlowPhase();
    if (view === "before") {
      renderRoadCardInto(document.getElementById("roadCardBefore"), p, "before", isSel);
    } else if (view === "after") {
      renderRoadCardInto(document.getElementById("roadCardAfter"), p, "after", isSel);
    }
    paintRoadCardsForSid(sid, { pan: !!o.pan, selected: isSel });
  }

  /** 點地圖：縮放到道路、圖上摘要、下方完整說明；並切換建設選集 */
  function onFlowMapClick(p) {
    if (!p || !p.segment_id) return;
    const sid = String(p.segment_id);
    const label = pickFriendlyLabel(p.name, p.place, p.junction_name, lookupPlaceName(sid));
    const already = selectedIds.map(String).includes(sid);
    const nextSel = !already;
    lastRoadPoint = { ...p, selected: nextSel, name: label || p.name };
    syncAgentPlace(sid, label);
    paintRoadCardsForSid(sid, { pan: true, selected: nextSel });
    if (already) {
      removeConstruction(sid, { delay: 320 });
    } else {
      addConstruction(sid, label, { delay: 320 });
    }
  }

  /** 建設清單：點一下加入、再點取消（不必按 Ctrl 多選）；維持清單捲動位置 */
  function bindToggleMultiSelect(sel) {
    if (!sel || sel._ykToggleBound) return;
    sel._ykToggleBound = true;
    sel.addEventListener("mousedown", (e) => {
      const opt = e.target;
      if (!opt || opt.tagName !== "OPTION") return;
      e.preventDefault(); // 擋住瀏覽器預設「單選覆蓋／需 Ctrl 多選」
      e.stopPropagation();
      const listScroll = sel.scrollTop;
      const pageScroll = window.scrollY || window.pageYOffset || 0;
      const was = !!opt.selected;
      opt.selected = !was;
      // 無論加入或取消，都把剛點的路寫入助手關注地點
      syncAgentPlace(opt.value, opt.textContent);
      readSelected();
      scheduleRefreshFlow({ keepCard: true });
      // 還原清單／頁面捲動，避免一按就跳回最頂
      const restore = () => {
        try { sel.scrollTop = listScroll; } catch (_) {}
        try { window.scrollTo(0, pageScroll); } catch (_) {}
      };
      restore();
      requestAnimationFrame(restore);
      setTimeout(restore, 0);
      setTimeout(restore, 50);
      setTimeout(restore, 320);
    });
  }

  function syncDuoMapViews(source) {
    if (!mapBefore || !mapAfter) return;
    const wrap = document.getElementById("flowMaps");
    if (!wrap || !wrap.classList.contains("duo")) return;
    if (mapBefore._ykSyncing || mapAfter._ykSyncing) return;
    const src = source || mapBefore;
    const dst = src === mapBefore ? mapAfter : mapBefore;
    try {
      dst._ykSyncing = true;
      dst.setView(src.getCenter(), src.getZoom(), { animate: false });
    } catch (_) {
    } finally {
      setTimeout(() => {
        try { dst._ykSyncing = false; } catch (_) {}
      }, 0);
    }
  }

  function bindDuoViewSync() {
    if (!mapBefore || !mapAfter) return;
    if (mapBefore._ykDuoBound) return;
    mapBefore._ykDuoBound = true;
    const onMove = (e) => {
      const wrap = document.getElementById("flowMaps");
      if (!wrap || !wrap.classList.contains("duo")) return;
      syncDuoMapViews(e.target);
    };
    mapBefore.on("moveend", onMove);
    mapAfter.on("moveend", onMove);
  }

  function applyFlowView() {
    const v = document.getElementById("flowView").value;
    const beforeCard = document.getElementById("beforeCard");
    const afterCard = document.getElementById("afterCard");
    const wrap = document.getElementById("flowMaps");
    const cardB = document.getElementById("roadCardBefore");
    const cardA = document.getElementById("roadCardAfter");
    const title = document.getElementById("flowMapTitle");
    const mapB = document.getElementById("mapBefore");
    const mapA = document.getElementById("mapAfter");
    const scope = placeScope() || "本區";
    const hasB = !!(cardB && cardB.dataset.sid);
    const hasA = !!(cardA && cardA.dataset.sid);
    if (v === "before") {
      beforeCard.style.display = "";
      afterCard.style.display = "none";
      if (cardB) cardB.style.display = hasB ? "" : "none";
      if (cardA) cardA.style.display = "none";
      wrap.classList.remove("duo");
      if (title) title.textContent = `${scope}施工前假車流｜塞車調速・慢速風向`;
    } else if (v === "after") {
      beforeCard.style.display = "none";
      afterCard.style.display = "";
      if (cardB) cardB.style.display = "none";
      if (cardA) cardA.style.display = hasA ? "" : "none";
      wrap.classList.remove("duo");
      if (title) title.textContent = `${scope}施工後假車流｜CMF 紓解示意`;
    } else {
      beforeCard.style.display = "";
      afterCard.style.display = "";
      if (cardB) cardB.style.display = hasB ? "" : "none";
      if (cardA) cardA.style.display = hasA ? "" : "none";
      wrap.classList.add("duo");
      if (title) title.textContent = `${scope}施工前後並陳｜假車流`;
      mapB.classList.remove("lg");
      mapB.classList.add("md");
      mapA.classList.remove("lg");
      mapA.classList.add("md");
    }
    if (v !== "duo") {
      mapB.classList.add("lg");
      mapB.classList.remove("md");
      mapA.classList.add("lg");
      mapA.classList.remove("md");
    }
    // 只切視圖：同步資訊欄；並陳時縮小圖例（資訊欄靠 CSS）
    syncRoadCardToActivePhase();
    syncFlowLegendsSize();
    if (wrap) wrap.style.minHeight = v === "duo" ? "0" : "";
    setTimeout(() => {
      refreshMapSize(mapBefore);
      refreshMapSize(mapAfter);
      if (v === "duo") {
        bindDuoViewSync();
        syncDuoMapViews(mapBefore);
      }
      try { mapBefore && mapBefore.closePopup(); } catch (_) {}
      try { mapAfter && mapAfter.closePopup(); } catch (_) {}
    }, 80);
  }

  function paintSelectedTags() {
    const boxes = [document.getElementById("selectedTags"), document.getElementById("sideSelectedTags")].filter(Boolean);
    const sel = document.getElementById("buildPlaces");
    if (!sel) return;
    const opts = [...sel.selectedOptions];
    const html = !opts.length
      ? `<span class="muted">尚未選建設｜點地圖路段可加入</span>`
      : opts
          .map(
            (o) =>
              `<span class="tag" data-sid="${o.value}">` +
              `<button type="button" class="tag-x" title="取消選取" aria-label="取消選取">×</button>` +
              `<span class="tag-text">${o.textContent}</span>` +
              `</span>`
          )
          .join("");
    boxes.forEach((box) => {
      box.innerHTML = html;
      box.querySelectorAll(".tag-x").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.preventDefault();
          e.stopPropagation();
          const sid = btn.closest(".tag")?.dataset?.sid;
          if (sid) removeConstruction(sid);
        });
      });
    });
    if (typeof window.agentSyncStatus === "function") window.agentSyncStatus();
  }

  function fillPlaces(places, defaults) {
    const sel = document.getElementById("buildPlaces");
    if (!sel) return;
    bindToggleMultiSelect(sel);
    const def = new Set((defaults || []).map(String));
    const list = [...(places || [])].filter((p) => p && p.segment_id);
    // 預算已選放最前，避免 size=8 視窗看起來像空白
    list.sort((a, b) => {
      const da = def.has(String(a.segment_id)) || a.in_budget_default ? 0 : 1;
      const db = def.has(String(b.segment_id)) || b.in_budget_default ? 0 : 1;
      if (da !== db) return da - db;
      return String(a.name || "").localeCompare(String(b.name || ""), "zh-Hant");
    });
    sel.innerHTML = "";
    list.forEach((p) => {
      const opt = document.createElement("option");
      opt.value = String(p.segment_id);
      const label =
        pickFriendlyLabel(p.name, p.place, p.junction_name) || "（交叉路口／路段）";
      opt.textContent = label;
      if (def.has(String(p.segment_id)) || p.in_budget_default) opt.selected = true;
      sel.appendChild(opt);
    });
    selectedIds = [...sel.selectedOptions].map((o) => o.value);
    paintSelectedTags();
    // 初次載入才捲到頂；之後由呼叫端保留 scrollTop
    if (!sel.dataset.ykFilled) {
      try { sel.scrollTop = 0; } catch (_) {}
      sel.dataset.ykFilled = "1";
    }
  }

  function readSelected() {
    const sel = document.getElementById("buildPlaces");
    selectedIds = [...sel.selectedOptions].map((o) => o.value);
    paintSelectedTags();
  }

  async function refreshFlow() {
    const wantCard = keepRoadCard || !!lastRoadPoint;
    keepRoadCard = false;
    const focusSid = lastRoadPoint && lastRoadPoint.segment_id
      ? String(lastRoadPoint.segment_id)
      : null;
    const placesSel = document.getElementById("buildPlaces");
    const listScroll = placesSel ? placesSel.scrollTop : 0;
    const pageScroll = window.scrollY || window.pageYOffset || 0;
    const cardB = document.getElementById("roadCardBefore");
    const cardA = document.getElementById("roadCardAfter");
    const snapB = cardB
      ? {
          html: cardB.innerHTML,
          sid: cardB.dataset.sid || "",
          shown: !cardB.hidden && cardB.style.display !== "none" && !!cardB.dataset.sid,
        }
      : null;
    const snapA = cardA
      ? {
          html: cardA.innerHTML,
          sid: cardA.dataset.sid || "",
          shown: !cardA.hidden && cardA.style.display !== "none" && !!cardA.dataset.sid,
        }
      : null;
    readSelected();
    const [before, after] = await Promise.all([api(flowQs("before")), api(flowQs("after"))]);
    cachedFlowBefore = before;
    cachedFlowAfter = after;
    if (!document.getElementById("buildPlaces").options.length && before.places) {
      fillPlaces(before.places, before.selected || before.default_selected);
    }
    const sizeMode = flowSizeMode();
    renderFlowPoints(mapBefore, before, onFlowMapClick, { sizeMode, phase: "before" });
    renderFlowPoints(mapAfter, after, onFlowMapClick, { sizeMode, phase: "after" });
    if (flowLegendB) {
      try { mapBefore.removeControl(flowLegendB); } catch (_) {}
      flowLegendB = null;
    }
    if (flowLegendA) {
      try { mapAfter.removeControl(flowLegendA); } catch (_) {}
      flowLegendA = null;
    }
    // 清掉殘留白底圖例外殼
    try {
      mapBefore.getContainer().querySelectorAll(".flow-legend-wrap").forEach((n) => n.remove());
      mapAfter.getContainer().querySelectorAll(".flow-legend-wrap").forEach((n) => n.remove());
    } catch (_) {}
    flowLegendB = attachFlowLegend(mapBefore, { sizeMode, phase: "before" });
    flowLegendA = attachFlowLegend(mapAfter, { sizeMode, phase: "after" });
    paintFlowMetrics(after.metrics || before.metrics);
    paintFlowScenarioHint(before.scenario || after.scenario);
    paintChanged(after.changed || []);
    refreshMapSize(mapBefore);
    refreshMapSize(mapAfter);
    // 重繪後還原建設清單／頁面捲動（不要跳回最頂）
    const restoreScroll = () => {
      if (placesSel) {
        try { placesSel.scrollTop = listScroll; } catch (_) {}
      }
      try { window.scrollTo(0, pageScroll); } catch (_) {}
    };
    restoreScroll();
    requestAnimationFrame(restoreScroll);
    setTimeout(restoreScroll, 80);
    // 點選後重繪：並陳時左右欄各填施工前／後內容
    if (wantCard && focusSid) {
      paintRoadCardsForSid(focusSid, {
        pan: false,
        selected: selectedIds.map(String).includes(focusSid),
      });
      try { mapBefore && mapBefore.closePopup(); } catch (_) {}
      try { mapAfter && mapAfter.closePopup(); } catch (_) {}
    } else {
      if (cardB && snapB && snapB.shown) {
        cardB.innerHTML = snapB.html;
        if (snapB.sid) cardB.dataset.sid = snapB.sid;
        showRoadOverlay(cardB, true);
      } else {
        showRoadOverlay(cardB, false);
      }
      if (cardA && snapA && snapA.shown) {
        cardA.innerHTML = snapA.html;
        if (snapA.sid) cardA.dataset.sid = snapA.sid;
        showRoadOverlay(cardA, true);
      } else {
        showRoadOverlay(cardA, false);
      }
    }
  }

  async function loadBudgetDefaults() {
    const tier = document.getElementById("tier").value;
    let defaults = [];
    let places = [];
    // 先用預算 API 填清單（避免 flow 失敗時整欄空白）
    try {
      const bud = await api(`/api/budgets/${tier}`);
      defaults = (bud.items || []).map((it) => it.segment_id).filter(Boolean);
      places = (bud.items || []).map((it) => ({
        segment_id: it.segment_id,
        name: it.place || it.name || it.segment_id,
        in_budget_default: true,
      }));
      if (places.length) fillPlaces(places, defaults);
    } catch (e) {
      console.warn("budget list preload failed", e);
    }
    const sc = flowScenarioParams();
    const before = await api(
      `/api/flow?phase=before&tier=${tier}&limit=1800&time_slot=${encodeURIComponent(sc.time_slot)}&weather=${encodeURIComponent(sc.weather)}`
    );
    const flowPlaces = before.places || [];
    const selected = before.selected || before.default_selected || defaults;
    if (flowPlaces.length) {
      // 合併：flow 全名單＋確保預算項都在
      const byId = new Map(flowPlaces.map((p) => [String(p.segment_id), p]));
      places.forEach((p) => {
        if (!byId.has(String(p.segment_id))) byId.set(String(p.segment_id), p);
      });
      fillPlaces([...byId.values()], selected);
    } else if (places.length) {
      fillPlaces(places, selected);
    }
    await refreshFlow();
  }

  function paintCompareCard(predP, realP, sid) {
    const card = document.getElementById("compareCard");
    if (!card) return;
    const esc = (s) =>
      String(s == null ? "" : s)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;");
    const base = predP || realP || {};
    const name = esc(base.name || sid || "—");
    const kind = base.unit_type === "intersection" ? "交叉路口" : "路段";
    const y112 = (predP && predP.y_112) ?? (realP && realP.y_112) ?? "—";
    const y113 = (predP && predP.y_113) ?? (realP && realP.y_113) ?? "—";
    const y114 = (realP && (realP.y_114 ?? realP.value)) ?? (predP && predP.y_114) ?? "—";
    const eb = predP && predP.eb != null ? Number(predP.eb).toFixed(2) : (realP && realP.eb != null ? Number(realP.eb).toFixed(2) : "—");
    const r = predP && predP.r != null ? Number(predP.r).toFixed(4) : (realP && realP.r != null ? Number(realP.r).toFixed(4) : "—");
    const reason = esc((predP && predP.reasons_text) || (realP && realP.reasons_text) || "—");
    const treat = esc(
      (predP && (predP.improve_short || (predP.improve && predP.improve.short))) ||
        (realP && (realP.improve_short || (realP.improve && realP.improve.short))) ||
        "—"
    );
    const hit =
      y114 !== "—" && Number(y114) > 0
        ? '<span class="chip green">114 有事故</span>'
        : '<span class="chip">114 無事故／未列右圖</span>';
    const leftMiss = predP ? "" : '<span class="chip">左圖無此點</span> ';
    const rightMiss = realP ? "" : '<span class="chip">右圖無此點</span> ';
    card.classList.remove("muted");
    card.innerHTML = `
      <p><b>${name}</b>（${kind}） ${hit} ${leftMiss}${rightMiss}</p>
      <div class="metric-row">
        <div class="metric"><div class="k">預測 EB（左）</div><div class="v" style="font-size:1.05rem">${eb}</div></div>
        <div class="metric"><div class="k">風險 r（左）</div><div class="v" style="font-size:1.05rem">${r}</div></div>
        <div class="metric"><div class="k">訓練 ${(meta && meta.train_label) || "112–113"}</div><div class="v" style="font-size:1.05rem">${(predP || realP || {}).train_counts || `${y112}／${y113}`}</div></div>
        <div class="metric"><div class="k">114 真實（右）</div><div class="v" style="font-size:1.05rem">${y114}</div></div>
      </div>
      <p>可能原因：${reason}</p>
      <p>建議：${treat}</p>
      <p class="muted">左右圖已同步標示同一地點（若該側有點）。</p>`;
  }

  function redrawCompareMaps() {
    if (!mapPred || !map114) return;
    const small = { sizeMode: "small" };
    renderHeatPoints(mapPred, comparePredPts, "模型預期風險", onCompareClick, compareFocusId, small);
    renderHeatPoints(map114, compareRealPts, "114 年件數（真實）", onCompareClick, compareFocusId, small);
    if (compareLegends.pred) mapPred.removeControl(compareLegends.pred);
    if (compareLegends.real) map114.removeControl(compareLegends.real);
    compareLegends.pred = L.control({ position: "bottomleft" });
    compareLegends.pred.onAdd = () => {
      const d = L.DomUtil.create("div");
      d.innerHTML = legendHtml("模型預期風險", small);
      return d;
    };
    compareLegends.pred.addTo(mapPred);
    compareLegends.real = L.control({ position: "bottomleft" });
    compareLegends.real.onAdd = () => {
      const d = L.DomUtil.create("div");
      d.innerHTML = legendHtml("114 年件數（真實）", small);
      return d;
    };
    compareLegends.real.addTo(map114);
    refreshMapSize(mapPred);
    refreshMapSize(map114);
  }

  function clearCompareGhost(map) {
    if (!map || !map._ykCompareGhost) return;
    try { map.removeLayer(map._ykCompareGhost); } catch (_) {}
    map._ykCompareGhost = null;
  }

  function ensureCompareGhost(map, point, label) {
    clearCompareGhost(map);
    if (!map || !point || point.lat == null || point.lon == null) return;
    // 左圖幽靈＝預測文案；右圖幽靈＝真實文案
    const role = map === map114 ? "real" : "pred";
    const popup = simpleMapPopup(point, { role });
    const ghost = L.circleMarker([point.lat, point.lon], {
      radius: 10,
      color: "#111",
      fillColor: "#fd8d3c",
      fillOpacity: 0.95,
      weight: 3,
      interactive: true,
    }).addTo(map);
    ghost._ykSid = point.segment_id;
    ghost.bindPopup(
      `<div class="yk-map-pop"><b>同步標示</b><br>${label || ""}<br>${popup}</div>`,
      { maxWidth: 280, autoPan: false, offset: [0, -8] }
    );
    map._ykCompareGhost = ghost;
    map._ykLayers = (map._ykLayers || []).concat([ghost]);
  }

  function onCompareClick(p) {
    if (!p || !p.segment_id) return;
    const sid = String(p.segment_id);
    compareFocusId = sid;
    const predP = comparePredPts.find((x) => String(x.segment_id) === sid) || null;
    const realP = compareRealPts.find((x) => String(x.segment_id) === sid) || null;
    const label = pickFriendlyLabel(
      predP && (predP.name || predP.place),
      realP && (realP.name || realP.place),
      p.name,
      p.place,
      lookupPlaceName(sid)
    );
    syncAgentPlace(sid, label);
    redrawCompareMaps();
    paintCompareCard(predP, realP, sid);
    const anchor = predP || realP || p;
    // 缺點的那一側補幽靈標記，左右都能開同一點資訊
    if (!predP && (realP || p)) ensureCompareGhost(mapPred, realP || p, "此點在左圖預測層未列入前段，仍同步位置");
    if (!realP && (predP || p)) ensureCompareGhost(map114, predP || p, "此點在右圖 114 層未列入前段，仍同步位置");
    try { focusMapOn(mapPred, anchor); } catch (_) {}
    try { focusMapOn(map114, anchor); } catch (_) {}
    setTimeout(() => {
      openFocusPopup(mapPred, sid);
      openFocusPopup(map114, sid);
    }, 200);
  }

  async function initCompare() {
    // 左：112–113 預測；右：114 真實（兩邊點資料都帶 y_114 供對照）
    if (!mapPred || !map114) {
      mapPred = mapPred || createBaseMap("mapPred", meta.center, meta.bounds, { light: true });
      map114 = map114 || createBaseMap("map114", meta.center, meta.bounds, { light: true });
    }
    const [pred, real] = await Promise.all([
      api("/api/map?layer=" + encodeURIComponent("模型預期風險") + "&limit=280"),
      api("/api/map?layer=" + encodeURIComponent("114 年件數（真實）") + "&limit=280&allow_114=true"),
    ]);
    comparePredPts = pred.points || [];
    compareRealPts = real.points || [];
    // 左圖若缺 y_114，用右圖同點補上，方便兩邊對照
    const y114ById = new Map(
      compareRealPts.map((p) => [String(p.segment_id), p.y_114 ?? p.value])
    );
    comparePredPts = comparePredPts.map((p) => {
      const sid = String(p.segment_id);
      const y114 = p.y_114 != null ? p.y_114 : y114ById.get(sid);
      return y114 != null ? { ...p, y_114: y114 } : p;
    });
    redrawCompareMaps();
    const sumEl = document.getElementById("compare114Sum");
    if (sumEl) {
      const s114 = real.meta?.sum_y114 ?? meta?.sum_y114;
      sumEl.textContent =
        `114 合計約 ${s114 ?? "—"} 件｜左圖 ${comparePredPts.length} 處｜右圖 ${compareRealPts.length} 處`;
    }

    const curve = await api("/api/capture-curve");
    const labels = curve.rows.map((r) => r.pct);
    drawChart("capChart", {
      type: "line",
      data: {
        labels,
        datasets: [
          { label: "預測模型（EB）", data: curve.rows.map((r) => r.model), borderColor: "#d94801", tension: 0.2 },
          { label: "112 熱點", data: curve.rows.map((r) => r.hot112), borderColor: "#006d2c", tension: 0.2 },
          { label: "113 熱點", data: curve.rows.map((r) => r.hot113), borderColor: "#045a8d", tension: 0.2 },
          { label: "隨機基準", data: curve.rows.map((r) => r.random), borderColor: "#8899aa", borderDash: [5, 5], tension: 0.2 },
        ],
      },
      options: {
        plugins: { legend: { position: "bottom" } },
        scales: {
          y: { title: { display: true, text: "抓住 114 事故 %" } },
          x: { title: { display: true, text: "前 k%" } },
        },
      },
    });
    const r0 = curve.rows[0];
    document.getElementById("capNote").textContent =
      `@10%：模型 ${r0.model}%｜112 ${r0.hot112}%｜113 ${r0.hot113}%｜隨機 ${r0.random}%。${curve.note || ""}`;

    const sc = await api("/api/scatter-top10");
    drawChart("scatterChart", {
      type: "scatter",
      data: {
        datasets: [{
          label: "前 10% 單元",
          data: sc.points.map((p) => ({ x: p.eb, y: p.y_114 })),
          backgroundColor: "#dd1c77",
        }],
      },
      options: {
        plugins: { legend: { display: false } },
        scales: {
          x: { title: { display: true, text: `預測 EB（${(meta && meta.train_label) || "112–113"}）` } },
          y: { title: { display: true, text: "114 真實件數" } },
        },
      },
    });
    document.getElementById("scatterNote").textContent =
      `前 10% 共 ${sc.n} 處；其中 ${sc.hit} 處 114 年有事故（${(sc.hit_rate * 100).toFixed(0)}%）。`;

    // 殘差圖：114−EB（漏網＝正殘差）
    const rs = await api("/api/residual-scatter");
    const underPts = (rs.points || []).filter((p) => p.kind === "under");
    const overPts = (rs.points || []).filter((p) => p.kind === "over");
    const midPts = (rs.points || []).filter((p) => p.kind === "mid");
    const residMaxX = Math.max(
      2,
      ...((rs.points || []).map((p) => Number(p.eb) || 0)),
      1
    );
    drawChart("residChart", {
      type: "scatter",
      data: {
        datasets: [
          {
            label: "低估／漏網（殘差高）",
            data: underPts.map((p) => ({ x: p.eb, y: p.resid, name: p.name })),
            backgroundColor: "rgba(214, 39, 40, 0.75)",
            pointRadius: 4,
          },
          {
            label: "高估",
            data: overPts.map((p) => ({ x: p.eb, y: p.resid, name: p.name })),
            backgroundColor: "rgba(31, 119, 180, 0.55)",
            pointRadius: 3,
          },
          {
            label: "其他抽樣點",
            data: midPts.map((p) => ({ x: p.eb, y: p.resid, name: p.name })),
            backgroundColor: "rgba(140, 150, 160, 0.35)",
            pointRadius: 2,
          },
          {
            label: "零殘差（理想）",
            data: [
              { x: 0, y: 0 },
              { x: residMaxX, y: 0 },
            ],
            type: "line",
            borderColor: "#444",
            borderDash: [6, 4],
            pointRadius: 0,
            borderWidth: 1.5,
          },
        ],
      },
      options: {
        plugins: {
          legend: { position: "bottom" },
          tooltip: {
            callbacks: {
              label(ctx) {
                const r = ctx.raw || {};
                if (r.name) return `${r.name}｜EB ${r.x}｜殘差 ${r.y}`;
                return `殘差 ${ctx.parsed.y}`;
              },
            },
          },
        },
        scales: {
          x: { title: { display: true, text: rs.eb_label || "預測 EB" } },
          y: { title: { display: true, text: "殘差（114 − EB）" } },
        },
      },
    });
    const underShare = rs.under_share != null ? `${(rs.under_share * 100).toFixed(1)}%` : "—";
    document.getElementById("residNote").textContent =
      `抽樣 ${rs.n}／全部 ${rs.n_all} 處｜MAE ${rs.mae ?? "—"}｜平均殘差 ${rs.mean_resid ?? "—"}｜正殘差占比 ${underShare}。${rs.note || ""}`;
    const underTb = document.querySelector("#residUnderTable tbody");
    if (underTb) {
      const rows = rs.top_under || [];
      underTb.innerHTML = rows.length
        ? rows
            .map((r) => {
              const sid = r.segment_id || "";
              const label = pickFriendlyLabel(r.name, r.place) || r.name || sid || "—";
              return `<tr class="resid-under-row" data-sid="${sid}" title="點此在地圖標示" style="cursor:pointer">
                <td>${label}</td><td>${r.eb ?? "—"}</td><td>${r.y_114 ?? "—"}</td><td>${r.resid ?? "—"}</td></tr>`;
            })
            .join("")
        : `<tr><td colspan="4">暫無最大低估列</td></tr>`;
      underTb.querySelectorAll(".resid-under-row").forEach((tr) => {
        tr.addEventListener("click", () => {
          const sid = tr.getAttribute("data-sid");
          if (!sid) return;
          const label = tr.querySelector("td")?.textContent || sid;
          if (typeof window.applyAgentActions === "function") {
            window.applyAgentActions([{ type: "focus_segment", segment_id: sid, name: label }]).catch(() => {});
          }
          syncAgentPlace(sid, label);
          const box = document.getElementById("compareMaps") || document.getElementById("flowMaps");
          if (box) {
            box.classList.add("agent-pulse");
            setTimeout(() => box.classList.remove("agent-pulse"), 2800);
          }
        });
      });
    }

    // 校準曲線：十分位 EB 平均 vs 114 平均
    const cal = await api("/api/calibration-curve");
    const bins = cal.bins || [];
    const ebMeans = bins.map((b) => Number(b.eb_mean) || 0);
    const yMeans = bins.map((b) => Number(b.y114_mean) || 0);
    const diagMax = Math.max(0.5, ...ebMeans, ...yMeans);
    drawChart("calibChart", {
      type: "scatter",
      data: {
        datasets: [
          {
            label: "十分位（EB 平均 → 114 平均）",
            data: bins.map((b) => ({
              x: Number(b.eb_mean) || 0,
              y: Number(b.y114_mean) || 0,
              decile: b.decile,
              n: b.n,
            })),
            backgroundColor: "#d94801",
            pointRadius: 6,
            showLine: true,
            borderColor: "#d94801",
            tension: 0.15,
          },
          {
            label: "完美校準（對角）",
            data: [
              { x: 0, y: 0 },
              { x: diagMax, y: diagMax },
            ],
            type: "line",
            borderColor: "#667788",
            borderDash: [6, 4],
            pointRadius: 0,
            borderWidth: 1.5,
          },
        ],
      },
      options: {
        plugins: {
          legend: { position: "bottom" },
          tooltip: {
            callbacks: {
              label(ctx) {
                const r = ctx.raw || {};
                if (r.decile != null) {
                  return `第 ${r.decile} 分位｜EB均 ${r.x}｜114均 ${r.y}｜n=${r.n ?? "—"}`;
                }
                return `對角 ${ctx.parsed.x}`;
              },
            },
          },
        },
        scales: {
          x: { title: { display: true, text: "分箱 EB 平均（預測）" } },
          y: { title: { display: true, text: "分箱 114 平均（真實）" } },
        },
      },
    });
    const rho =
      cal.spearman_rho != null && Number.isFinite(Number(cal.spearman_rho))
        ? Number(cal.spearman_rho).toFixed(3)
        : "—";
    document.getElementById("calibNote").textContent =
      `Spearman(EB,114)=${rho}` +
      (cal.mae_raw != null ? `｜MAE ${cal.mae_raw}` : "") +
      (cal.mae_calibrated != null ? `｜校正後 MAE ${cal.mae_calibrated}` : "") +
      `。${cal.note || ""}`;

    const top = await api("/api/top15");
    document.querySelector("#top15 tbody").innerHTML = top.rows.map((r) => `
      <tr><td>${r.place}</td><td>${r.eb}</td><td>${r.r}</td><td>${r.y_train}</td><td>${r.y_114}</td><td>${r.hit}</td></tr>`).join("");
  }

  async function init() {
    meta = await api("/api/meta");
    window.TRAIN_LABEL = meta.train_label;
    if (meta.caption) document.getElementById("brandSub").textContent = meta.caption;
    document.querySelectorAll("[data-train-label]").forEach((el) => { el.textContent = meta.train_label || "112–113"; });
    applyPlaceLabels();
    const c = meta.capture || {};
    const sens = meta.sensitivity?.at_10pct || {};
    document.getElementById("capMetrics").innerHTML = `
      <div class="metric"><div class="k">Capture@10% 模型（即時）</div><div class="v">${pct(c.Capture_model_10pct)}</div></div>
      <div class="metric"><div class="k">Capture@10% 熱點</div><div class="v">${pct(c.Capture_hotspot113_10pct)}</div></div>
      <div class="metric"><div class="k">隨機基準@10%</div><div class="v">${pct(c.Capture_random_10pct_mean)}</div></div>
      <div class="metric"><div class="k">路長覆蓋@10%</div><div class="v">${pct(c.length_coverage_model_10pct)}</div></div>
      <p class="muted">純模型@10%：${typeof sens.pure_model === "number" ? pct(sens.pure_model) : (sens.pure_model ?? "—")}｜純歷史：${typeof sens.pure_history === "number" ? pct(sens.pure_history) : (sens.pure_history ?? "—")}｜EB：${typeof sens.EB_r === "number" ? pct(sens.EB_r) : (sens.EB_r ?? "—")}</p>
      <p class="muted">@20% ${pct(c.Capture_model_20pct)}｜@30% ${pct(c.Capture_model_30pct)}｜來源 ${c.source || "live"}</p>
      <div class="metric">
        <div class="k">漏網主案例</div>
        <div class="v" style="font-size:1rem">${meta.missed?.place || "漏網案例"}</div>
        <p class="muted" style="margin-top:0.3rem">${meta.train_label || "訓練期"} 逐年 ${meta.missed?.train_counts ?? "—"} 件｜機車 ${meta.missed?.pct_motorcycle ?? "—"}%</p>
      </div>`;
    const sensBox = document.getElementById("sensMetrics");
    if (sensBox) {
      const pctN = (x) => (x == null || x === "—" ? "—" : (typeof x === "number" ? `${(x * 100).toFixed(4)}%` : x));
      sensBox.innerHTML = `
        <div class="metric"><div class="k">EB 排序</div><div class="v">${pctN(sens.EB_r)}</div></div>
        <div class="metric"><div class="k">113 熱點</div><div class="v">${pctN(sens.hotspot_113)}</div></div>
        <div class="metric"><div class="k">純模型</div><div class="v">${pctN(sens.pure_model)}</div></div>
        <div class="metric"><div class="k">純歷史</div><div class="v">${pctN(sens.pure_history)}</div></div>
        <p class="muted">比較不同排序的 Capture@10%</p>`;
    }
    document.getElementById("midCapture").innerHTML = `
      <div class="metric"><div class="k">Capture@10% 模型</div><div class="v">${pct(c.Capture_model_10pct)}</div></div>
      <div class="metric"><div class="k">熱點@10%</div><div class="v">${pct(c.Capture_hotspot113_10pct)}</div></div>
      <div class="metric"><div class="k">隨機@10%</div><div class="v">${pct(c.Capture_random_10pct_mean)}</div></div>
      <div class="metric"><div class="k">路長覆蓋</div><div class="v">${pct(c.length_coverage_model_10pct)}</div></div>`;

    // 首屏先建車流圖；回測證明圖＋圖表延後到捲近時再載
    mapBefore = createBaseMap("mapBefore", meta.center, meta.bounds);
    mapAfter = createBaseMap("mapAfter", meta.center, meta.bounds, { light: true });
    applyFlowView();
    let compareBooted = false;
    const bootCompare = () => {
      if (compareBooted) return;
      compareBooted = true;
      initCompare().catch(console.error);
    };

    function formatBudgetWan(v) {
      const n = Number(v) || 0;
      if (n >= 10000) return "1億";
      return `${n.toLocaleString("zh-TW")} 萬`;
    }
    function syncTierLabel() {
      const el = document.getElementById("tier");
      const lab = document.getElementById("tierLabel");
      if (el && lab) lab.textContent = formatBudgetWan(el.value);
    }
    let tierTimer = null;
    const onTier = () => {
      syncTierLabel();
      clearTimeout(tierTimer);
      tierTimer = setTimeout(() => loadBudgetDefaults().catch(console.error), 180);
    };
    document.getElementById("tier").addEventListener("input", onTier);
    document.getElementById("tier").addEventListener("change", onTier);
    syncTierLabel();
    document.getElementById("flowView").addEventListener("change", (e) => {
      // 助手／導覽改的是隱藏選單，單選鈕要跟著亮
      document.querySelectorAll("#flowViewRadios label").forEach((lab) => {
        const input = lab.querySelector("input");
        input.checked = input.value === e.target.value;
        lab.classList.toggle("active", input.checked);
      });
      applyFlowView();
    });
    document.querySelectorAll('input[name="flowView"]').forEach((el) => {
      el.addEventListener("change", () => {
        document.getElementById("flowView").value = el.value;
        document.querySelectorAll("#flowViewRadios label").forEach((lab) => {
          lab.classList.toggle("active", lab.querySelector("input").value === el.value);
        });
        applyFlowView();
      });
    });
    document.getElementById("btnReload").addEventListener("click", () => loadBudgetDefaults().catch(console.error));
    const placesSel = document.getElementById("buildPlaces");
    bindToggleMultiSelect(placesSel);
    // change 仍保留（鍵盤操作）；滑鼠已由 mousedown 處理
    let scenarioTimer = null;
    const onScenario = () => {
      clearTimeout(scenarioTimer);
      scenarioTimer = setTimeout(() => refreshFlow().catch(console.error), 120);
    };
    const timeEl = document.getElementById("flowTime");
    const weatherEl = document.getElementById("flowWeather");
    if (timeEl) timeEl.addEventListener("change", onScenario);
    if (weatherEl) weatherEl.addEventListener("change", onScenario);

    try {
      await loadBudgetDefaults();
    } catch (e) {
      console.error("loadBudgetDefaults", e);
      const fm = document.getElementById("flowMetrics");
      if (fm) {
        fm.innerHTML = `<p class="muted">車流／預算預設載入失敗，可稍後按「重新載入預算」。</p>`;
      }
    }
    // 回測證明／圖表：進可視區再載，加快首屏
    const prove = document.getElementById("proveTitle") || document.getElementById("mapPred");
    if (prove && "IntersectionObserver" in window) {
      const io = new IntersectionObserver(
        (entries) => {
          if (entries.some((e) => e.isIntersecting)) {
            bootCompare();
            io.disconnect();
          }
        },
        // 上方邊界放很大：直接跳到頁尾（End 鍵／拖捲軸）越過標題時也要載入
        { root: document.querySelector(".main"), rootMargin: "100000px 0px 160px 0px" }
      );
      io.observe(prove);
    } else {
      setTimeout(bootCompare, 900);
    }
    // 導覽／助手可偵測：②核心車流已就緒（回測圖表背景載）
    window.__p2Ready = true;
    try {
      document.dispatchEvent(new CustomEvent("p2-ready"));
    } catch (_) {}
  }

  window.applyAgentActions = async function applyAgentActions(actions) {
    for (const a of actions || []) {
      if (a.type === "navigate" || a.type === "set_city" || a.type === "set_project") continue;
      if (a.type === "set_budget_tier" && a.tier != null) {
        const tier = document.getElementById("tier");
        if (tier) {
          tier.value = String(a.tier);
          tier.dispatchEvent(new Event("change"));
        }
      }
      if (a.type === "set_flow_view" && a.view) {
        const fv = document.getElementById("flowView");
        if (fv) {
          fv.value = a.view === "compare" ? "duo" : a.view;
          if (!fv.value) fv.value = "before";
          fv.dispatchEvent(new Event("change"));
        }
      }
      if (a.type === "set_construction" && Array.isArray(a.segment_ids)) {
        selectedIds = a.segment_ids.map(String);
        const sel = document.getElementById("buildPlaces");
        if (sel) {
          [...sel.options].forEach((o) => {
            o.selected = selectedIds.includes(o.value);
          });
        }
        await refreshFlow().catch(console.error);
      }
      if (a.type === "add_construction" && a.segment_id) {
        const sid = String(a.segment_id);
        const label = a.name || sid;
        if (!selectedIds.includes(sid)) selectedIds.push(sid);
        const sel = document.getElementById("buildPlaces");
        if (sel) {
          ensurePlaceOption(sid, label);
          [...sel.options].forEach((o) => {
            if (o.value === sid) o.selected = true;
          });
        }
        const place = document.getElementById("place");
        if (place) {
          if (![...place.options].some((o) => o.value === sid)) place.add(new Option(label, sid));
          place.value = sid;
        }
        paintSelectedTags();
        await refreshFlow().catch(console.error);
      }
      if (a.type === "remove_construction" && a.segment_id) {
        removeConstruction(String(a.segment_id));
        await refreshFlow().catch(console.error);
      }
      if (a.type === "focus_segment" && a.segment_id) {
        const sid = String(a.segment_id);
        const label = pickFriendlyLabel(a.name, lookupPlaceName(sid));
        syncAgentPlace(sid, label);
        compareFocusId = sid;
        const predP = comparePredPts.find((x) => String(x.segment_id) === sid);
        const realP = compareRealPts.find((x) => String(x.segment_id) === sid);
        const anchor = predP || realP || null;
        if (anchor) {
          try {
            onCompareClick(anchor);
          } catch (_) {
            try { focusMapOn(mapPred, anchor); } catch (__) {}
            try { focusMapOn(map114, anchor); } catch (__) {}
          }
        } else if (typeof mapBefore !== "undefined" && mapBefore) {
          // 建設前後圖：等 flow 點進來後再對焦
          compareFocusId = sid;
        }
        const box = document.getElementById("flowMaps") || document.querySelector(".flow-maps");
        if (box) {
          box.classList.add("agent-pulse");
          setTimeout(() => box.classList.remove("agent-pulse"), 3000);
        }
      }
    }
  };

  init().catch((e) => {
    console.error(e);
    const box = document.getElementById("capMetrics") || document.getElementById("flowMetrics");
    if (box) {
      box.innerHTML =
        `<p class="warn-box" style="margin:0">部分資料載入失敗（${escHtml(e.message || e)}）。請確認 FastAPI :8000，或按「重新載入預算」再試；地圖／數字可能仍可用。</p>`;
    } else {
      console.warn("頁面②載入失敗", e);
    }
  });
})();
