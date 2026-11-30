(() => {
  let map, map112, map113, legendCtrl, meta, focusId = null, lastPoints = [];
  let yearPts112 = [];
  let yearPts113 = [];
  let yearFocusId = null;
  let lastBudgetIds = new Set();
  let lastOverlay = { accidents: [], construction: [] };

  function qs() {
    const layer = document.getElementById("layer").value;
    const safe = String(layer).startsWith("114") ? "模型預期風險" : layer;
    if (safe !== layer) document.getElementById("layer").value = safe;
    const p = new URLSearchParams({
      layer: safe,
      ped: document.getElementById("f_ped").checked,
      moto: document.getElementById("f_moto").checked,
      night: document.getElementById("f_night").checked,
      school: document.getElementById("f_school").checked,
      ix: document.getElementById("f_ix").checked,
      seg: document.getElementById("f_seg").checked,
      limit: 220,
    });
    return p.toString();
  }

  function areaLabel() {
    return placeScope() || "本區";
  }

  /** 專案匯入／計算的縣市＋行政區（例：臺北市中山區） */
  function placeScope() {
    if (!meta) return "";
    const city = String(
      (meta.city && (meta.city.label || meta.city.id)) ||
        (meta.project && meta.project.city_label) ||
        ""
    ).trim();
    let dist = String(
      meta.district || (meta.project && meta.project.district) || ""
    ).trim();
    const focus = String(
      meta.focus_label || (meta.city && meta.city.focus_label) || ""
    )
      .replace(/（[^）]*）/g, "")
      .replace(/\([^)]*\)/g, "")
      .trim();
    if (!dist && focus) {
      const parts = focus.split(/[／/]/).map((s) => s.trim()).filter(Boolean);
      dist = parts.length > 1 ? parts[parts.length - 1] : parts[0] || "";
      if (city && dist === city) dist = "";
    }
    if (city && dist) {
      if (city.includes(dist)) return city;
      if (dist.includes(city)) return dist;
      return `${city}${dist}`;
    }
    if (focus) return focus.replace(/[／/]/g, "");
    return city || dist || "";
  }

  function mapTitleText() {
    const scope = placeScope() || "本區";
    const layer = document.getElementById("layer")?.value || "";
    if (String(layer).includes("年化") || String(layer).includes("r_hsm")) {
      return `${scope}交通風險地圖｜年化風險 r_hsm（HSM）`;
    }
    if (String(layer).startsWith("112") || String(layer).startsWith("113")) {
      return `${scope}交通風險地圖｜${layer}`;
    }
    return `${scope}交通風險地圖｜模型預期風險（legacy r）`;
  }

  function paintMapCaptureChip() {
    const el = document.getElementById("mapCaptureChip");
    if (!el) return;
    const c = (meta && meta.capture) || {};
    el.innerHTML =
      `Capture@10%：模型 <b>${pct(c.Capture_model_10pct, 1)}</b>` +
      `｜熱點 <b>${pct(c.Capture_hotspot113_10pct, 1)}</b>` +
      `｜隨機 <b>${pct(c.Capture_random_10pct_mean, 1)}</b>` +
      ` <span class="muted">（前 10% 能涵蓋答案年多少事故；愈高愈會抓對地方）</span>`;
  }

  function overlayOpts() {
    return {
      showAccidents: document.getElementById("ov_acc")?.checked !== false,
      showConstruction: document.getElementById("ov_con")?.checked !== false,
    };
  }

  async function runDemoBudget5000() {
    const bud = document.getElementById("budget");
    if (bud) {
      bud.value = "5000";
      syncBudgetLabel();
    }
    await refreshBudget();
    const table = document.getElementById("budgetTable");
    if (table) table.scrollIntoView({ behavior: "smooth", block: "start" });
    if (map && lastBudgetIds.size) {
      renderBudgetHighlights(map, lastBudgetIds, lastPoints);
    }
  }

  function pct(x, dig = 4) {
    return `${((Number(x) || 0) * 100).toFixed(dig)}%`;
  }

  function num(x, dig = 4) {
    const n = Number(x);
    return Number.isFinite(n) ? n.toFixed(dig) : "—";
  }

  function schemeHtml(improve) {
    if (!improve) return "—";
    const steps = improve.steps || [];
    const fx = improve.formula || {};
    const formulas = fx.formulas || {};
    let html = "";
    if (steps.length) {
      html += `<ol class="scheme-steps">${steps.map((s) => `<li>${s}</li>`).join("")}</ol>`;
    } else {
      html += `<p>${improve.scheme || improve.plan || improve.short || "—"}</p>`;
    }
    if (formulas.EB) {
      html += `<div class="info-box" style="margin-top:0.6rem">
        <p style="margin:0 0 0.35rem"><b>即時公式運算（本點）</b></p>
        <ul style="margin:0;padding-left:1.1rem">
          <li><code>${formulas.w || ""}</code></li>
          <li><code>${formulas.EB}</code></li>
          <li><code>${formulas.PSI || ""}</code></li>
          <li><code>${formulas.r || ""}</code></li>
          <li><code>${formulas.CMF || ""}</code></li>
          <li><code>${formulas.delta || ""}</code></li>
        </ul>
      </div>`;
    }
    return html;
  }

  function paintMissed(m) {
    if (!m) return;
    document.getElementById("missedBox").innerHTML = `
      <div class="metric">
        <div class="k">漏網主案例</div>
        <div class="v" style="font-size:1.05rem">${m.place || meta?.missed?.place || "漏網案例"}</div>
        <p class="muted" style="margin-top:0.35rem">訓練期 ${m.y_train ?? "—"} 件｜機車 ${m.pct_motorcycle}%｜無號誌 ${m.pct_no_signal}%</p>
      </div>`;
    document.querySelectorAll("#panelMap details > summary").forEach((el) => {
      if (/漏網/.test(el.textContent || "")) {
        el.innerHTML = `<b>漏網主案例｜${m.place || "—"}</b>`;
      }
    });
    const card = m.card || {};
    document.getElementById("missedMain").innerHTML = `
      <p><span class="chip magenta">漏網</span> <b>${m.place}</b>（${m.segment_id || ""}）</p>
      <p>${m.story || ""}</p>
      <p><b>訓練期：</b>112 年 ${card.y_112 ?? m.y_112 ?? "—"} 件｜113 年 ${card.y_113 ?? m.y_113} 件｜EB ${m.eb}</p>
      <p><b>排序落差：</b>模型排名 ${m.rank_model ?? "—"}｜113 熱點排名 ${m.rank_hot ?? "—"}（熱點未進前 10%）</p>
      <p><b>可能原因：</b>${card.reasons_text || `機車相關約 ${m.pct_motorcycle}%`}</p>
      <p><b>具體建議更改方案：</b></p>${schemeHtml(card.improve)}
      <p class="muted">${m.rule || "本頁只用 112–113；答案年回測見版面②。"}</p>`;
    const common = m.common_features || {};
    const tb = document.querySelector("#missedCases tbody");
    const rows = m.cases || [];
    tb.innerHTML = rows.map((c, i) => `
      <tr data-sid="${c.segment_id || ""}" style="cursor:pointer">
        <td>${i + 1}</td>
        <td>${c.place}${i === 0 ? ' <span class="chip magenta">主</span>' : ""}</td>
        <td>${c.y_train ?? ((c.y_112 || 0) + (c.y_113 || 0))}</td>
        <td>${c.pct_motorcycle}</td>
        <td>${c.pct_no_signal}</td>
        <td>${c.rank_model ?? "—"}</td>
        <td>${c.rank_hot ?? "—"}</td>
      </tr>`).join("") +
      (common.mean_pct_motorcycle != null
        ? `<tr><td colspan="7" class="muted">共同傾向：機車 ${common.mean_pct_motorcycle}、無號誌 ${common.mean_pct_no_signal}（相關非因果）</td></tr>`
        : "");
    tb.querySelectorAll("tr[data-sid]").forEach((tr) => {
      tr.addEventListener("click", () => {
        const sid = tr.getAttribute("data-sid");
        if (!sid) return;
        focusId = sid;
        document.getElementById("place").value = sid;
        loadDetail(sid, { pan: false }).catch(console.error);
        refreshMap().catch(console.error);
      });
    });

    const docs = document.getElementById("docsMissed");
    docs.innerHTML = rows.slice(0, 5).map((c, i) =>
      `<p><b>${i + 1}. ${c.place}</b> — 訓練期約 ${c.y_train ?? ((c.y_112 || 0) + (c.y_113 || 0))} 件；可能偏向機車 ${c.pct_motorcycle}%、無號誌 ${c.pct_no_signal}%。</p>`
    ).join("") +
      (common.mean_pct_motorcycle != null
        ? `<p class="muted">共同傾向：機車 ${common.mean_pct_motorcycle}、無號誌 ${common.mean_pct_no_signal}（相關非因果）</p>`
        : "");
  }

  function paintSideCapture() {
    const c = meta.capture || {};
    const m = meta.metrics || {};
    const ebM = m.eb_vs_y114 || {};
    document.getElementById("sideCapture").innerHTML = `
      <p class="muted" style="margin:0 0 0.35rem">Capture＝依風險排前 k% 的地點，能涵蓋答案年多少事故；愈高＝愈會抓對地方。</p>
      <div class="metric"><div class="k">Capture@10% 模型</div><div class="v">${pct(c.Capture_model_10pct)}</div></div>
      <div class="metric"><div class="k">Capture@10% 熱點</div><div class="v">${pct(c.Capture_hotspot113_10pct)}</div></div>
      <div class="metric"><div class="k">隨機基準@10%</div><div class="v">${pct(c.Capture_random_10pct_mean)}</div></div>
      <div class="metric"><div class="k">路長覆蓋@10%</div><div class="v">${pct(c.length_coverage_model_10pct)}</div></div>
      <p class="muted">@20% ${pct(c.Capture_model_20pct)}｜@30% ${pct(c.Capture_model_30pct)}</p>
      <p class="muted">@10% 抓住 ${c.Capture_model_10pct_cases ?? "—"}／${c.y114_total ?? "—"} 件</p>
      <p class="muted">AccHR@10% ${(() => { const a = (m.AccHR_by_eb || {}).AccHR_10pct; return a ? pct(a.rate) : "—"; })()}（前10%裡有事故的單元占比）｜Spearman ρ ${num((m.spearman_eb_y114 || {}).rho, 4)}（EB 與 114 排序相關）</p>
      <p class="muted">年化 EB vs 114｜MAE ${num(ebM.MAE, 4)}｜RMSE ${num(ebM.RMSE, 4)}（HSM 多期後÷Y；預測件數誤差）</p>
      <p class="muted">漏網：${meta.missed?.place || "—"}</p>`;
  }

  async function loadDocs() {
    const cap = await api("/api/capture");
    const h = cap.human || {};
    const metrics = await api("/api/metrics");
    const formulas = metrics.formulas || {};
    document.getElementById("docsHuman").innerHTML = `
      <ul>
        <li><b>模型前 10% 地點</b>約抓住答案年事故的 <b>${pct(h.model_10)}</b>
         （${(cap.capture || {}).Capture_model_10pct_cases ?? "—"}／${(cap.capture || {}).y114_total ?? "—"} 件）</li>
        <li><b>只看 113 熱點</b>約抓住 <b>${pct(h.hot_10)}</b></li>
        <li><b>隨機選 10%</b>大約只有 <b>${pct(h.rand_10)}</b>（基準線）</li>
        <li>前 10% 地點約占道路總長 <b>${pct(h.len_10)}</b></li>
        <li>@20%／@30%：<b>${pct(h.model_20)}</b>／<b>${pct(h.model_30)}</b></li>
      </ul>
      <p class="muted">${cap.note || ""}</p>
      <div class="info-box">
        <p style="margin:0 0 0.35rem"><b>即時公式定義</b></p>
        <ul style="margin:0;padding-left:1.1rem">
          <li><code>${formulas.EB || "EB = w·μ+(1−w)·y_train"}</code></li>
          <li><code>${formulas.PSI || "PSI = EB−μ"}</code></li>
          <li><code>${formulas.r || "r = EB/L"}</code></li>
          <li><code>${formulas["Capture@k"] || "Capture@k"}</code></li>
          <li><code>${formulas.CMF || "μ_after = EB·(1−p+p·CMF)"}</code></li>
        </ul>
        <p class="muted" style="margin:0.4rem 0 0">年化 EB vs 114｜MAE ${num((metrics.eb_vs_y114 || {}).MAE, 4)}｜RMSE ${num((metrics.eb_vs_y114 || {}).RMSE, 4)}｜PoissonDev ${num((metrics.eb_vs_y114 || {}).poisson_deviance, 4)}</p>
        <p class="muted" style="margin:0.2rem 0 0">舊混期 EB｜MAE ${num((metrics.eb_legacy_vs_y114 || {}).MAE, 4)}｜RMSE ${num((metrics.eb_legacy_vs_y114 || {}).RMSE, 4)}</p>
        <p class="muted" style="margin:0.2rem 0 0">NB vs 114｜MAE ${num((metrics.nb_vs_y114 || {}).MAE, 4)}｜RMSE ${num((metrics.nb_vs_y114 || {}).RMSE, 4)}｜來源 ${metrics.source || "live"}</p>
        <p class="muted" style="margin:0.2rem 0 0">${metrics.period_note || ""}</p>
        ${(() => {
          const cal = metrics.calibration_by_eb_decile || [];
          const sp = metrics.spearman_eb_y114 || {};
          const under = metrics.top_underpredictions || [];
          let html = "";
          if (cal.length) {
            const lo = cal[0]; const hi = cal[cal.length - 1];
            html += `<p class="muted" style="margin:0.35rem 0 0">校正（EB 十分位→114）：D1 EB ${num(lo.eb_mean, 3)}／114 ${num(lo.y114_mean, 3)} → D10 EB ${num(hi.eb_mean, 3)}／114 ${num(hi.y114_mean, 3)}`;
            if (sp.rho != null) html += `｜Spearman ρ=${num(sp.rho, 4)}`;
            html += `</p>`;
          }
          if (under.length) {
            const u = under[0];
            html += `<p class="muted" style="margin:0.25rem 0 0">最大低估例：${u.name || u.segment_id}（訓練 ${u.y_train}→114 ${u.y_114}，EB ${num(u.eb, 3)}，殘差 ${num(u.resid, 3)}）— ${metrics.underprediction_note || "訓練期近零時 EB 無法預知突變"}</p>`;
          }
          const over = metrics.top_overpredictions || [];
          if (over.length) {
            const o = over[0];
            html += `<p class="muted" style="margin:0.25rem 0 0">高估／假陽性例：${o.name || o.segment_id}（訓練 ${o.y_train}、EB ${num(o.eb, 3)}、114=0）｜前5%且114=0 共 ${metrics.overprediction_n_top5pct_zero114 ?? "—"} 處（需現場複核）</p>`;
          }
          const achr = (metrics.AccHR_by_eb || {}).AccHR_10pct;
          if (achr) {
            html += `<p class="muted" style="margin:0.25rem 0 0">AccHR@10%（前10%中答案年有事故之單元占比）：${pct(achr.rate)}（${achr.hits}/${achr.n_units}）— 與 Capture 件數涵蓋互補</p>`;
          }
          const sc = metrics.screening_compare || {};
          if (sc.Capture_PSI_10pct != null) {
            html += `<p class="muted" style="margin:0.25rem 0 0">篩選對照@10%：r 排序 Capture ${pct(sc.Capture_r_10pct)}｜PSI 排序 ${pct(sc.Capture_PSI_10pct)}｜重疊 ${pct(sc.overlap_r_psi_10pct)} — ${metrics.screening_note || ""}</p>`;
          }
          const fac = metrics.Capture_by_facility || {};
          if (fac.intersection || fac.segment) {
            const ix = fac.intersection || {};
            const sg = fac.segment || {};
            html += `<p class="muted" style="margin:0.25rem 0 0">分設施 Capture@10%：路口 ${ix.Capture_r_10pct != null ? pct(ix.Capture_r_10pct) : "—"}（${ix.Capture_r_10pct_cases ?? "—"}／${ix.y114_total ?? "—"}）｜路段 ${sg.Capture_r_10pct != null ? pct(sg.Capture_r_10pct) : "—"}（${sg.Capture_r_10pct_cases ?? "—"}／${sg.y114_total ?? "—"}）— ${metrics.facility_note || ""}</p>`;
          }
          const sev = metrics.severity_Capture_r_10pct;
          if (sev) {
            html += `<p class="muted" style="margin:0.25rem 0 0">嚴重度 Capture@10%：${pct(sev.rate)}（${sev.captured}/${sev.total}）— ${metrics.severity_note || ""}</p>`;
          }
          const fw = metrics.freeway_limitation;
          if (fw) {
            html += `<p class="muted" style="margin:0.25rem 0 0">高快速／聯外限制：n=${fw.n}｜Capture@10% ${fw.Capture_r_10pct != null ? pct(fw.Capture_r_10pct) : "—"}｜樣本不足 ${fw.sample_insufficient_n ?? "—"} — ${fw.note || ""}</p>`;
          }
          const urb = metrics.Capture_urban_excl_freeway_10pct;
          if (urb) {
            html += `<p class="muted" style="margin:0.25rem 0 0">市區（排除高快速）Capture@10%：${pct(urb.rate)}（${urb.captured}/${urb.y114_total}，n=${urb.n}）— ${urb.note || ""}</p>`;
          }
          const up = metrics.urban_prediction_vs_y114;
          if (up) {
            html += `<p class="muted" style="margin:0.25rem 0 0">市區預測誤差：MAE ${Number(up.MAE).toFixed(3)}｜RMSE ${Number(up.RMSE).toFixed(3)}｜Spearman ρ=${Number(up.spearman_rho).toFixed(3)}（n=${up.n}）</p>`;
          }
          const uachr = (metrics.urban_AccHR_by_eb || {}).AccHR_10pct;
          if (uachr) {
            html += `<p class="muted" style="margin:0.25rem 0 0">市區 AccHR@10%：${pct(uachr.rate)}（${uachr.hits}/${uachr.n_units}）— ${metrics.urban_AccHR_note || ""}</p>`;
          }
          const usc = metrics.urban_screening_compare;
          if (usc) {
            html += `<p class="muted" style="margin:0.25rem 0 0">市區篩選@10%：r Capture ${pct(usc.Capture_r_10pct)}｜PSI Capture ${pct(usc.Capture_PSI_10pct)}｜重疊 ${pct(usc.overlap_r_psi_10pct)}｜PSI&gt;0 ${pct(usc.psi_positive_share)}（${usc.psi_positive_n}/${usc.n}）— ${usc.note || ""}</p>`;
          }
          if (metrics.length_proxy_note) {
            html += `<p class="muted" style="margin:0.25rem 0 0">${metrics.length_proxy_note}</p>`;
          }
          return html;
        })()}
      </div>`;
    document.querySelector("#captureTable tbody").innerHTML = (cap.rows || []).map((r) => {
      const v = r["數值"];
      const shown = typeof v === "number" ? (v <= 1.5 ? pct(v) : num(v, 4)) : v;
      return `<tr><td>${r["項目"]}</td><td>${shown}</td></tr>`;
    }).join("");

    const sens = await api("/api/sensitivity");
    const at = sens.at_10pct || sens || {};
    document.getElementById("docsSens").innerHTML = `
      <ul>
        <li>EB 排序：${pct(at.EB_r)}</li>
        <li>112 熱點：${pct(at.hotspot_112)}</li>
        <li>113 熱點：${pct(at.hotspot_113)}</li>
        <li>純模型：${pct(at.pure_model)}</li>
        <li>純歷史：${pct(at.pure_history)}</li>
        <li>隨機：${pct(at.random)}</li>
      </ul>
      <p class="muted">${sens.note || "即時重算"}｜來源 ${sens.source || "live"}</p>`;
  }

  async function loadDetail(id, opts) {
    const o = opts || {};
    const doPan = o.pan !== false; // 點選／下拉都縮放到點附近（除非明確 pan:false）
    const d = await api(`/api/segment/${encodeURIComponent(id)}`);
    const missedId = meta?.missed?.segment_id;
    const isMissed = id === missedId;
    const insuf = Number(d.sample_insufficient) === 1;
    const kind = d.unit_type === "intersection" ? "交叉路口" : "路段";
    const cause = document.getElementById("detailCause");
    const improve = document.getElementById("detailImprove");

    if (insuf) {
      cause.innerHTML = `
        <div>${isMissed ? '<span class="chip magenta">漏網主案例</span> ' : ""}
          <span class="chip">${kind}</span> <b>${d.name}</b></div>
        <div class="error-box">此處訓練期事故偏少，資料不足以解讀原因或建議工法，請先現場勘查。</div>
        <p>訓練期（112／113）約 <b>${d.y_112 ?? 0}</b>／<b>${d.y_113 ?? 0}</b> 件。</p>
        <p><b>車禍事件原因</b></p>
        <p class="muted">樣本不足，暫不列型態占比解讀。</p>`;
      improve.innerHTML = `<p>暫不建議具體工項；優先現場確認視距、號誌與機車動線。</p>`;
    } else {
      const feats = (d.site_features || []).map((x) => `<li>${x}</li>`).join("");
      const fx = d.formula || (d.improve && d.improve.formula) || {};
      const causes = d.crash_causes || [];
      const causeLis = causes.length
        ? causes.map((c) => {
            const cases = c.approx_cases != null ? `約 ${c.approx_cases}/${c.y_train ?? d.y_train} 件` : "—";
            const excess = c.excess_pp != null && c.excess_pp > 0 ? `｜高於全市約 ${Number(c.excess_pp).toFixed(1)} pp` : "";
            return `<li><b>${c.label}</b>（${Number(c.pct).toFixed(1)}%，${cases}${excess}）
              <div class="cause-meta">${c.note || ""}</div></li>`;
          }).join("")
        : `<li class="muted">${d.reasons_text || "尚無足夠型態資料可列事件原因"}</li>`;
      cause.innerHTML = `
        <div>${isMissed ? '<span class="chip magenta">漏網主案例</span> ' : ""}
          <span class="chip">${kind}</span> <b>${d.name}</b></div>
        <ul>
          <li><b>訓練期真實（112／113）</b>：約 <b>${d.y_112}</b>／<b>${d.y_113}</b> 件（y_train=${d.y_train ?? (d.y_112 + d.y_113)}）</li>
          <li><b>相對風險</b>：約 ${d.pct_above_city}%（單位長度）</li>
          <li><b>即時預測</b>：μ=${num(d.mu_nb, 4)}｜EB=${num(d.eb, 4)}｜PSI=${num(d.psi, 4)}｜r=${num(d.r, 6)}</li>
          <li><b>CMF 預測</b>：μ_after=${num(d.mu_after, 4)}｜Δ=${num(d.delta, 4)}｜CMF=${d.cmf ?? "—"}｜p=${num(d.p_applicable, 4)}</li>
        </ul>
        <p><b>車禍事件原因</b></p>
        <ol class="cause-list">${causeLis}</ol>
        <p><b>現場特徵</b></p>
        <ul>${feats}</ul>
        ${fx.formulas ? `<p class="muted"><code>${fx.formulas.EB || ""}</code></p>` : ""}
        <p class="muted">本頁只用 112–113；公式為即時代入運算；答案年回測請看版面②。件數為占比×訓練期總件概估。</p>`;
      const imp = d.improve || {};
      const phases = imp.phases || {};
      const phaseHtml = Object.keys(phases).length
        ? `<ol class="scheme-steps">${Object.entries(phases).map(([k, v]) => `<li><b>${k}</b>：${String(v).replace(/^[①-⑦\d\.．\s]+/, "")}</li>`).join("")}</ol>`
        : schemeHtml(imp);
      improve.innerHTML = `
        <div class="success-box"><b>針對「${d.name}」的具體修改方案</b>
          ${d.treatment_short || imp.short ? `｜主工法：${d.treatment_short || imp.short}` : ""}
          ${imp.expected_delta != null ? `｜預期少 ${num(imp.expected_delta, 4)} 件` : ""}
          ${imp.cost_wan ? `｜成本約 ${imp.cost_wan} 萬` : ""}
        </div>
        <p>${imp.plan || d.action_plan || "—"}</p>
        ${phaseHtml}
        <p class="muted">${d.cmf_disclaimer || "依國外 CMF 模擬，僅作優先排序參考；需現場勘查後定案。"}</p>`;
    }

    focusId = id;
    const name = d.name || id;
    const backLbl = `回到全${areaLabel()}`;
    document.getElementById("focusCaption").textContent =
      doPan
        ? `目前放大：${name}｜點地圖其他點可切換；或按「${backLbl}」`
        : `已選：${name}｜地圖上為簡要說明，詳細資訊在地圖下方｜或按「${backLbl}」`;
    const fromPts = (lastPoints || []).find((p) => p.segment_id === id);
    if (doPan) {
      focusMapOn(map, {
        lat: d.lat,
        lon: d.lon,
        coords: (d.coords && d.coords.length ? d.coords : null) || (fromPts && fromPts.coords) || [],
      });
    }
    if (lastPoints.length) {
      // 同步簡化 popup 欄位
      lastPoints.forEach((pt) => {
        if (pt.segment_id === id) {
          pt.reasons_text = d.reasons_text || pt.reasons_text;
          pt.improve_short = (d.improve && d.improve.short) || d.treatment_short || pt.improve_short;
          pt.eb = d.eb;
          pt.r = d.r;
        }
      });
      renderHeatPoints(map, lastPoints, document.getElementById("layer").value, onMapClick, focusId, { sizeMode: "large" });
    }
    openFocusPopup(map, id);
  }

  function onMapClick(p) {
    if (!p || !p.segment_id) return;
    const sel = document.getElementById("place");
    if (sel) {
      const sid = String(p.segment_id);
      if (![...sel.options].some((o) => o.value === sid)) {
        sel.add(new Option(p.name || sid, sid));
      }
      sel.value = sid;
      sel.dispatchEvent(new Event("change"));
    }
    if (typeof window.agentSyncStatus === "function") window.agentSyncStatus();
    if (typeof window.agentPulseMaps === "function") window.agentPulseMaps();
    focusId = p.segment_id;
    // 立刻縮放到點附近，細節面板同步載入
    focusMapOn(map, p);
    const cause = document.getElementById("detailCause");
    const improve = document.getElementById("detailImprove");
    if (cause) {
      cause.classList.remove("muted");
      cause.innerHTML = `<div><span class="chip">${p.unit_type === "intersection" ? "交叉路口" : "路段"}</span> <b>${p.name || p.segment_id}</b></div>
        <p class="muted">載入詳細資訊中…</p>
        <ul>
          <li>訓練期 112／113：${p.y_112 ?? "—"}／${p.y_113 ?? "—"}</li>
          <li>可能原因：${p.reasons_text || "—"}</li>
        </ul>`;
    }
    if (improve) {
      improve.classList.remove("muted");
      improve.innerHTML = `<p>${p.improve_short || "載入具體建議更改方案中…"}</p>`;
    }
    document.getElementById("focusCaption").textContent =
      `目前放大：${p.name || p.segment_id}｜點其他點可切換；或按「回到全${areaLabel()}」`;
    loadDetail(p.segment_id, { pan: true }).catch((err) => {
      console.error(err);
      if (cause) cause.innerHTML = `<div class="error-box">載入詳情失敗：${String(err.message || err)}</div>`;
    });
  }

  function clearYearGhost(mapInst) {
    if (!mapInst || !mapInst._ykYearGhost) return;
    try { mapInst.removeLayer(mapInst._ykYearGhost); } catch (_) {}
    mapInst._ykYearGhost = null;
  }

  function ensureYearGhost(mapInst, point, label) {
    clearYearGhost(mapInst);
    if (!mapInst || !point || point.lat == null || point.lon == null) return;
    const ghost = L.circleMarker([point.lat, point.lon], {
      radius: 10,
      color: "#111",
      fillColor: "#74c476",
      fillOpacity: 0.95,
      weight: 3,
      interactive: true,
    }).addTo(mapInst);
    ghost._ykSid = point.segment_id;
    ghost.bindPopup(
      `<div class="yk-map-pop"><b>同步標示</b><br>${label || ""}<br>${simpleMapPopup(point)}</div>`,
      { maxWidth: 280, autoPan: false, offset: [0, -8] }
    );
    mapInst._ykYearGhost = ghost;
    mapInst._ykLayers = (mapInst._ykLayers || []).concat([ghost]);
  }

  function paintYearCompareCard(p112, p113, sid) {
    const card = document.getElementById("yearCompareCard");
    if (!card) return;
    const esc = (s) =>
      String(s == null ? "" : s)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;");
    const base = p112 || p113 || {};
    const name = esc(base.name || sid || "—");
    const kind = base.unit_type === "intersection" ? "交叉路口" : "路段";
    const y112 = (p112 && (p112.y_112 ?? p112.value)) ?? (p113 && p113.y_112) ?? "—";
    const y113 = (p113 && (p113.y_113 ?? p113.value)) ?? (p112 && p112.y_113) ?? "—";
    const reason = esc((p112 && p112.reasons_text) || (p113 && p113.reasons_text) || "—");
    const treat = esc(
      (p112 && (p112.improve_short || (p112.improve && p112.improve.short))) ||
        (p113 && (p113.improve_short || (p113.improve && p113.improve.short))) ||
        "—"
    );
    const leftMiss = p112 ? "" : '<span class="chip">112 圖無此點</span> ';
    const rightMiss = p113 ? "" : '<span class="chip">113 圖無此點</span> ';
    card.classList.remove("muted");
    card.innerHTML = `
      <p><b>${name}</b>（${kind}） ${leftMiss}${rightMiss}</p>
      <div class="metric-row">
        <div class="metric"><div class="k">112 真實件數</div><div class="v" style="font-size:1.05rem">${y112}</div></div>
        <div class="metric"><div class="k">113 真實件數</div><div class="v" style="font-size:1.05rem">${y113}</div></div>
        <div class="metric"><div class="k">訓練期合計</div><div class="v" style="font-size:1.05rem">${
          Number.isFinite(Number(y112)) && Number.isFinite(Number(y113))
            ? Number(y112) + Number(y113)
            : "—"
        }</div></div>
      </div>
      <p>可能原因：${reason}</p>
      <p>建議：${treat}</p>
      <p class="muted">左右圖已同步標示同一地點；點上方主地圖可看完整改善方案。</p>`;
  }

  function redrawYearMaps() {
    const smallOpt = { sizeMode: "small" };
    renderHeatPoints(map112, yearPts112, "112 年件數（真實）", onYearClick, yearFocusId, smallOpt);
    renderHeatPoints(map113, yearPts113, "113 年件數（真實）", onYearClick, yearFocusId, smallOpt);
    if (map112._ykYearLegend) map112.removeControl(map112._ykYearLegend);
    if (map113._ykYearLegend) map113.removeControl(map113._ykYearLegend);
    map112._ykYearLegend = L.control({ position: "bottomleft" });
    map112._ykYearLegend.onAdd = () => {
      const div = L.DomUtil.create("div");
      div.innerHTML = legendHtml("112 年件數（真實）", smallOpt);
      return div;
    };
    map112._ykYearLegend.addTo(map112);
    map113._ykYearLegend = L.control({ position: "bottomleft" });
    map113._ykYearLegend.onAdd = () => {
      const div = L.DomUtil.create("div");
      div.innerHTML = legendHtml("113 年件數（真實）", smallOpt);
      return div;
    };
    map113._ykYearLegend.addTo(map113);
    refreshMapSize(map112);
    refreshMapSize(map113);
  }

  function onYearClick(p) {
    if (!p || !p.segment_id) return;
    const sid = String(p.segment_id);
    yearFocusId = sid;
    const p112 = yearPts112.find((x) => String(x.segment_id) === sid) || null;
    const p113 = yearPts113.find((x) => String(x.segment_id) === sid) || null;
    redrawYearMaps();
    paintYearCompareCard(p112, p113, sid);
    const anchor = p112 || p113 || p;
    clearYearGhost(map112);
    clearYearGhost(map113);
    if (!p112 && (p113 || p)) ensureYearGhost(map112, p113 || p, "此點在 112 圖未列入前段，仍同步位置");
    if (!p113 && (p112 || p)) ensureYearGhost(map113, p112 || p, "此點在 113 圖未列入前段，仍同步位置");
    try { focusMapOn(map112, anchor); } catch (_) {}
    try { focusMapOn(map113, anchor); } catch (_) {}
    setTimeout(() => {
      openFocusPopup(map112, sid);
      openFocusPopup(map113, sid);
    }, 200);
  }

  async function refreshYearMaps() {
    // 對照圖降載，避免重整一次畫三張大圖閃退
    const a = await api("/api/map?layer=" + encodeURIComponent("112 年件數（真實）") + "&limit=180");
    const b = await api("/api/map?layer=" + encodeURIComponent("113 年件數（真實）") + "&limit=180");
    yearPts112 = a.points || [];
    yearPts113 = b.points || [];
    yearFocusId = null;
    redrawYearMaps();
    const card = document.getElementById("yearCompareCard");
    if (card) {
      card.classList.add("muted");
      card.textContent = "點左圖或右圖任一地點，兩側會同步顯示同一路段資訊。";
    }
    const el112 = document.getElementById("sum112");
    const el113 = document.getElementById("sum113");
    if (el112) el112.textContent = `合計約 ${meta.sum_y112 ?? a.meta?.sum_y112 ?? "—"} 件｜圖上 ${a.n} 處`;
    if (el113) el113.textContent = `合計約 ${meta.sum_y113 ?? b.meta?.sum_y113 ?? "—"} 件｜圖上 ${b.n} 處`;
  }

  async function refreshMap() {
    const layer = document.getElementById("layer").value;
    document.getElementById("mapTitle").textContent = mapTitleText();
    const data = await api(`/api/map?${qs()}`);
    lastPoints = data.points || [];
    lastOverlay = {
      accidents: data.user_accidents || [],
      construction: data.user_construction || [],
    };
    const fc = document.getElementById("filterCount");
    if (fc) {
      const n = lastPoints.length;
      const anyFilter = ["f_ped", "f_moto", "f_night", "f_school", "f_ix", "f_seg"].some(
        (id) => document.getElementById(id)?.checked
      );
      fc.textContent = anyFilter ? `剩 ${n} 點` : `顯示 ${n} 點`;
    }
    const ov = overlayOpts();
    const nAcc = ov.showAccidents ? lastOverlay.accidents.length : 0;
    const nCon = ov.showConstruction ? lastOverlay.construction.length : 0;
    const largeOpt = {
      sizeMode: "large",
      budgetIds: lastBudgetIds,
      nAccidents: nAcc,
      nConstruction: nCon,
    };
    renderHeatPoints(map, lastPoints, layer, onMapClick, focusId, largeOpt);
    if (typeof renderUserOverlays === "function") {
      renderUserOverlays(map, lastOverlay.accidents, lastOverlay.construction, ov);
    }
    if (legendCtrl) map.removeControl(legendCtrl);
    legendCtrl = L.control({ position: "bottomleft" });
    legendCtrl.onAdd = () => {
      const div = L.DomUtil.create("div");
      div.innerHTML = legendHtml(layer, largeOpt);
      return div;
    };
    legendCtrl.addTo(map);
    refreshMapSize(map);

    const places = await api(`/api/places?layer=${encodeURIComponent(layer)}&limit=100`);
    const sel = document.getElementById("place");
    const cur = sel.value;
    let opts = places.places || [];
    const mid = meta?.missed?.segment_id;
    if (mid && !opts.some((p) => p.segment_id === mid)) {
      opts = [{ segment_id: mid, name: `【漏網】${meta.missed.place || "漏網案例"}`, value: 0 }, ...opts];
    }
    sel.innerHTML = opts.map((p) => `<option value="${p.segment_id}">${p.name}</option>`).join("");
    if (cur && [...sel.options].some((o) => o.value === cur)) sel.value = cur;
    if (typeof window.agentSyncStatus === "function") window.agentSyncStatus();

    const missPlace = meta?.missed?.place || "漏網案例";
    const m = data.meta || {};
    const budN = lastBudgetIds.size;
    const formulaHint = m.formula_note
      ? `｜${m.formula_note}`
      : "｜色階＝legacy r；綠框＝本檔預算包；Δ＝HSM 年化";
    if (layer.startsWith("112")) {
      document.getElementById("mapCaption").textContent =
        `顯示 112 年真實傷亡分布｜全區合計約 ${m.sum_y112 ?? meta.sum_y112 ?? "—"} 件（特徵年，非答案）｜圖上 ${data.n} 處｜預算高亮 ${budN} 處`;
    } else if (layer.startsWith("113")) {
      document.getElementById("mapCaption").textContent =
        `顯示 113 年真實傷亡分布｜全區合計約 ${m.sum_y113 ?? meta.sum_y113 ?? "—"} 件（特徵年，非答案）｜圖上 ${data.n} 處｜預算高亮 ${budN} 處`;
    } else if (String(layer).includes("年化") || String(layer).includes("r_hsm")) {
      document.getElementById("mapCaption").textContent =
        `年化風險 r_hsm｜顯示 ${data.n} 處｜紅＝漏網（${missPlace}）｜綠＝預算包 ${budN} 處｜預算Δ用同一套 HSM 年化`;
    } else if (m.excluded_n) {
      document.getElementById("mapCaption").textContent =
        `已自地圖排除 ${m.excluded_n} 處「樣本不足／無觀測」單元｜顯示 ${data.n} 處｜紅＝漏網（${missPlace}）｜橘＝模型有・熱點無｜綠＝預算 ${budN}${formulaHint}`;
    } else {
      document.getElementById("mapCaption").textContent =
        `顯示 ${data.n} 處｜紅＝漏網（${missPlace}）｜橘＝模型有・熱點無｜綠＝預算 ${budN}${formulaHint}`;
    }
    paintMapCaptureChip();
  }

  function formatBudgetWan(v) {
    const n = Number(v) || 0;
    if (n >= 10000) return "1億";
    return `${n.toLocaleString("zh-TW")} 萬`;
  }

  function syncBudgetLabel() {
    const el = document.getElementById("budget");
    const lab = document.getElementById("budgetLabel");
    if (el && lab) lab.textContent = formatBudgetWan(el.value);
  }

  async function refreshBudget() {
    syncBudgetLabel();
    const tier = document.getElementById("budget").value;
    const b = await api(`/api/budgets/${tier}`);
    lastBudgetIds = new Set((b.items || []).map((it) => it.segment_id).filter(Boolean));
    const remain = b.remain != null ? b.remain : Math.max(0, (Number(b.budget) || 0) - (Number(b.spent) || 0));
    document.getElementById("budgetMeta").textContent =
      `預算 ${formatBudgetWan(b.budget || tier)}（已用 ${b.spent ?? "—"} 萬，餘 ${remain} 萬）｜納入 ${b.n} 處（地圖綠框同步）；` +
      `Δ 用 HSM 年化「預期少件／成本」貪婪打包，模擬約少 ${b.delta_model} 件（若改跟熱點排則約少 ${b.delta_hotspot_same_budget ?? "—"} 件）。` +
      `${b.selection_rule || "優先高效益成本比據點。"}`;
    const csvPath = `/api/budgets/${tier}/csv`;
    document.getElementById("btnCsv").href =
      typeof window.resolveAppHref === "function" ? window.resolveAppHref(csvPath) : csvPath;
    document.querySelector("#budgetTable tbody").innerHTML = (b.items || []).map((it) => {
      const steps = (it.improve && it.improve.steps) || [];
      const scheme = steps.length
        ? `<ol class="scheme-steps compact">${steps.slice(0, 4).map((s) => `<li>${s}</li>`).join("")}</ol>`
        : ((it.improve && (it.improve.plan || it.improve.scheme)) || it.action_plan || it.treatment || "—");
      const why = it.why_selected
        ? `<p class="priority-why">${it.why_selected}</p>`
        : `<p class="muted">依效益／成本比納入</p>`;
      return `
      <tr>
        <td>${it.priority_rank ?? "—"}</td>
        <td>${it.place || it.name || it.segment_id}</td>
        <td>${it.reasons_text || "—"}</td>
        <td>${why}</td>
        <td>${scheme}</td>
        <td>${num(it.delta, 4)}</td>
        <td>${it.cost_level || "—"}</td>
      </tr>`;
    }).join("");
    const left = b.not_selected_high_risk || [];
    document.querySelector("#notSelectedTable tbody").innerHTML = left.length
      ? left.map((it) => {
          const steps = (it.improve && it.improve.steps) || [];
          const scheme = steps.length
            ? `<ol class="scheme-steps compact">${steps.slice(0, 3).map((s) => `<li>${s}</li>`).join("")}</ol>`
            : ((it.improve && (it.improve.short || it.improve.plan || it.improve.scheme)) || it.treatment || "—");
          const why = it.why_deferred
            ? `<p class="defer-why">${it.why_deferred}</p>`
            : `<p class="muted">預算不足或效益／成本比較低，暫緩</p>`;
          return `
        <tr>
          <td>${it.place || it.name || it.segment_id}</td>
          <td>${it.reasons_text || "—"}</td>
          <td>${why}</td>
          <td>${scheme}</td>
        </tr>`;
        }).join("")
      : `<tr><td colspan="4">無</td></tr>`;
    // 預算變更 → 地圖綠框連動（不重抓 API）
    if (map && lastPoints.length) {
      const layer = document.getElementById("layer").value;
      const ov = overlayOpts();
      const largeOpt = {
        sizeMode: "large",
        budgetIds: lastBudgetIds,
        nAccidents: ov.showAccidents ? lastOverlay.accidents.length : 0,
        nConstruction: ov.showConstruction ? lastOverlay.construction.length : 0,
      };
      renderHeatPoints(map, lastPoints, layer, onMapClick, focusId, largeOpt);
      if (typeof renderUserOverlays === "function") {
        renderUserOverlays(map, lastOverlay.accidents, lastOverlay.construction, ov);
      }
      if (legendCtrl) map.removeControl(legendCtrl);
      legendCtrl = L.control({ position: "bottomleft" });
      legendCtrl.onAdd = () => {
        const div = L.DomUtil.create("div");
        div.innerHTML = legendHtml(layer, largeOpt);
        return div;
      };
      legendCtrl.addTo(map);
    }
  }

  function switchTab(name) {
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
    document.getElementById("panelMap").classList.toggle("hidden", name !== "map");
    document.getElementById("panelDocs").classList.toggle("hidden", name !== "docs");
    if (name === "map") {
      setTimeout(() => {
        refreshMapSize(map);
        refreshMapSize(map112);
        refreshMapSize(map113);
      }, 50);
    }
  }

  async function init() {
    meta = await api("/api/meta");
    if (meta.caption) document.getElementById("brandSub").textContent = meta.caption;
    document.getElementById("mapTitle").textContent = mapTitleText();
    paintMissed(meta.missed);
    paintSideCapture();
    paintMapCaptureChip();

    map112 = createBaseMap("map112", meta.center, meta.bounds);
    map113 = createBaseMap("map113", meta.center, meta.bounds);
    map = createBaseMap("map", meta.center, meta.bounds);

    document.getElementById("sideMeta").innerHTML = `
      <p class="muted">吸附成功率 ${((meta.snap?.snap_rate || 0) * 100).toFixed(1)}%（事故貼上路網的比例）｜未吸附 ${meta.snap?.n_unsnapped_within_or_beyond_30m ?? "—"} 件｜路口／路段單元 ${meta.n_segments || "—"}</p>
      <p class="muted">地圖色階＝legacy EB／r；預算 Δ＝HSM 年化。本頁只用 112–113；答案年 114 回測見版面②。</p>`;

    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    ["layer", "f_ped", "f_moto", "f_night", "f_school", "f_ix", "f_seg", "ov_acc", "ov_con"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.addEventListener("change", () => refreshMap().catch(console.error));
    });
    const bud = document.getElementById("budget");
    let budTimer = null;
    const onBud = () => {
      syncBudgetLabel();
      clearTimeout(budTimer);
      budTimer = setTimeout(() => refreshBudget().catch(console.error), 180);
    };
    bud.addEventListener("input", onBud);
    bud.addEventListener("change", onBud);
    syncBudgetLabel();
    ["btnDemoBudget", "btnDemoBudget2"].forEach((id) => {
      const btn = document.getElementById(id);
      if (btn) btn.addEventListener("click", () => runDemoBudget5000().catch(console.error));
    });
    document.getElementById("place").addEventListener("change", (e) => {
      focusId = e.target.value;
      loadDetail(e.target.value, { pan: true }).catch(console.error);
      refreshMap().catch(console.error);
    });
    const btnReset = document.getElementById("btnReset");
    if (btnReset) btnReset.textContent = `回到全${areaLabel()}`;
    const btnMissed = document.getElementById("btnMissed");
    if (btnMissed && meta.missed?.place) btnMissed.textContent = `定位漏網：${meta.missed.place}`;
    const focusCap = document.getElementById("focusCaption");
    if (focusCap) focusCap.textContent = `預設視野：全${areaLabel()}｜點地圖看簡要說明，詳情在下方`;
    document.getElementById("btnReset").addEventListener("click", () => {
      focusId = null;
      document.getElementById("focusCaption").textContent =
        `預設視野：全${areaLabel()}｜點地圖看簡要說明，詳情在下方`;
      resetMapToDistrict(map);
      resetMapToDistrict(map112);
      resetMapToDistrict(map113);
      refreshMap().catch(console.error);
    });
    document.getElementById("btnMissed").addEventListener("click", () => {
      const sid = meta.missed?.segment_id;
      if (!sid) return;
      focusId = sid;
      document.getElementById("place").value = sid;
      loadDetail(sid, { pan: true }).catch(console.error);
      refreshMap().catch(console.error);
    });
    const btnCache = document.getElementById("btnCache");
    if (btnCache) {
      btnCache.addEventListener("click", async () => {
        try { await fetch("/api/cache/clear", { method: "POST" }); } catch (_) {}
        location.reload();
      });
    }

    // 112/113 對照圖在摺疊內：展開時才重算尺寸
    document.querySelectorAll("#panelMap details").forEach((d) => {
      d.addEventListener("toggle", () => {
        if (!d.open) return;
        setTimeout(() => {
          refreshMapSize(map112);
          refreshMapSize(map113);
          refreshMapSize(map);
        }, 80);
      });
    });

    await refreshYearMaps();
    await refreshMap();
    await refreshBudget();
    await loadDocs();
    if (meta.missed?.segment_id) {
      document.getElementById("place").value = meta.missed.segment_id;
      await loadDetail(meta.missed.segment_id, { pan: false });
    }
  }

  window.refreshMap = refreshMap;

  window.applyAgentActions = async function applyAgentActions(actions) {
    for (const a of actions || []) {
      // navigate／set_city／跨頁佇列由 agent.js 統一處理
      if (a.type === "navigate" || a.type === "set_city" || a.type === "set_project") continue;
      if (a.type === "toggle_layer" && a.id) {
        const n = document.getElementById(a.id);
        if (n && n.type === "checkbox") {
          n.checked = a.value == null ? !n.checked : !!a.value;
          n.dispatchEvent(new Event("change"));
        }
      }
      if (a.type === "set_layer" && a.layer) {
        const layer = document.getElementById("layer");
        if (layer) {
          layer.value = a.layer;
          layer.dispatchEvent(new Event("change"));
        }
      }
      if (a.type === "set_budget_tier" && a.tier != null) {
        const budget = document.getElementById("budget");
        if (budget) {
          budget.value = String(a.tier);
          budget.dispatchEvent(new Event("change"));
        }
      }
      if ((a.type === "focus_segment" || a.type === "add_construction") && a.segment_id) {
        const place = document.getElementById("place");
        const label = a.name || a.segment_id;
        if (place) {
          if (![...place.options].some((o) => o.value === a.segment_id)) {
            place.add(new Option(label, a.segment_id));
          }
          place.value = a.segment_id;
        }
        focusId = a.segment_id;
        await loadDetail(a.segment_id, { pan: true }).catch(console.error);
        await refreshMap().catch(console.error);
        const mapEl = document.getElementById("map");
        if (mapEl) {
          mapEl.classList.add("agent-pulse");
          setTimeout(() => mapEl.classList.remove("agent-pulse"), 2800);
        }
      }
    }
  };

  init().catch((e) => {
    console.error(e);
    alert("資料載入失敗，請確認已啟動 FastAPI：uvicorn web.server:app --port 8000");
  });
})();
