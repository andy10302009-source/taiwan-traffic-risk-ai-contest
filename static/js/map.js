function _forceMapBoxHeight(el) {
  // Leaflet 會在同一元素加 .leaflet-container；舊 CSS 的 height:100%!important
  // 曾把地圖壓成 ~1px。用 inline !important 鎖定可視高度。
  let h = "820px";
  if (el.classList.contains("sm")) h = "420px";
  else if (el.classList.contains("md")) h = "560px";
  else if (el.classList.contains("lg") || el.classList.contains("map-box")) h = "820px";
  el.style.setProperty("height", h, "important");
  el.style.setProperty("min-height", h, "important");
  el.style.setProperty("width", "100%", "important");
  el.style.setProperty("display", "block", "important");
}

function createBaseMap(elId, center, bounds) {
  const el = document.getElementById(elId);
  if (!el) throw new Error(`map container missing: ${elId}`);
  _forceMapBoxHeight(el);
  // 重整／重複 init 時先清掉舊地圖，避免 Leaflet 閃退
  if (el._leaflet_id) {
    try {
      const old = el._leaflet_map;
      if (old) old.remove();
    } catch (_) {}
    el._leaflet_id = null;
    el.innerHTML = "";
  }
  const map = L.map(el, {
    zoomControl: true,
    // Canvas 渲染時折線／圓點點擊常失效 → 用 SVG 才能穩定開資訊
    preferCanvas: false,
    minZoom: 11,
    maxZoom: 18,
    maxBoundsViscosity: 1.0,
  }).setView(center || [23.03, 120.25], 12);
  el._leaflet_map = map;
  map._ykDistrictBounds = bounds || null;
  map._ykFocusLock = false;
  // 鎖定只能看永康行政區（不可拖出／縮太遠）
  if (bounds) {
    const locked = L.latLngBounds(bounds).pad(0.02);
    map.setMaxBounds(locked);
    map._ykMaxBounds = locked;
  }
  _forceMapBoxHeight(el);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 18,
    attribution: "&copy; OpenStreetMap",
  }).addTo(map);
  // 高度就緒後再 fit：否則 invalidateSize 後視野會縮錯（過近／過遠）
  let refitLeft = bounds ? 3 : 0;
  const fitDistrict = () => {
    if (!map._ykDistrictBounds || map._ykFocusLock) return;
    map.fitBounds(map._ykDistrictBounds, { padding: [12, 12], maxZoom: 13 });
    try {
      const zFit = map.getBoundsZoom(map._ykDistrictBounds, false);
      if (Number.isFinite(zFit)) map.setMinZoom(Math.max(11, Math.floor(zFit)));
    } catch (_) {}
  };
  const fix = () => {
    _forceMapBoxHeight(el);
    try { map.invalidateSize(true); } catch (_) {}
    if (refitLeft > 0) {
      fitDistrict();
      refitLeft -= 1;
    }
  };
  fitDistrict();
  setTimeout(fix, 50);
  setTimeout(fix, 300);
  setTimeout(fix, 900);
  return map;
}

function refreshMapSize(map) {
  if (!map) return;
  try {
    const el = map.getContainer && map.getContainer();
    if (el) _forceMapBoxHeight(el);
  } catch (_) {}
  try { map.invalidateSize(true); } catch (_) {}
}

/** 點選路口／路段：縮放到看清該道路（opts.maxZoom / pad / pointPad） */
function focusMapOn(map, point, opts) {
  if (!map || !point) return;
  const o = opts || {};
  const maxZoom = o.maxZoom != null ? o.maxZoom : 18;
  const linePad = o.pad != null ? o.pad : 0.55;
  const pointPad = o.pointPad != null ? o.pointPad : 0.0032; // 約可看到鄰近街區／道路
  const coords = Array.isArray(point.coords)
    ? point.coords.filter((c) => Array.isArray(c) && c.length >= 2 && c[0] != null && c[1] != null)
    : [];
  let bounds = null;
  if (coords.length >= 2) {
    bounds = L.latLngBounds(coords.map((c) => L.latLng(c[0], c[1])));
    bounds = bounds.pad(linePad);
  } else if (point.lat != null && point.lon != null) {
    const d = pointPad;
    bounds = [
      [Number(point.lat) - d, Number(point.lon) - d],
      [Number(point.lat) + d, Number(point.lon) + d],
    ];
  }
  if (!bounds) return;
  map._ykFocusLock = true;
  map.fitBounds(bounds, {
    padding: o.padding || [48, 48],
    maxZoom,
    animate: o.animate !== false,
  });
}

function resetMapToDistrict(map) {
  if (!map || !map._ykDistrictBounds) return;
  map._ykFocusLock = false;
  map.fitBounds(map._ykDistrictBounds, { padding: [12, 12], maxZoom: 13 });
}

function stopFlowAnim(map) {
  if (!map) return;
  if (map._ykFlowRaf) {
    try { cancelAnimationFrame(map._ykFlowRaf); } catch (_) {}
    map._ykFlowRaf = null;
  }
  if (map._ykFlowTimer) {
    try { clearInterval(map._ykFlowTimer); } catch (_) {}
    map._ykFlowTimer = null;
  }
}

/** Leaflet SVG 的 CSS animation 常無效 → 用 rAF 推 dashOffset 做風向流動 */
function startFlowAnim(map) {
  stopFlowAnim(map);
  if (!map || !map._ykAnim || !map._ykAnim.length) return;
  let last = 0;
  const tick = (ts) => {
    if (!map._ykAnim || !map._ykAnim.length) {
      map._ykFlowRaf = null;
      return;
    }
    if (!last) last = ts;
    if (ts - last >= 36) {
      last = ts;
      map._ykAnim.forEach((layer) => {
        if (!layer) return;
        const period = layer._ykFlowPeriod || 70;
        const speed = layer._ykFlowSpeed || 1.4;
        layer._ykOff = ((layer._ykOff || 0) + speed) % period;
        try {
          layer.setStyle({ dashOffset: String(-Math.round(layer._ykOff)) });
        } catch (_) {}
      });
    }
    map._ykFlowRaf = requestAnimationFrame(tick);
  };
  map._ykFlowRaf = requestAnimationFrame(tick);
}

function clearMapLayers(map) {
  if (!map) return;
  stopFlowAnim(map);
  if (map._ykZoomHandler) {
    try { map.off("zoomend", map._ykZoomHandler); } catch (_) {}
    map._ykZoomHandler = null;
  }
  map._ykZoomables = [];
  if (map._ykLayers && map._ykLayers.length) {
    map._ykLayers.forEach((x) => {
      try { map.removeLayer(x); } catch (_) {}
    });
  }
  map._ykLayers = [];
  if (map._ykHeat) {
    try { map.removeLayer(map._ykHeat); } catch (_) {}
    map._ykHeat = null;
  }
  if (map._ykAnim && map._ykAnim.length) {
    map._ykAnim.forEach((x) => {
      try { map.removeLayer(x); } catch (_) {}
    });
  }
  map._ykAnim = [];
}

/** 遠距略縮、近距放大；維持可點最小尺寸 */
function pointZoomScale(zoom) {
  const z = Number(zoom) || 12;
  if (z <= 11) return 0.55;
  if (z <= 12) return 0.65;
  if (z <= 13) return 0.8;
  if (z <= 14) return 0.9;
  return 1;
}

/**
 * 點徑規格
 * 大圖：一般／有線 8（遠距≥7）；件數 8–16＝8+min(8,件×0.4)；焦點 12；漏網 10
 * 小圖(並圖)：一般／有線 5–6；件數 5–12；焦點 10；漏網 8
 */
const POINT_SIZE = {
  large: {
    focus: 12,
    missed: 10,
    withLine: 8,
    noLine: 7,
    countMin: 8,
    countMax: 16,
    countFn: (v) => (v <= 0 ? 8 : 8 + Math.min(8, v * 0.4)),
    zoomFloor: 7,
  },
  small: {
    focus: 10,
    missed: 8,
    withLine: 6,
    noLine: 5,
    countMin: 5,
    countMax: 12,
    // 低≈5–6、高≈12（對齊小圖可視範圍）
    countFn: (v) => (v <= 0 ? 5 : 5 + Math.min(7, v * 0.35)),
    zoomFloor: 4,
  },
  // ② 假車流：點再縮小，仍可點
  flow: {
    focus: 7,
    missed: 6,
    withLine: 4,
    noLine: 3.5,
    countMin: 3.5,
    countMax: 7,
    countFn: (v) => (v <= 0 ? 3.5 : 3.5 + Math.min(3.5, v * 0.22)),
    zoomFloor: 3,
  },
};

function pointSizeSpec(mode) {
  if (mode === "flow") return POINT_SIZE.flow;
  return POINT_SIZE[mode === "small" ? "small" : "large"];
}

function ykPointRadius(p, opts) {
  const o = opts || {};
  const spec = pointSizeSpec(o.sizeMode || (p && p._sizeMode) || "large");
  const focused = !!(o.focused || (p && p.focused) || (p && p.selected && o.selectedIsFocus));
  if (focused) return spec.focus;
  if (p && p.is_missed) return spec.missed;
  const isCount =
    o.isCount != null
      ? !!o.isCount
      : String((p && p.value_col) || "").startsWith("y_");
  if (isCount) {
    const val = Math.max(0, Number((p && p.value) != null ? p.value : o.value) || 0);
    const raw = spec.countFn(val);
    return Math.max(spec.countMin, Math.min(spec.countMax, raw));
  }
  const hasLine =
    o.hasLine != null
      ? !!o.hasLine
      : Array.isArray(p && p.coords) && p.coords.length >= 2;
  return hasLine ? spec.withLine : spec.noLine;
}

function applyZoomScaledStyles(map) {
  if (!map || !map._ykZoomables || !map._ykZoomables.length) return;
  const z = map.getZoom();
  const scale = pointZoomScale(z);
  map._ykZoomables.forEach((item) => {
    if (!item || !item.layer) return;
    if (item.kind === "marker") {
      // 焦點／漏網固定 px；其餘遠距略縮，下限依大小圖規格
      let r;
      if (item.fixedRadius) {
        r = item.baseRadius;
      } else {
        const floor = item.minRadius != null ? item.minRadius : 7;
        r = Math.max(floor, (item.baseRadius || 8) * scale);
      }
      item.layer.setRadius(r);
      item.layer.setStyle({
        fillOpacity: item.fillOpacity ?? 0.9,
        opacity: item.strokeOpacity ?? 1,
        weight: item.weight ?? 2,
      });
    } else if (item.kind === "line") {
      const w = Math.max(item.minWeight != null ? item.minWeight : 3, (item.baseWeight || 4) * (0.7 + 0.3 * scale));
      item.layer.setStyle({ weight: w, opacity: 0.92 });
    }
  });
}

function bindZoomScaling(map) {
  if (!map) return;
  if (map._ykZoomHandler) {
    try { map.off("zoomend", map._ykZoomHandler); } catch (_) {}
  }
  map._ykZoomHandler = () => applyZoomScaledStyles(map);
  map.on("zoomend", map._ykZoomHandler);
  applyZoomScaledStyles(map);
}

/** 地圖上簡化資訊卡（詳情在頁面下方） */
/**
 * 地圖點 popup。
 * opts.role: "pred"＝左圖／預測（顯示預測件數，不標 114 真實）
 *            "real"＝右圖／114 真實
 * 未指定時依 value_col 判斷（y_114→real，其餘→pred）
 */
function simpleMapPopup(p, opts) {
  if (!p) return "";
  const o = opts || {};
  const kind = p.unit_type === "intersection" ? "交叉路口" : "路段";
  const name = p.name || p.segment_id || "—";
  const y112 = p.y_112 ?? "—";
  const y113 = p.y_113 ?? "—";
  const y114 = p.y_114 ?? (p.value_col === "y_114" ? p.value : null);
  const reason = p.reasons_text || "—";
  const treat = p.improve_short || (p.improve && p.improve.short) || "—";
  const miss = p.is_missed ? `<span style="color:#d62728">漏網</span> · ` : "";
  const r = p.r != null && Number.isFinite(Number(p.r)) ? Number(p.r).toFixed(4) : null;
  const eb = p.eb != null && Number.isFinite(Number(p.eb)) ? Number(p.eb).toFixed(2) : null;
  const ebH = p.eb_hsm_annual != null && Number.isFinite(Number(p.eb_hsm_annual))
    ? Number(p.eb_hsm_annual).toFixed(2) : null;
  const rH = p.r_hsm != null && Number.isFinite(Number(p.r_hsm)) ? Number(p.r_hsm).toFixed(4) : null;
  const role =
    o.role ||
    (String(p.value_col || "") === "y_114" || String(o.layer || "").startsWith("114")
      ? "real"
      : "pred");
  const badges = [];
  if (p.rank_model_hsm) badges.push(`年化排名 #${p.rank_model_hsm}`);
  if (p.in_hot_top10) badges.push("熱點 Top10");
  else if (p.in_model_top10) badges.push("模型 Top10");
  if (o.inBudget || p.in_budget) badges.push("已入預算包");
  const badgeLine = badges.length
    ? `<br><span style="color:#059669">${badges.join(" · ")}</span>`
    : "";
  let countLine = "";
  let riskLine = "";
  if (role === "real") {
    const n = y114 != null && y114 !== "" ? y114 : p.value;
    if (n != null && n !== "") countLine = `<br>114 真實：${n} 件`;
  } else {
    if (eb != null || r != null) {
      riskLine += `<br>地圖排序：${eb != null ? `legacy EB ${eb}` : ""}${eb != null && r != null ? "｜" : ""}${r != null ? `r ${r}` : ""}`;
    }
    if (ebH != null || rH != null) {
      riskLine += `<br>預算用年化：${ebH != null ? `EB ${ebH}` : ""}${ebH != null && rH != null ? "｜" : ""}${rH != null ? `r_hsm ${rH}` : ""}`;
    }
    if (String(p.value_col || "") === "r_hsm" && p.value != null) {
      countLine = `<br>本層色階：r_hsm ${Number(p.value).toFixed(4)}`;
    }
  }
  const note = role === "pred"
    ? `<br><span style="color:#889;font-size:0.85em">色階／排序＝legacy；預算Δ＝HSM 年化</span>`
    : "";
  return (
    `<div class="yk-map-pop">` +
    `<b>${miss}${name}</b><br>` +
    `<span style="color:#667">${kind}</span>` +
    badgeLine +
    `<br>訓練期 112／113：${y112}／${y113} 件` +
    countLine +
    riskLine +
    note +
    `<br>可能原因：${reason}` +
    `<br>建議：${treat}` +
    `</div>`
  );
}

/** 綁定點擊 → 立刻開 popup＋回呼詳情（不自動平移地圖） */
function _bindFeatureClick(layer, p, popup, tip, onClick) {
  if (!layer) return;
  layer._ykSid = p.segment_id;
  layer.bindTooltip(tip, { sticky: true, direction: "top", opacity: 0.95 });
  layer.bindPopup(popup, { maxWidth: 280, autoPan: false, closeOnClick: false, offset: [0, -8] });
  layer.on("click", (e) => {
    try { L.DomEvent.stopPropagation(e); } catch (_) {}
    try { L.DomEvent.preventDefault(e); } catch (_) {}
    try { layer.openPopup(e.latlng || undefined); } catch (_) {
      try { layer.openPopup(); } catch (_) {}
    }
    if (onClick) onClick(p);
  });
}

/** 重繪後打開指定 segment 的 popup（點擊資訊） */
function openFocusPopup(map, segmentId) {
  if (!map || !segmentId || !map._ykLayers) return;
  const hit = map._ykLayers.find(
    (l) => l && l._ykSid === segmentId && typeof l.openPopup === "function" && l instanceof L.CircleMarker
  ) || map._ykLayers.find(
    (l) => l && l._ykSid === segmentId && typeof l.openPopup === "function"
  );
  if (!hit) return;
  setTimeout(() => {
    try { hit.bringToFront(); } catch (_) {}
    try { hit.openPopup(); } catch (_) {}
  }, 180);
}

function clearBudgetHighlights(map) {
  if (!map) return;
  (map._ykBudgetLayers || []).forEach((l) => {
    try { map.removeLayer(l); } catch (_) {}
  });
  map._ykBudgetLayers = [];
}

/** 預算包路段：綠色外環／粗線（不蓋點擊） */
function renderBudgetHighlights(map, budgetIds, points) {
  clearBudgetHighlights(map);
  if (!map || !budgetIds || !budgetIds.size) return;
  const list = (points || []).filter((p) => p && budgetIds.has(p.segment_id));
  list.forEach((p) => {
    const coords = Array.isArray(p.coords) ? p.coords : [];
    if (coords.length >= 2) {
      const line = L.polyline(coords, {
        color: "#059669",
        weight: 10,
        opacity: 0.38,
        interactive: false,
        lineCap: "round",
        lineJoin: "round",
      }).addTo(map);
      map._ykBudgetLayers.push(line);
    }
    if (p.lat != null && p.lon != null) {
      const ring = L.circleMarker([p.lat, p.lon], {
        radius: 15,
        color: "#047857",
        fillColor: "#10b981",
        fillOpacity: 0.18,
        weight: 3,
        interactive: false,
      }).addTo(map);
      map._ykBudgetLayers.push(ring);
    }
  });
}

/** 只畫地圖＋點／線（不要熱力光暈）。opts.sizeMode: large|small（並圖）；opts.budgetIds: Set */
function renderHeatPoints(map, points, layer, onClick, focusId, opts) {
  clearBudgetHighlights(map);
  clearMapLayers(map);
  map._ykLayers = [];
  map._ykZoomables = [];
  const sizeMode = (opts && opts.sizeMode) || "large";
  const budgetIds = (opts && opts.budgetIds) || null;
  const spec = pointSizeSpec(sizeMode);
  map._ykSizeMode = sizeMode;

  const list = (points || []).filter((p) => p.lat != null && p.lon != null);
  const markerLayers = [];
  const isSmall = sizeMode === "small";

  // 第一遍：只畫路段線（避免蓋住可點的中心點）
  list.forEach((p) => {
    const coords = Array.isArray(p.coords) ? p.coords : [];
    if (coords.length < 2) return;
    const intensity = Math.max(0.05, Math.min(1, Number(p.intensity) || 0));
    const focused = focusId && p.segment_id === focusId;
    const inBudget = !!(budgetIds && budgetIds.has(p.segment_id));
    const col = p.color || (p.is_missed ? "#d62728" : colorFor(intensity, layer));
    const tip = `${p.is_missed ? "【漏網】" : ""}${inBudget ? "【預算】" : ""}${p.name}｜${p.value_col}=${Number(p.value).toFixed(["r", "r_hsm"].includes(p.value_col) ? 3 : 0)}`;
    const popRole = String(layer || "").startsWith("114") ? "real" : "pred";
    const popup = simpleMapPopup(p, { role: popRole, layer, inBudget });
    const isCount = String(p.value_col || "").startsWith("y_");
    const val = Number(p.value) || 0;
    const weight = isSmall
      ? focused
        ? 6
        : p.is_missed
          ? 4
          : isCount
            ? 2 + Math.min(5, val * 0.3)
            : 2.5
      : focused
        ? 10
        : p.is_missed
          ? 7
          : isCount
            ? 3 + Math.min(10, val * 0.55)
            : 4;
    const line = L.polyline(coords, {
      color: col,
      weight,
      opacity: 0.88,
      lineCap: "round",
      lineJoin: "round",
      interactive: true,
    }).addTo(map);
    _bindFeatureClick(line, p, popup, tip, onClick);
    map._ykLayers.push(line);
    map._ykZoomables.push({
      kind: "line",
      layer: line,
      baseWeight: weight,
      minWeight: isSmall ? 1.2 : 3,
    });
    if (focused) {
      const ring = L.polyline(coords, {
        color: "#111",
        weight: weight + (isSmall ? 2 : 4),
        opacity: 0.3,
        interactive: false,
      }).addTo(map);
      map._ykLayers.push(ring);
    }
  });

  // 第二遍：中心大點一律在最上層（保證點擊出資訊）
  list.forEach((p) => {
    const intensity = Math.max(0.05, Math.min(1, Number(p.intensity) || 0));
    const focused = focusId && p.segment_id === focusId;
    const inBudget = !!(budgetIds && budgetIds.has(p.segment_id));
    const col = p.color || (p.is_missed ? "#d62728" : colorFor(intensity, layer));
    const tip = `${p.is_missed ? "【漏網】" : ""}${inBudget ? "【預算】" : ""}${p.name}｜${p.value_col}=${Number(p.value).toFixed(["r", "r_hsm"].includes(p.value_col) ? 3 : 0)}`;
    const popRole2 = String(layer || "").startsWith("114") ? "real" : "pred";
    const popup = simpleMapPopup(p, { role: popRole2, layer, inBudget });
    const rad = ykPointRadius(p, { focused, sizeMode });
    const pt = L.circleMarker([p.lat, p.lon], {
      radius: rad,
      color: focused ? "#111" : inBudget ? "#047857" : col,
      fillColor: col,
      fillOpacity: 0.92,
      weight: focused || p.is_missed || inBudget ? 3 : 2,
      opacity: 1,
      interactive: true,
      bubblingMouseEvents: false,
    }).addTo(map);
    _bindFeatureClick(pt, p, popup, tip, onClick);
    map._ykLayers.push(pt);
    markerLayers.push(pt);
    map._ykZoomables.push({
      kind: "marker",
      layer: pt,
      baseRadius: rad,
      fixedRadius: !!(focused || p.is_missed || inBudget),
      minRadius: spec.zoomFloor,
      fillOpacity: 0.92,
      strokeOpacity: 1,
      weight: focused || p.is_missed || inBudget ? (isSmall ? 2 : 3) : isSmall ? 1.5 : 2,
    });
  });

  markerLayers.forEach((m) => {
    try { m.bringToFront(); } catch (_) {}
  });
  if (budgetIds && budgetIds.size) renderBudgetHighlights(map, budgetIds, list);
  bindZoomScaling(map);
  bindNearestClick(map, list, onClick);
}

/** 使用者匯入疊加：事故（橙）／施工（藍）。opts.showAccidents / showConstruction 預設 true */
function renderUserOverlays(map, accidents, construction, opts) {
  if (!map) return;
  if (!map._ykLayers) map._ykLayers = [];
  const o = opts || {};
  const showA = o.showAccidents !== false;
  const showC = o.showConstruction !== false;
  if (showA) {
    (accidents || []).forEach((p) => {
      if (p.lat == null || p.lon == null) return;
      const tip = `匯入事故｜${p.date || ""} ${p.type || ""} ${p.note || ""}`.trim();
      const m = L.circleMarker([p.lat, p.lon], {
        radius: 7,
        color: "#9a3412",
        fillColor: "#f97316",
        fillOpacity: 0.9,
        weight: 2,
      }).addTo(map);
      m.bindTooltip(tip);
      m.bindPopup(`<b>匯入事故</b><br>${tip}`);
      map._ykLayers.push(m);
    });
  }
  if (showC) {
    (construction || []).forEach((p) => {
      if (p.lat == null || p.lon == null) return;
      const tip = `匯入施工｜${p.road || ""} ${p.treatment || ""}`.trim();
      const m = L.circleMarker([p.lat, p.lon], {
        radius: 8,
        color: "#1e3a8a",
        fillColor: "#3b82f6",
        fillOpacity: 0.9,
        weight: 2,
      }).addTo(map);
      m.bindTooltip(tip);
      m.bindPopup(`<b>匯入施工</b><br>${tip}<br>成本：${p.cost || "—"}`);
      map._ykLayers.push(m);
    });
  }
}

/** 點到空白處時吸附最近風險點（降低「點不到」） */
function bindNearestClick(map, points, onClick) {
  if (!map || !onClick) return;
  if (map._ykNearestHandler) {
    try { map.off("click", map._ykNearestHandler); } catch (_) {}
  }
  map._ykPointIndex = (points || []).filter((p) => p && p.lat != null && p.lon != null && p.segment_id);
  map._ykNearestHandler = (e) => {
    const pts = map._ykPointIndex || [];
    if (!pts.length || !e || !e.latlng) return;
    const clickPt = map.latLngToContainerPoint(e.latlng);
    let best = null;
    let bestPx = 1e18;
    pts.forEach((p) => {
      const pt = map.latLngToContainerPoint([p.lat, p.lon]);
      const d = clickPt.distanceTo(pt);
      if (d < bestPx) {
        bestPx = d;
        best = p;
      }
    });
    // 點在標記附近 28px 內才吸附（含略偏的點擊）
    if (!best || bestPx > 28) return;
    openFocusPopup(map, best.segment_id);
    onClick(best);
  };
  map.on("click", map._ykNearestHandler);
}

function escHtml(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/** 假車流：只畫有事故的點＋點對點連線流動。opts.sizeMode 對齊 01 頁大／小圖 */
function renderFlowPoints(map, payload, onClick, opts) {
  // 重畫前記住已開的 popup，畫完再開回，減少資訊閃一下消失
  const keepSid =
    (opts && opts.keepPopupSid) ||
    (map && map._popup && map._popup._source && map._popup._source._ykSid) ||
    null;
  try { map.closePopup(); } catch (_) {}
  clearMapLayers(map);
  map._ykLayers = [];
  map._ykAnim = [];
  map._ykZoomables = [];
  const sizeMode = (opts && opts.sizeMode) || "flow";
  const phase = (opts && opts.phase) || (payload && payload.phase) || "before";
  const isAfter = phase === "after";
  const spec = pointSizeSpec(sizeMode);
  const isSmall = sizeMode === "small" || sizeMode === "flow";
  map._ykSizeMode = sizeMode;
  map._ykFlowPhase = phase;
  // 相容：可傳 {points, links} 或純 points 陣列
  const points = Array.isArray(payload) ? payload : (payload && payload.points) || [];
  const links = Array.isArray(payload) ? [] : (payload && payload.links) || [];
  const byId = {};
  points.forEach((p) => {
    if (p && p.segment_id) byId[String(p.segment_id)] = p;
  });
  // 施工後流動較快、線較細順；施工前較慢、較粗壅
  const speedMul = isAfter ? 1.65 : 0.78;
  const weightMul = isAfter ? 0.82 : 1.12;
  const baseOpacity = isAfter ? 0.22 : 0.32;
  const dashOpacity = isAfter ? 0.95 : 0.88;

  // 先畫連線（動態流動）
  links.forEach((lk) => {
    const coords = Array.isArray(lk.coords) ? lk.coords : [];
    if (coords.length < 2) return;
    const col = lk.color || "#888";
    const cong = Math.max(0, Math.min(1, Number(lk.cong) || 0));
    const weight = (lk.weight || (2 + Math.round(4 * cong))) * weightMul;
    const lw = isSmall ? Math.max(1.2, weight * 0.45) : Math.max(1.5, weight * 0.55);
    const base = L.polyline(coords, {
      color: col,
      weight: lw,
      opacity: baseOpacity,
      lineCap: "round",
      interactive: false,
    }).addTo(map);
    map._ykLayers.push(base);
    const dash = L.polyline(coords, {
      color: col,
      weight: Math.max(isSmall ? 1.5 : 2, weight - 1),
      opacity: dashOpacity,
      dashArray: isAfter ? (isSmall ? "8 18" : "12 22") : (isSmall ? "10 22" : "14 28"),
      lineCap: "round",
      className: "flow-antpath",
      interactive: false, // 點選只走圓點，避免連線點擊觸發重繪閃退
    }).addTo(map);
    dash._ykFlowSpeed = (0.55 + (1 - cong) * 1.8) * speedMul;
    dash._ykFlowPeriod = isAfter ? 52 : 72;
    dash._ykOff = Math.random() * 40;
    map._ykAnim.push(dash);
    map._ykLayers.push(dash);
    map._ykZoomables.push({
      kind: "line",
      layer: dash,
      baseWeight: Math.max(isSmall ? 1.5 : 2, weight - 1),
      minWeight: isSmall ? 1.0 : 1.2,
    });
  });

  // 再畫有事故的點（點徑規格與 01 頁相同）
  points.forEach((p) => {
    if (p.lat == null || p.lon == null) return;
    const crashes = Number(p.y_train || 0) + Number(p.y_114 || 0) + Number(p.y_112 || 0) + Number(p.y_113 || 0);
    if (!p.selected && !p.has_crash && crashes <= 0) return;
    const col = p.color || "#888";
    const tip = `${p.name || ""}｜${p.cong_label || ""}｜事故 ${p.y_train ?? crashes}｜q=${p.q ?? "—"}`;
    const crashVal = Math.max(Number(p.y_train) || 0, Number(p.y_114) || 0, Number(p.y_112) || 0, Number(p.y_113) || 0, 1);
    const baseRad = ykPointRadius(p, {
      focused: !!p.selected,
      selectedIsFocus: true,
      hasLine: false,
      isCount: true,
      value: crashVal,
      sizeMode,
    });
    const pt = L.circleMarker([p.lat, p.lon], {
      radius: baseRad,
      color: p.selected ? "#111" : col,
      fillColor: p.selected ? "#2ca02c" : col,
      fillOpacity: 0.92,
      weight: p.selected ? (isSmall ? 2 : 3) : isSmall ? 1.5 : 2,
      interactive: true,
      bubblingMouseEvents: false,
    }).addTo(map);
    pt._ykSid = p.segment_id;
    // 詳情只走下方資訊欄；不開 popup，避免「建議改動」先閃再換成施工後內容
    pt.bindTooltip(tip, { sticky: true, direction: "top", opacity: 0.95 });
    if (onClick) {
      pt.on("click", (e) => {
        try { L.DomEvent.stopPropagation(e); } catch (_) {}
        try { L.DomEvent.preventDefault(e); } catch (_) {}
        try { map.closePopup(); } catch (_) {}
        const hit = p;
        try { onClick(hit); } catch (err) { console.error(err); }
      });
    }
    map._ykLayers.push(pt);
    map._ykZoomables.push({
      kind: "marker",
      layer: pt,
      baseRadius: baseRad,
      fixedRadius: !!p.selected,
      minRadius: spec.zoomFloor,
      fillOpacity: 0.92,
      strokeOpacity: 1,
      weight: p.selected ? (isSmall ? 2 : 3) : isSmall ? 1.5 : 2,
    });
  });
  bindZoomScaling(map);
  startFlowAnim(map);
  // flow 圖不重開 popup（詳情在 roadCard）；keepSid 僅供呼叫端保留焦點
  void keepSid;
}

function flowLegendHtml(opts) {
  const sizeMode = (opts && opts.sizeMode) || "large";
  const phase = (opts && opts.phase) || "before";
  const isAfter = phase === "after";
  const isSmall = sizeMode === "small";
  const sizeNote = isSmall
    ? "小圖(並圖)：低5–6／高約12｜焦點10｜漏網8"
    : "大圖：一般8｜件數8–16（8+min(8,件×0.4)）｜焦點12｜漏網10｜遠距≥7";
  const cls = isSmall ? "legend legend-sm" : "legend";
  const phaseNote = isAfter
    ? "施工後：壅塞下降｜虛線流動較快"
    : "施工前：壅塞較高｜虛線流動較慢";
  return `<div class="${cls}"><b>假車流圖例｜${isAfter ? "施工後" : "施工前"}${isSmall ? "｜小圖" : ""}</b><br>
    <span class="swatch" style="background:#2ca02c"></span>已選建設<br>
    <span class="swatch" style="background:#74c476"></span>順暢<br>
    <span class="swatch" style="background:#fdae6b"></span>緩行<br>
    <span class="swatch" style="background:#e31a1c"></span>壅塞<br>
    <small>${phaseNote}<br>只標有事故的點｜${sizeNote}</small></div>`;
}

function legendHtml(layer, opts) {
  const key = layerKey(layer);
  const pal = PALETTE[key];
  const sizeMode = (opts && opts.sizeMode) || "large";
  const isSmall = sizeMode === "small";
  const isRhsm = String(layer || "").includes("年化") || String(layer || "").includes("r_hsm");
  const nAcc = (opts && opts.nAccidents) || 0;
  const nCon = (opts && opts.nConstruction) || 0;
  const sizeNote = isSmall
    ? "小圖(並圖)：低5–6／高約12｜焦點10｜漏網8"
    : "大圖：一般8｜件數8–16（8+min(8,件×0.4)）｜焦點12｜漏網10｜遠距≥7";
  const overlayBits = [];
  if (nAcc > 0) overlayBits.push(`<span class="swatch" style="background:#f97316"></span>匯入事故 ${nAcc}`);
  if (nCon > 0) overlayBits.push(`<span class="swatch" style="background:#3b82f6"></span>匯入施工 ${nCon}`);
  const overlayHtml = overlayBits.length ? `<br>${overlayBits.join("<br>")}` : "";
  if (key === "model") {
    const cls = isSmall ? "legend legend-sm" : "legend";
    const title = isRhsm ? "年化風險 r_hsm" : "模型預期風險";
    const metric = isRhsm ? "色階＝r_hsm（HSM 年化）" : "色階＝legacy r；預算Δ＝HSM 年化";
    if (isSmall) {
      return `<div class="${cls}"><b>圖例｜112–113 預測｜小圖</b><br>
        <span class="swatch" style="background:#d62728"></span>漏網<br>
        <span class="swatch" style="background:#ff7f0e"></span>模型有・熱點無<br>
        <span class="swatch" style="background:#10b981"></span>預算包<br>
        <span class="swatch" style="background:${pal[4]}"></span>高<br>
        <span class="swatch" style="background:${pal[0]}"></span>其他<br>
        <small>${metric}｜${sizeNote}</small>${overlayHtml}</div>`;
    }
    return `<div class="${cls}"><b>圖例｜${title}</b><br>
      <span class="swatch" style="background:#d62728"></span>漏網／落差熱點<br>
      <span class="swatch" style="background:#ff7f0e"></span>模型有・件數熱點無<br>
      <span class="swatch" style="background:#10b981"></span>本檔預算已入選<br>
      <span class="swatch" style="background:${pal[4]}"></span>風險很高<br>
      <span class="swatch" style="background:${pal[3]}"></span>風險偏高<br>
      <span class="swatch" style="background:${pal[2]}"></span>風險中高<br>
      <span class="swatch" style="background:${pal[0]}"></span>其他顯示地點<br>
      <small>${metric}｜${sizeNote}</small>${overlayHtml}</div>`;
  }
  const title =
    key === "112" ? "112 年真實件數" : key === "113" ? "113 年真實件數" : "114 年真實件數";
  const tone =
    key === "112" ? "綠＝件數" : key === "113" ? "藍＝件數" : "洋紅＝件數";
  if (isSmall) {
    return `<div class="legend legend-sm"><b>圖例｜${title}｜小圖</b><br>
      <span class="swatch" style="background:#d62728"></span>漏網8px<br>
      <span class="swatch" style="background:#10b981"></span>預算包<br>
      <span class="swatch" style="background:${pal[4]}"></span>高≈12<br>
      <span class="swatch" style="background:${pal[0]}"></span>低5–6<br>
      <small>${tone}｜${sizeNote}</small>${overlayHtml}</div>`;
  }
  return `<div class="legend"><b>圖例｜${title}</b><br>
    <span class="swatch" style="background:#d62728"></span>漏網 10px<br>
    <span class="swatch" style="background:#10b981"></span>本檔預算已入選<br>
    <span class="swatch" style="background:${pal[4]}"></span>很高<br>
    <span class="swatch" style="background:${pal[3]}"></span>偏高<br>
    <span class="swatch" style="background:${pal[2]}"></span>中高<br>
    <span class="swatch" style="background:${pal[1]}"></span>中等<br>
    <span class="swatch" style="background:${pal[0]}"></span>較少<br>
    <small>${tone}｜${sizeNote}</small>${overlayHtml}</div>`;
}
