(() => {
  const ADVICE = {
    高: "建議模擬通報警局／救援（僅寫入 log，非真報案）。",
    中: "建議加強留意；可模擬通報警局備查。",
    低: "持續監看；無需模擬通報。",
  };
  const LEVEL_CLASS = { 高: "level-high", 中: "level-mid", 低: "level-low" };

  let demos = {};
  let current = "中";
  let demoMeta = {};
  let clipsMeta = {};
  let tlChart = null;
  let frames = [];
  let lastUploadBest = null;
  /** 播到事故當下才自動通報；同一次播放只發一次 */
  let autoAlertArmed = true;
  let autoAlertBusy = false;
  let ytPlayer = null;
  let ytPollTimer = null;
  let ytApiReady = null;

  function accidentAbsSec(d) {
    return Math.max(0, Number(d?.accident_sec ?? 0));
  }

  function accidentRelSec(d) {
    if (d?.accident_rel_sec != null) return Math.max(0.2, Number(d.accident_rel_sec));
    const pad = Number(d?.pad_before ?? 6);
    const acc = accidentAbsSec(d);
    return Math.max(0.2, Math.min(pad, acc));
  }

  function ensureYtApi() {
    if (window.YT && window.YT.Player) return Promise.resolve();
    if (ytApiReady) return ytApiReady;
    ytApiReady = new Promise((resolve) => {
      const prev = window.onYouTubeIframeAPIReady;
      window.onYouTubeIframeAPIReady = () => {
        try { if (typeof prev === "function") prev(); } catch (_) {}
        resolve();
      };
      if (!document.getElementById("ytIframeApi")) {
        const s = document.createElement("script");
        s.id = "ytIframeApi";
        s.src = "https://www.youtube.com/iframe_api";
        document.head.appendChild(s);
      }
      // 已載入過 API 時直接 resolve
      const wait = setInterval(() => {
        if (window.YT && window.YT.Player) {
          clearInterval(wait);
          resolve();
        }
      }, 100);
    });
    return ytApiReady;
  }

  function stopYtPoll() {
    if (ytPollTimer) {
      clearInterval(ytPollTimer);
      ytPollTimer = null;
    }
  }

  function startYtPoll() {
    stopYtPoll();
    ytPollTimer = setInterval(() => {
      if (!ytPlayer || typeof ytPlayer.getCurrentTime !== "function") return;
      let t = 0;
      try { t = Number(ytPlayer.getCurrentTime()) || 0; } catch (_) { return; }
      const d = demos[current];
      const thr = accidentAbsSec(d);
      if (t + 0.05 >= thr) {
        fireAutoAlert("youtube_auto", "alertMsgYt");
        stopYtPoll();
      }
    }, 200);
  }

  async function fireAutoAlert(source, msgId, levelOverride) {
    if (!autoAlertArmed || autoAlertBusy) return;
    const level = levelOverride || current;
    const d = demos[level] || demos[current] || {};
    autoAlertArmed = false;
    autoAlertBusy = true;
    const msgEl = msgId ? document.getElementById(msgId) : null;
    try {
      if (msgEl) msgEl.textContent = "偵測到事故時刻 → 正在模擬通報…";
      await postAlert({
        level,
        severity: d.severity_label || level,
        place: d.place || clipsMeta.place || "",
        note: `自動通報｜播到事故當下（約第 ${accidentAbsSec(d)} 秒）｜${d.severity_label || ""}／風險${level}`,
        source,
        youtube_url: d.url || "",
        detail: d.detail || {},
        status: "模擬自動通報",
      });
      if (msgEl) {
        msgEl.textContent = `已於事故當下自動寫入模擬通報｜等級 ${level}（非真 110）`;
      }
      const table = document.getElementById("alertTable");
      if (table) {
        table.scrollIntoView({ behavior: "smooth", block: "nearest" });
        table.classList.add("alert-flash");
        setTimeout(() => table.classList.remove("alert-flash"), 1600);
      }
    } catch (e) {
      autoAlertArmed = true;
      if (msgEl) msgEl.textContent = "自動通報寫入失敗。";
    } finally {
      autoAlertBusy = false;
    }
  }

  function rearmIfBeforeAccident(t, thr) {
    if (t < thr - 0.4) autoAlertArmed = true;
  }

  function bindAnnVidWatch(vid, msgId) {
    if (!vid || vid.dataset.accBound === "1") return;
    vid.dataset.accBound = "1";
    vid.addEventListener("timeupdate", () => {
      const thr = accidentRelSec(demos[current] || {});
      if (vid.currentTime + 0.05 >= thr) fireAutoAlert("yolo_ann_auto", msgId);
    });
    const rearm = () => rearmIfBeforeAccident(vid.currentTime, accidentRelSec(demos[current] || {}));
    vid.addEventListener("seeked", rearm);
    vid.addEventListener("play", rearm);
  }

  function bindLocalVidWatch(vid) {
    if (!vid || vid.dataset.accBound === "1") return;
    vid.dataset.accBound = "1";
    vid.addEventListener("timeupdate", () => {
      const thr = accidentRelSec(demos["高"] || {});
      if (vid.currentTime + 0.05 >= thr) fireAutoAlert("local_ann_auto", "alertMsgLocal", "高");
    });
    const rearm = () => rearmIfBeforeAccident(vid.currentTime, accidentRelSec(demos["高"] || {}));
    vid.addEventListener("seeked", rearm);
    vid.addEventListener("play", rearm);
  }

  function setMode(mode) {
    document.querySelectorAll(".tab[data-mode]").forEach((t) => t.classList.toggle("active", t.dataset.mode === mode));
    document.getElementById("modeYt").classList.toggle("hidden", mode !== "yt");
    document.getElementById("modeLocal").classList.toggle("hidden", mode !== "local");
    document.getElementById("modeUpload").classList.toggle("hidden", mode !== "upload");
    if (mode === "local") syncLocalSevere();
  }

  function paintRisk(level, detail, place) {
    const score = Number(detail?.score || 0);
    const badge = document.getElementById("riskBadge");
    badge.className = `risk-badge ${LEVEL_CLASS[level] || "level-mid"}`;
    document.getElementById("levelBig").textContent = level;
    document.getElementById("scoreBig").textContent = score;
    document.getElementById("riskMetrics").innerHTML = `
      <div class="metric"><div class="k">行人</div><div class="v">${detail?.n_person ?? 0}</div></div>
      <div class="metric"><div class="k">汽車</div><div class="v">${detail?.n_car ?? 0}</div></div>
      <div class="metric"><div class="k">機車</div><div class="v">${detail?.n_motorcycle ?? 0}</div></div>
      <div class="metric"><div class="k">衝突代理</div><div class="v">${detail?.n_conflicts ?? 0}</div></div>`;
    document.getElementById("riskAdvice").textContent =
      (place ? `監視點示意：${place}。` : "") + (ADVICE[level] || "");
  }

  function mediaUrl(path) {
    if (!path) return "";
    const raw = String(path);
    const href =
      typeof window.resolveAppHref === "function" ? window.resolveAppHref(raw) : raw;
    const sep = href.includes("?") ? "&" : "?";
    // keep existing cache-buster from API if present; still append soft bust for switch
    return href.includes("v=") ? href : `${href}${sep}v=${Date.now()}`;
  }

  function setYt(level) {
    current = level;
    const d = demos[level];
    if (!d) return;
    const accSec = Math.max(0, Math.floor(accidentAbsSec(d)));
    const clipStart = d.clip_start_sec != null ? Number(d.clip_start_sec) : null;
    const pad = Math.max(1, Number(d.pad_before ?? (level === "中" ? 7 : 6)));
    const introSec = Math.max(0, Math.floor(clipStart != null ? clipStart : (accSec - pad)));
    const relSec = accidentRelSec(d);
    autoAlertArmed = true;
    stopYtPoll();
    try { if (ytPlayer && ytPlayer.destroy) ytPlayer.destroy(); } catch (_) {}
    ytPlayer = null;

    const box = document.getElementById("ytBox");
    box.innerHTML = `<div id="ytPlayerMount" style="width:100%;height:100%"></div>`;
    ensureYtApi().then(() => {
      if (current !== level) return; // 已切換其他等級
      ytPlayer = new YT.Player("ytPlayerMount", {
        width: "100%",
        height: "100%",
        videoId: d.video_id,
        playerVars: { rel: 0, start: introSec, modestbranding: 1, playsinline: 1 },
        events: {
          onStateChange: (e) => {
            if (!window.YT) return;
            if (e.data === YT.PlayerState.PLAYING) {
              rearmIfBeforeAccident(
                (typeof ytPlayer.getCurrentTime === "function" ? ytPlayer.getCurrentTime() : 0),
                accidentAbsSec(demos[current] || {})
              );
              startYtPoll();
            } else {
              stopYtPoll();
            }
          },
        },
      });
    }).catch(() => {
      // API 失敗時退回 iframe（無法自動通報時間）
      box.innerHTML =
        `<iframe width="100%" height="100%" src="https://www.youtube.com/embed/${d.video_id}?rel=0&start=${introSec}" title="YouTube demo" frameborder="0" allowfullscreen></iframe>`;
    });

    const still = document.getElementById("ytAnnStill");
    const annVid = document.getElementById("ytAnnVid");
    if (still) {
      if (d.annotated_image) {
        still.src = mediaUrl(d.annotated_image);
        still.style.display = "";
        still.onerror = () => {
          still.alt = "標註幀載入失敗";
          still.style.opacity = "0.4";
        };
        still.onload = () => { still.style.opacity = "1"; };
      } else {
        still.removeAttribute("src");
        still.style.display = "none";
      }
    }
    if (annVid) {
      if (d.annotated_video) {
        annVid.style.display = "";
        annVid.src = mediaUrl(d.annotated_video);
        try { annVid.load(); annVid.currentTime = 0; } catch (_) {}
        bindAnnVidWatch(annVid, "alertMsgYt");
      } else {
        annVid.removeAttribute("src");
        annVid.style.display = "none";
      }
    }
    const info = d.video_info || {};
    const tags = Array.isArray(d.cause_tags) ? d.cause_tags : [];
    const tagHtml = tags.map((t) => `<span class="chip">${t}</span>`).join(" ");
    const caption = document.getElementById("ytCaption");
    if (caption) {
      caption.innerHTML = `
        <div class="yt-cap-row"><span class="yt-cap-k">地點</span><span>${d.place || "—"}</span></div>
        <div class="yt-cap-row"><span class="yt-cap-k">影片</span><span>${info.source || "公開事故示範片"}｜事故約第 ${accSec} 秒｜${info.time_of_day || "—"}</span></div>
        <div class="yt-cap-row"><span class="yt-cap-k">路口</span><span>${info.road || "—"}</span></div>
        <div class="yt-cap-row"><span class="yt-cap-k">當事</span><span>${info.parties || "—"}</span></div>
        <div class="yt-cap-row yt-cap-cause"><span class="yt-cap-k">車禍原因</span><span>${d.cause || d.why || "—"}</span></div>
        ${tagHtml ? `<div class="yt-cap-tags">${tagHtml}</div>` : ""}`;
    }
    document.getElementById("ytMeta").innerHTML = `
      <p><span class="chip">${d.severity_label}→${level}</span> <b>${d.label}</b></p>
      <p class="muted">${d.why || ""}</p>
      <p class="muted">原片約第 <b>${accSec}</b> 秒事故；右側標註片約第 <b>${relSec.toFixed(1)}</b> 秒，播到會<strong>自動寫入下方模擬通報</strong>。</p>
      <p><a href="${d.url}${accSec ? `&t=${introSec}s` : ""}" target="_blank" rel="noopener">開啟 YouTube</a></p>`;
    paintRisk(level, d.detail || { score: d.score, level }, d.place);
    const msg = document.getElementById("alertMsgYt");
    if (msg) msg.textContent = "播放影片，到達事故時刻即自動模擬通報（只寫 log，非真 110）";
  }

  async function loadAlerts() {
    const data = await api("/api/alerts");
    const rows = data.alerts || [];
    const tb = document.querySelector("#alertTable tbody");
    if (!rows.length) {
      tb.innerHTML = `<tr><td colspan="6">尚無通報紀錄</td></tr>`;
      return;
    }
    tb.innerHTML = rows.map((a) => `
      <tr>
        <td>${a.time || a.ts || "—"}</td>
        <td>${a.level || "—"}</td>
        <td>${a.place || "—"}</td>
        <td>${a.source || "—"}</td>
        <td>${a.status || "模擬通報"}</td>
        <td>${a.note || "—"}</td>
      </tr>`).join("");
  }

  async function postAlert(payload) {
    const res = await fetch("/api/alerts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...payload,
        rtsp: document.getElementById("rtsp").value || "",
      }),
    });
    if (!res.ok) throw new Error("alert failed");
    await loadAlerts();
    return res.json();
  }

  function paintClips(meta) {
    clipsMeta = meta || {};
    const note = document.getElementById("clipsNote");
    const report = document.getElementById("riskReportBox");
    const cards = document.getElementById("clipCards");
    if (!note || !cards) return;
    note.textContent = clipsMeta.source_note || (clipsMeta.has_real_cctv ? "已連結監視來源" : "未找到真實路口監視器；以下為示意裁切＋標註。");
    const rr = clipsMeta.risk_report || {};
    const acc = (clipsMeta.clips && clipsMeta.clips.accident && clipsMeta.clips.accident.best) || rr.accident || {};
    report.innerHTML = `
      <p><b>明確風險回報</b>：${rr.summary || "—"}</p>
      <p><b>建議行動</b>：${rr.action || ADVICE[acc.level] || "—"}</p>
      <p class="muted">地點：${clipsMeta.place || "—"}｜峰值約 ${clipsMeta.accident_peak_sec ?? "—"} 秒</p>`;
    const order = ["before", "accident", "after"];
    const labels = { before: "事故前", accident: "事故中", after: "事故後" };
    const bust = clipsMeta.still_bust || Date.now();
    cards.innerHTML = order.map((k) => {
      const c = (clipsMeta.clips || {})[k] || {};
      const best = c.best || {};
      const d = best.detail || {};
      const level = best.level || "—";
      const stillSrc = c.still ? mediaUrl(String(c.still).split("?")[0] + `?v=${bust}`) : "";
      const videoSrc = c.video ? mediaUrl(String(c.video).split("?")[0] + `?v=${bust}`) : "";
      return `<div class="panel stack" style="padding:0.75rem">
        <div class="map-label"><strong>${labels[k] || c.label || k}</strong><span class="chip">${level}</span></div>
        <img src="${stillSrc}" alt="${k}" style="width:100%;border-radius:8px;border:1px solid var(--line);background:#111;min-height:120px;object-fit:cover" />
        <video controls playsinline preload="metadata" style="width:100%;border-radius:8px;background:#111;margin-top:0.35rem" src="${videoSrc}"></video>
        <div class="metric-row">
          <div class="metric"><div class="k">分數</div><div class="v" style="font-size:1.1rem">${best.score ?? "—"}</div></div>
          <div class="metric"><div class="k">行人</div><div class="v" style="font-size:1.1rem">${d.n_person ?? 0}</div></div>
          <div class="metric"><div class="k">車</div><div class="v" style="font-size:1.1rem">${d.n_car ?? 0}</div></div>
          <div class="metric"><div class="k">衝突</div><div class="v" style="font-size:1.1rem">${d.n_conflicts ?? 0}</div></div>
        </div>
        <p class="muted">${c.advice || ""}</p>
        <button type="button" class="btn secondary btn-jump-clip" data-t0="${c.t0 ?? 0}">跳到完整片對應時段</button>
      </div>`;
    }).join("");
    cards.querySelectorAll(".btn-jump-clip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const vid = document.getElementById("localVid");
        const t0 = Number(btn.dataset.t0 || 0);
        if (vid) {
          try { vid.currentTime = t0; vid.play(); } catch (_) {}
        }
        setMode("local");
      });
    });
    // 「事故中」裁切：一開始播就視為事故當下 → 自動通報
    const accCard = cards.children[1];
    const accVid = accCard && accCard.querySelector("video");
    if (accVid && accVid.dataset.accBound !== "1") {
      accVid.dataset.accBound = "1";
      accVid.addEventListener("play", () => {
        autoAlertArmed = true;
        fireAutoAlert("clip_accident_auto", "alertMsgClip", "高");
      });
    }
    if (acc.level) paintRisk(acc.level, acc.detail || acc, clipsMeta.place || "路口監視示意");
    syncLocalSevere();
  }

  function syncLocalSevere() {
    const sev = demos["高"] || {};
    const bust = clipsMeta.still_bust || Date.now();
    const annVidRaw = sev.annotated_video || clipsMeta.sim_video || "/media-yolo/yt_sev_high_ann.mp4";
    const annStillRaw = sev.annotated_image || "/media-yolo/yt_sev_high_still.jpg";
    const annVid = mediaUrl(annVidRaw.split("?")[0] + `?v=${bust}`);
    const annStill = mediaUrl(annStillRaw.split("?")[0] + `?v=${bust}`);
    const accidentSec = Number(sev.accident_sec ?? clipsMeta.accident_peak_sec ?? 25);
    const vid = document.getElementById("localVid");
    const still = document.getElementById("localAnnStill");
    const desc = document.getElementById("localDesc");
    if (vid) {
      if (vid.getAttribute("src") !== annVid) vid.src = annVid;
      const onMeta = () => {
        // 從片頭播；事故約在相對第 6 秒，播到才自動通報
        try { vid.currentTime = 0; } catch (_) {}
        autoAlertArmed = true;
        vid.removeEventListener("loadedmetadata", onMeta);
      };
      vid.addEventListener("loadedmetadata", onMeta);
    }
    if (still) still.src = annStill;
    if (desc) {
      desc.textContent = `${sev.place || clipsMeta.place || "台中北屯・南興三路／順興街口"}｜與嚴重級相同｜事故約第 ${accidentSec} 秒`;
    }
  }

  function paintTimeline() {
    frames = demoMeta.frames || demoMeta.timeline || [];
    const segs = demoMeta.segments || demoMeta.levels || [];
    const slider = document.getElementById("frameSlider");
    slider.max = Math.max(0, frames.length - 1);
    // 預設停在事故影格（has_accident_box 或最接近 accident_sec）
    const accSec = Number((demos["高"] && demos["高"].accident_sec) || demoMeta.peak?.accident_sec || 25);
    let startIdx = frames.findIndex((f) => f.has_accident_box);
    if (startIdx < 0 && frames.length) {
      startIdx = frames.reduce((best, f, i) => {
        const d0 = Math.abs(Number(frames[best]?.t_sec ?? 0) - accSec);
        const d1 = Math.abs(Number(f.t_sec ?? 0) - accSec);
        return d1 < d0 ? i : best;
      }, 0);
    }
    slider.value = Math.max(0, startIdx);

    const labels = frames.map((f, i) => f.t ?? f.time ?? i);
    const scores = frames.map((f) => Number(f.score || f.risk || (f.detail && f.detail.score) || 0));
    if (tlChart) tlChart.destroy();
    tlChart = new Chart(document.getElementById("tlChart"), {
      type: "line",
      data: {
        labels,
        datasets: [{ label: "代理分數", data: scores, borderColor: "#d62728", tension: 0.2 }],
      },
      options: { plugins: { legend: { display: false } }, scales: { y: { beginAtZero: true } } },
    });

    document.querySelector("#segTable tbody").innerHTML = (segs.length ? segs : frames.slice(0, 8)).map((s, i) => `
      <tr>
        <td>${s.label || s.name || s.t || i}</td>
        <td>${s.level || "—"}</td>
        <td>${s.score ?? "—"}</td>
        <td>${s.note || s.detail || "—"}</td>
      </tr>`).join("") || `<tr><td colspan="4">尚無片段資料（仍可播放影片）</td></tr>`;

    updateFrame(Number(slider.value) || 0);
  }

  function updateFrame(idx) {
    const f = frames[idx] || {};
    const d = (f.detail && typeof f.detail === "object" && !Array.isArray(f.detail)) ? f.detail : f;
    const level = f.level || d.level || "中";
    const score = d.score ?? f.score ?? 0;
    const note = f.note || (typeof f.detail === "string" ? f.detail : "") || demoMeta.note || "本地模擬片時間軸（若無 JSON 則僅播放影片）";
    document.getElementById("frameMeta").innerHTML = `
      <p>影格 #${idx}｜時間 ${f.t_sec ?? f.t ?? f.time ?? "—"}｜等級 <b>${level}</b>｜分數 ${score}</p>
      <p class="muted">${note}</p>`;
    paintRisk(level, {
      score,
      n_person: d.n_person ?? f.n_person ?? 0,
      n_car: d.n_car ?? f.n_car ?? 0,
      n_motorcycle: d.n_motorcycle ?? f.n_motorcycle ?? 0,
      n_conflicts: d.n_conflicts ?? f.n_conflicts ?? 0,
    }, f.place || demoMeta.place || (demos["高"] && demos["高"].place) || "嚴重事故示範");
  }

  async function analyzeUpload() {
    const file = document.getElementById("uploadFile").files?.[0];
    const msg = document.getElementById("uploadMsg");
    if (!file) {
      msg.textContent = "請先選擇檔案。";
      return;
    }
    msg.textContent = "分析中…（YOLO 首次可能較久）";
    const fd = new FormData();
    fd.append("file", file);
    const res = await fetch("/api/vision/analyze", { method: "POST", body: fd });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      msg.textContent = data.detail || `分析失敗（${res.status}）`;
      return;
    }
    msg.textContent = `完成：${data.n_frames} 影格｜最高等級 ${data.best?.level}（分數 ${data.best?.score}）`;
    const best = data.best || {};
    lastUploadBest = best;
    paintRisk(best.level || "低", best.detail || { score: best.score }, "上傳分析");
    const btnUp = document.getElementById("btnAlertUpload");
    if (btnUp) btnUp.disabled = !best.level;
    document.getElementById("uploadResult").innerHTML = (data.frames || []).map((f) => `
      <div class="panel stack">
        <img src="${f.image}" alt="annotated" style="width:100%;border-radius:8px;border:1px solid var(--line)" />
        <p>影格 ${f.frame}｜等級 <b>${f.level}</b>｜分數 ${f.score}</p>
      </div>`).join("");
  }

  async function init() {
    const meta = await api("/api/meta");
    if (meta.caption) document.getElementById("brandSub").textContent = meta.caption;

    const demoPack = await api("/api/vision/demos");
    document.getElementById("rulesBox").textContent = demoPack.rules || "";
    (demoPack.demos || []).forEach((d) => { demos[d.level] = d; });

    try {
      const linked = await api("/api/vision/linked-segment");
      const s = linked.segment || {};
      document.getElementById("linkedBox").innerHTML = `
        <div class="metric-row">
          <div class="metric"><div class="k">對照地點</div><div class="v" style="font-size:1rem">${s.name || "—"}</div></div>
          <div class="metric"><div class="k">近一年件數</div><div class="v">${s.y_114 ?? "—"}</div></div>
          <div class="metric"><div class="k">單位風險 r</div><div class="v">${s.r != null ? Number(s.r).toFixed(3) : "—"}</div></div>
        </div>
        <p><b>可能原因</b>：${linked.reasons_text || s.reasons_text || "—"}</p>
        <p><b>如何改善</b>：${(linked.improve && linked.improve.plan) || "—"}</p>`;
    } catch (e) {
      document.getElementById("linkedBox").textContent = "無法載入對照路段。";
    }

    try {
      demoMeta = await api("/api/vision/demo-meta");
      paintTimeline();
    } catch (e) {
      demoMeta = {};
      paintTimeline();
    }
    try {
      const clips = await api("/api/vision/clips");
      paintClips(clips);
    } catch (e) {
      paintClips({ source_note: "無法載入事故前中後裁切。", clips: {}, risk_report: {} });
    }

    document.querySelectorAll(".tab[data-mode]").forEach((btn) => {
      btn.addEventListener("click", () => setMode(btn.dataset.mode));
    });
    document.querySelectorAll('input[name="sev"]').forEach((el) => {
      el.addEventListener("change", () => setYt(el.value));
    });
    document.getElementById("frameSlider").addEventListener("input", (e) => updateFrame(Number(e.target.value)));
    document.getElementById("btnAlertYt").addEventListener("click", async () => {
      const d = demos[current];
      try {
        await postAlert({
          level: current,
          severity: d?.severity_label || current,
          place: d?.place || "",
          note: `模擬通報（${d?.severity_label || ""}／風險${current}）｜${d?.place || ""}`,
          source: "youtube",
          youtube_url: d?.url || "",
          detail: d?.detail || {},
        });
        document.getElementById("alertMsgYt").textContent = `已寫入 alerts/log.json（模擬，非真 110）｜等級 ${current}`;
      } catch (e) {
        document.getElementById("alertMsgYt").textContent = "通報寫入失敗。";
      }
    });
    document.getElementById("btnAlertLocal").addEventListener("click", async () => {
      const idx = Number(document.getElementById("frameSlider").value || 0);
      const f = frames[idx] || {};
      const level = f.level || "中";
      try {
        await postAlert({
          level,
          place: "永康模擬監視",
          note: `本地模擬片影格 ${idx}｜分數 ${f.score ?? "—"}`,
          source: "local_video",
          detail: f,
        });
        document.getElementById("alertMsgLocal").textContent = `已寫入｜等級 ${level}`;
      } catch (e) {
        document.getElementById("alertMsgLocal").textContent = "通報寫入失敗。";
      }
    });
    const btnAlertClip = document.getElementById("btnAlertClip");
    if (btnAlertClip) {
      btnAlertClip.addEventListener("click", async () => {
        const acc = (clipsMeta.clips && clipsMeta.clips.accident && clipsMeta.clips.accident.best) || {};
        const level = acc.level || "高";
        try {
          await postAlert({
            level,
            place: clipsMeta.place || "路口監視示意",
            note: `事故中裁切通報｜${(clipsMeta.risk_report && clipsMeta.risk_report.summary) || ""}｜分數 ${acc.score ?? "—"}`,
            source: "clip_accident",
            detail: acc.detail || acc,
          });
          document.getElementById("alertMsgClip").textContent = `已寫入｜等級 ${level}（事故中）`;
          paintRisk(level, acc.detail || acc, clipsMeta.place || "路口監視示意");
        } catch (e) {
          document.getElementById("alertMsgClip").textContent = "通報寫入失敗。";
        }
      });
    }
    document.getElementById("btnAnalyze").addEventListener("click", () => {
      analyzeUpload().catch((e) => {
        console.error(e);
        document.getElementById("uploadMsg").textContent = "分析失敗，請確認 ultralytics／模型可用。";
      });
    });
    const btnAlertUpload = document.getElementById("btnAlertUpload");
    if (btnAlertUpload) {
      btnAlertUpload.addEventListener("click", async () => {
        if (!lastUploadBest) return;
        try {
          await postAlert({
            level: lastUploadBest.level || "中",
            place: "上傳分析",
            note: `上傳 YOLO 分析｜等級 ${lastUploadBest.level}｜分數 ${lastUploadBest.score ?? "—"}`,
            source: "upload",
            detail: lastUploadBest.detail || lastUploadBest,
          });
          document.getElementById("alertMsgUpload").textContent =
            `已寫入｜等級 ${lastUploadBest.level}（分數 ${lastUploadBest.score ?? "—"}）`;
        } catch (e) {
          document.getElementById("alertMsgUpload").textContent = "通報寫入失敗。";
        }
      });
    }

    const localVid = document.getElementById("localVid");
    if (localVid) bindLocalVidWatch(localVid);

    setYt("中");
    syncLocalSevere();
    await loadAlerts();
  }

  window.applyAgentActions = async function applyAgentActions(actions) {
    for (const a of actions || []) {
      if (a.type === "navigate" && a.page && a.page !== "/vision") {
        const href =
          typeof window.resolveAppHref === "function"
            ? window.resolveAppHref(a.page)
            : a.page;
        location.href = href;
        return;
      }
      if (a.type === "set_city" && a.city_id) {
        await fetch("/api/cities/active", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ city_id: a.city_id }),
        });
        location.reload();
        return;
      }
      if (a.type === "set_project") {
        await fetch("/api/projects/active", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ project_id: a.project_id || null }),
        });
        location.reload();
        return;
      }
    }
  };

  init().catch((e) => {
    console.error(e);
    alert("影像頁載入失敗，請確認 FastAPI :8000");
  });
})();
