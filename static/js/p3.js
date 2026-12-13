(() => {
  const ADVICE = {
    高: "建議模擬通報警局／救援（僅寫入 log，非真報案）。",
    中: "建議加強留意；可模擬通報警局備查。",
    低: "持續監看；無需模擬通報。",
  };
  const LEVEL_CLASS = { 高: "level-high", 中: "level-mid", 低: "level-low" };

  function buildAlertCopy(level, demo) {
    const d = demo || demos[level] || {};
    const place = d.place || "示範路口";
    const score = d.score ?? document.getElementById("scoreBig")?.textContent ?? "—";
    const why = d.why || d.cause || "偵測到人車衝突代理分數達門檻";
    const action =
      level === "高"
        ? "請支援／救護評估（模擬）"
        : level === "中"
          ? "請加強路口監看（模擬）"
          : "持續觀察即可（模擬）";
    return [
      "【模擬通報稿｜非真 110】",
      `等級：${level}（代理分數 ${score}）`,
      `地點：${place}`,
      `規則：人－載具衝突 +3、載具近距 +2；分數≥9→高｜4–8→中｜<4→低`,
      `現況：${why}`,
      `建議：${action}`,
      `時間：${new Date().toLocaleString("zh-TW")}`,
    ].join("\n");
  }

  function refreshAlertCopyStory(level) {
    const lv = level || current || "中";
    const box = document.getElementById("alertCopyBox");
    if (box) box.textContent = buildAlertCopy(lv, demos[lv]);
  }
  window.refreshAlertCopyStory = refreshAlertCopyStory;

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
    ytApiReady = new Promise((resolve, reject) => {
      let settled = false;
      const done = (ok) => {
        if (settled) return;
        settled = true;
        clearInterval(wait);
        clearTimeout(timer);
        if (ok) resolve();
        else reject(new Error("YouTube API timeout"));
      };
      const prev = window.onYouTubeIframeAPIReady;
      window.onYouTubeIframeAPIReady = () => {
        try { if (typeof prev === "function") prev(); } catch (_) {}
        done(true);
      };
      if (!document.getElementById("ytIframeApi")) {
        const s = document.createElement("script");
        s.id = "ytIframeApi";
        s.src = "https://www.youtube.com/iframe_api";
        s.onerror = () => done(false);
        document.head.appendChild(s);
      }
      const wait = setInterval(() => {
        if (window.YT && window.YT.Player) done(true);
      }, 100);
      // 現場 Wi‑Fi 擋外網時勿永久卡住；改走 iframe／本地片
      const timer = setTimeout(() => done(false), 5000);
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

  let activeMode = "yt";
  let sourceReportBusy = false;

  let publicLives = [];
  let selectedPublicLive = null;

  function setMode(mode) {
    activeMode = mode || "yt";
    document.querySelectorAll(".tab[data-mode]").forEach((t) => t.classList.toggle("active", t.dataset.mode === mode));
    document.getElementById("modeYt").classList.toggle("hidden", mode !== "yt");
    document.getElementById("modeLocal").classList.toggle("hidden", mode !== "local");
    document.getElementById("modeUpload").classList.toggle("hidden", mode !== "upload");
    const modeCam = document.getElementById("modeCam");
    if (modeCam) modeCam.classList.toggle("hidden", mode !== "cam");
    const modePublic = document.getElementById("modePublic");
    if (modePublic) modePublic.classList.toggle("hidden", mode !== "public");
    if (mode === "local") syncLocalSevere();
    if (mode === "public") loadPublicLives().catch((e) => console.warn(e));
    if (mode === "upload" && lastAnalyzePack) {
      paintSharedAnalysis(lastAnalyzePack, { mode: "upload" });
    } else if (mode === "yt" || mode === "local") {
      refreshSourceReport(mode).catch((e) => console.warn("source-report", e));
    }
    const hint = document.getElementById("liveStatusMsg");
    if (hint && !liveRunning) {
      hint.textContent =
        mode === "cam"
          ? "Webcam：按開始即時分析（需 localhost／HTTPS）"
          : mode === "yt"
            ? "YouTube：右側可播分析完標註片；即時分析請播未標註原片後按開始"
            : mode === "local"
              ? "本地：播放完整標註片或事故裁切後按開始（建議播 localVid）"
              : mode === "public"
                ? "公開直播：選入口後按「開始即時分析」或「長時監看」"
                : "上傳：單圖／短片可批次分析，或播下方影片＋即時分析";
    }
  }

  async function loadPublicLives() {
    const box = document.getElementById("publicLiveList");
    try {
      const data = await api("/api/vision/public-lives");
      publicLives = data.lives || [];
      if (!box) return;
      if (!publicLives.length) {
        box.innerHTML = `<p class="muted">尚無公開入口</p>`;
        return;
      }
      box.innerHTML = publicLives
        .map((L) => {
          const sel = selectedPublicLive && selectedPublicLive.id === L.id;
          return `<label style="display:block;padding:0.45rem 0.5rem;border:1px solid var(--line);border-radius:8px;margin:0.35rem 0;cursor:pointer;background:${sel ? "rgba(0,0,0,0.04)" : "transparent"}">
            <input type="radio" name="publicLive" value="${L.id}" ${sel ? "checked" : ""} />
            <b>${L.title || L.id}</b>
            <span class="muted">｜${L.city || ""} ${L.districts || ""}</span>
            <div class="muted" style="margin-top:0.2rem">${L.note || ""}</div>
          </label>`;
        })
        .join("");
      box.querySelectorAll('input[name="publicLive"]').forEach((el) => {
        el.addEventListener("change", () => {
          selectedPublicLive = publicLives.find((x) => x.id === el.value) || null;
          paintPublicEmbed(selectedPublicLive);
          loadPublicLives().catch(() => {});
        });
      });
      if (!selectedPublicLive && publicLives[0]) {
        selectedPublicLive = publicLives[0];
        paintPublicEmbed(selectedPublicLive);
      }
    } catch (e) {
      if (box) box.innerHTML = `<p class="muted">載入公開直播失敗：${e.message || e}</p>`;
    }
  }

  function paintPublicEmbed(live) {
    const box = document.getElementById("publicYtEmbed");
    if (!box) return;
    const vid = live?.video_id;
    if (!vid) {
      box.innerHTML = `<p class="muted" style="padding:1rem">尚未選擇</p>`;
      return;
    }
    box.innerHTML = `<iframe title="public-live" src="https://www.youtube.com/embed/${encodeURIComponent(vid)}?autoplay=0" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" allowfullscreen style="width:100%;height:100%;border:0"></iframe>`;
  }

  async function startPublicStream({ watchMode }) {
    const msg = document.getElementById("publicLiveMsg");
    const st = document.getElementById("publicWatchStatus");
    const manual = (document.getElementById("publicYtInput")?.value || "").trim();
    const live = selectedPublicLive;
    const videoId = manual || live?.video_id || "";
    if (!videoId) {
      if (msg) msg.textContent = "請先選公開入口，或貼上 YouTube 連結。";
      return;
    }
    try {
      if (msg) msg.textContent = watchMode ? "建立長時監看 session…" : "建立即時分析 session…";
      await stopLiveAnalysis().catch(() => {});
      await liveStartSession("public");
      const body = {
        session_id: liveSessionId,
        video_id: videoId,
        place: live?.title || live?.city || "公開路口直播",
        watch_mode: !!watchMode,
        live_id: manual ? "" : live?.id || "",
      };
      const res = await fetch("/api/vision/live/youtube/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "無法開啟公開直播串流");
      liveRtspMode = true;
      liveRunning = true;
      document.getElementById("btnLiveStart").disabled = true;
      document.getElementById("btnLiveStop").disabled = false;
      const liveVid = document.getElementById("liveVideo");
      if (liveVid) liveVid.style.display = "none";
      liveFpsTick = performance.now();
      liveFrameCount = 0;
      if (liveTimer) clearInterval(liveTimer);
      liveTimer = setInterval(() => {
        liveTick().catch((e) => console.warn(e));
      }, 450);
      liveStatus(watchMode ? "長時監看中（突升會自動通報）…" : "公開直播即時分析中…");
      if (msg) {
        msg.textContent = watchMode
          ? `長時監看已啟動｜${body.place}｜無預警高風險會寫入 alerts（非真 110）`
          : `即時分析已啟動｜${body.place}`;
      }
      if (st) {
        st.innerHTML = `<p>模式：${watchMode ? "長時監看＋意外通報" : "即時分析"}</p>
          <p class="muted">video：${data.video_id || videoId}</p>
          <p class="muted">請看上方 overlay；衝突 log 同步更新。</p>`;
      }
      if (live) paintPublicEmbed(live);
    } catch (e) {
      if (msg) msg.textContent = e.message || String(e);
      liveStatus(e.message || String(e));
      await stopLiveAnalysis().catch(() => {});
    }
  }

  /* —— 即時 YOLO —— */
  let liveSessionId = null;
  let liveRunning = false;
  let liveTimer = null;
  let liveBusy = false;
  let liveCamStream = null;
  let liveRtspMode = false;
  let liveLastTs = 0;
  let liveFrameCount = 0;
  let liveFpsTick = 0;
  const LIVE_INTERVAL_MS = 250;
  const TRAIL_COLORS = ["#00c8ff", "#ff7800", "#b400ff", "#00ff78", "#ff0078", "#78ffff"];

  function liveStatus(msg) {
    const el = document.getElementById("liveStatusMsg");
    if (el) el.textContent = msg || "";
  }

  function paintConflictLog(events) {
    const box = document.getElementById("liveConflictLog");
    if (!box) return;
    const rows = events || [];
    if (!rows.length) {
      box.innerHTML = `<p class="muted">尚無衝突事件（需連續接近且距離縮小）</p>`;
      return;
    }
    box.innerHTML = `<p><b>衝突 log</b>（新→舊）</p>` + rows
      .slice()
      .reverse()
      .map(
        (e) =>
          `<div style="margin:0.25rem 0;padding:0.35rem 0;border-bottom:1px solid var(--line)">
            <span class="chip" style="border-color:#c62828;color:#c62828">${e.pair || "—"}</span>
            ${e.t || ""}｜幀 ${e.frame ?? "—"}｜${e.note || ""}
          </div>`
      )
      .join("");
    const chip = document.getElementById("liveConflictChip");
    if (chip) chip.textContent = `衝突事件 ${rows.length}`;
  }

  const CLS_COLOR = {
    person: "#2eb82e",
    bicycle: "#b8b828",
    car: "#2850dc",
    motorcycle: "#e69628",
    bus: "#c83cb4",
    truck: "#28588c",
  };
  const CONFLICT_COLOR = "#dc2424";

  function clsColor(name, conflict) {
    if (conflict) return CONFLICT_COLOR;
    return CLS_COLOR[name] || CLS_COLOR.car;
  }

  function smoothCenters(pts) {
    if (!pts || pts.length < 3) return pts || [];
    const out = [[pts[0][0], pts[0][1]]];
    for (let i = 1; i < pts.length - 1; i++) {
      out.push([
        (pts[i - 1][0] + 2 * pts[i][0] + pts[i + 1][0]) / 4,
        (pts[i - 1][1] + 2 * pts[i][1] + pts[i + 1][1]) / 4,
      ]);
    }
    out.push([pts[pts.length - 1][0], pts[pts.length - 1][1]]);
    return out;
  }

  function drawSmoothTrail(ctx, pts) {
    const s = smoothCenters(pts);
    if (s.length < 2) return;
    ctx.beginPath();
    ctx.moveTo(s[0][0], s[0][1]);
    if (s.length === 2) {
      ctx.lineTo(s[1][0], s[1][1]);
    } else {
      for (let i = 1; i < s.length - 1; i++) {
        const mx = (s[i][0] + s[i + 1][0]) / 2;
        const my = (s[i][1] + s[i + 1][1]) / 2;
        ctx.quadraticCurveTo(s[i][0], s[i][1], mx, my);
      }
      const last = s[s.length - 1];
      ctx.lineTo(last[0], last[1]);
    }
    ctx.stroke();
  }

  function drawPixelGrid(ctx, grid, w, h) {
    if (!grid || !grid.cols || !grid.rows) return;
    const roadTop = Number(grid.road_top || h * 0.28);
    const cols = grid.cols;
    const rows = grid.rows;
    const cellW = w / cols;
    const cellH = (h - roadTop) / rows;
    ctx.save();
    ctx.strokeStyle = "rgba(255,255,255,0.28)";
    ctx.lineWidth = 1;
    ctx.fillStyle = "rgba(40,180,255,0.05)";
    ctx.fillRect(0, roadTop, w, h - roadTop);
    for (let c = 0; c <= cols; c++) {
      const x = c * cellW;
      ctx.beginPath();
      ctx.moveTo(x, roadTop);
      ctx.lineTo(x, h);
      ctx.stroke();
    }
    for (let r = 0; r <= rows; r++) {
      const y = roadTop + r * cellH;
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(w, y);
      ctx.stroke();
    }
    // 有車的格：淡藍＋平均速度
    (grid.cells || []).forEach((cell) => {
      if (!cell.n) return;
      const x0 = cell.x0;
      const y0 = cell.y0;
      const cw = (cell.x1 - cell.x0);
      const ch = (cell.y1 - cell.y0);
      ctx.fillStyle = "rgba(0,180,255,0.12)";
      ctx.fillRect(x0, y0, cw, ch);
      ctx.fillStyle = "rgba(255,255,255,0.85)";
      ctx.font = "11px monospace";
      const label = `${cell.id} n${cell.n} ${Math.round(cell.mean_speed_px_s || 0)}px/s`;
      ctx.fillText(label, x0 + 4, y0 + 14);
    });
    ctx.fillStyle = "rgba(255,220,80,0.9)";
    ctx.font = "12px sans-serif";
    ctx.fillText("馬路像素格對標（非 km/h）", 10, roadTop - 8);
    ctx.restore();
  }

  function paintSpeedPanel(data) {
    const box = document.getElementById("liveSpeedPanel");
    if (!box) return;
    const rows = data?.speeds || [];
    const note = data?.speed_note || "像素速度｜非 km/h";
    const dt = data?.dt_sec != null ? `Δt ${data.dt_sec}s` : "";
    if (!rows.length) {
      box.innerHTML = `<p class="muted">${note}</p><p class="muted">尚無車輛速度</p>`;
      return;
    }
    const body = rows
      .map(
        (r) => `<tr>
          <td>#${r.track_id}${r.conflict ? " 衝突" : ""}</td>
          <td>${r.cls_zh || "—"}</td>
          <td><b>${Number(r.speed_px_s || 0).toFixed(0)}</b></td>
          <td>${r.grid_cell || "—"}</td>
        </tr>`
      )
      .join("");
    box.innerHTML = `<p class="muted" style="margin:0 0 0.35rem">${note}${dt ? "｜" + dt : ""}</p>
      <table class="data" style="width:100%;font-size:0.85rem">
        <thead><tr><th>車</th><th>類別</th><th>px/s</th><th>格</th></tr></thead>
        <tbody>${body}</tbody>
      </table>`;
  }

  function drawLiveOverlay(data) {
    const canvas = document.getElementById("liveCanvas");
    const video = document.getElementById("liveVideo");
    if (!canvas || !video) return;
    const w = data?.width || video.videoWidth || canvas.clientWidth || 640;
    const h = data?.height || video.videoHeight || canvas.clientHeight || 360;
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    drawPixelGrid(ctx, data?.pixel_grid, canvas.width, canvas.height);
    const trails = data?.trails || {};
    const trailCls = data?.trail_cls || {};
    Object.keys(trails).forEach((tid) => {
      const pts = trails[tid] || [];
      if (pts.length < 2) return;
      const last = pts[pts.length - 1];
      const lx = last[0];
      const ly = last[1];
      if (lx < -4 || ly < -4 || lx > canvas.width + 4 || ly > canvas.height + 4) return;
      const conf = (data.conflict_ids || []).includes(Number(tid));
      const clsName = trailCls[tid] || trailCls[String(tid)] || "car";
      ctx.strokeStyle = clsColor(clsName, conf);
      ctx.lineWidth = conf ? 3 : 2;
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      drawSmoothTrail(ctx, pts);
      ctx.fillStyle = ctx.strokeStyle;
      ctx.beginPath();
      ctx.arc(lx, ly, conf ? 5 : 4, 0, Math.PI * 2);
      ctx.fill();
    });
    (data?.boxes || []).forEach((b) => {
      const x1 = Math.round(b.xyxy[0]);
      const y1 = Math.round(b.xyxy[1]);
      const x2 = Math.round(b.xyxy[2]);
      const y2 = Math.round(b.xyxy[3]);
      const conf = !!b.conflict;
      ctx.strokeStyle = clsColor(b.cls, conf);
      ctx.lineWidth = conf ? 3 : 2;
      ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
      const sp = Number(b.speed_smooth_px_s ?? b.speed_px_s ?? 0);
      const cell = b.grid_cell ? ` ${b.grid_cell}` : "";
      const lab = `${conf ? "衝突 " : ""}#${b.track_id || "?"} ${b.cls_zh || b.cls || ""} ${Math.round(sp)}px/s${cell}`;
      ctx.font = "13px sans-serif";
      const ty = Math.max(14, y1 - 4);
      const tw = Math.min(canvas.width - x1 - 4, ctx.measureText(lab).width + 8);
      ctx.fillStyle = "rgba(0,0,0,0.55)";
      ctx.fillRect(x1, ty - 12, tw, 16);
      ctx.fillStyle = ctx.strokeStyle;
      ctx.fillText(lab, x1 + 3, ty);
    });
    if (data?.hud) {
      ctx.fillStyle = "rgba(0,0,0,0.65)";
      ctx.fillRect(8, 8, Math.min(canvas.width - 16, 12 * data.hud.length), 28);
      ctx.fillStyle = "#fff";
      ctx.font = "14px monospace";
      ctx.fillText(data.hud, 14, 28);
    }
  }

  function applyLiveResult(data) {
    if (!data || !data.ok) return;
    drawLiveOverlay(data);
    paintConflictLog(data.conflict_log || []);
    paintSpeedPanel(data);
    if (data.cause || data.best) {
      paintSharedAnalysis(
        {
          mode: "live",
          place: data.place,
          n_frames: data.frame,
          n_tracks: Object.keys(data.trails || {}).length,
          best: data.best,
          cause: data.cause,
          linked_improve: data.linked_improve,
          conflict_vehicles: data.conflict_vehicles,
          disclaimer: data.disclaimer,
        },
        { mode: activeMode === "cam" ? "cam" : activeMode }
      );
      if (data.best) {
        paintRisk(data.best.level || "低", data.best.detail || { score: data.best.score }, data.place);
      }
    }
    liveFrameCount += 1;
    const now = performance.now();
    if (now - liveFpsTick >= 1000) {
      const fps = liveFrameCount / ((now - liveFpsTick) / 1000);
      const chip = document.getElementById("liveFpsChip");
      if (chip) chip.textContent = `FPS ${fps.toFixed(1)}`;
      liveFrameCount = 0;
      liveFpsTick = now;
    }
  }

  async function liveStartSession(source) {
    const res = await fetch("/api/vision/live/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source: source || activeMode || "live",
        place: analyzePlaceValue(),
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "無法建立 live session");
    liveSessionId = data.session_id;
    return data;
  }

  async function liveSendFrameBlob(blob) {
    if (!liveSessionId || liveBusy) return;
    liveBusy = true;
    try {
      const fd = new FormData();
      fd.append("file", blob, "frame.jpg");
      const res = await fetch(
        `/api/vision/live/frame?session_id=${encodeURIComponent(liveSessionId)}`,
        { method: "POST", body: fd }
      );
      const data = await res.json().catch(() => ({}));
      if (res.ok) applyLiveResult(data);
      else liveStatus(typeof data.detail === "string" ? data.detail : "送幀失敗");
    } finally {
      liveBusy = false;
    }
  }

  function captureVideoToBlob(video) {
    return new Promise((resolve) => {
      if (!video || video.readyState < 2) {
        resolve(null);
        return;
      }
      const w = video.videoWidth || 640;
      const h = video.videoHeight || 360;
      const c = document.createElement("canvas");
      c.width = Math.min(960, w);
      c.height = Math.round((h * c.width) / w);
      const ctx = c.getContext("2d");
      ctx.drawImage(video, 0, 0, c.width, c.height);
      c.toBlob((b) => resolve(b), "image/jpeg", 0.7);
    });
  }

  function pickLiveSourceVideo() {
    if (activeMode === "yt") return document.getElementById("ytRawVid");
    if (activeMode === "local") return document.getElementById("localVid");
    if (activeMode === "upload") return document.getElementById("uploadLiveVid");
    return null;
  }

  async function bindLiveVideoElement(video) {
    const liveVid = document.getElementById("liveVideo");
    if (!liveVid || !video) return;
    liveVid.style.display = "";
    liveVid.srcObject = null;
    if (video.src) {
      liveVid.src = video.currentSrc || video.src;
      try {
        liveVid.currentTime = video.currentTime || 0;
        await liveVid.play();
      } catch (_) {}
    }
  }

  async function startWebcam() {
    if (!window.isSecureContext && location.hostname !== "localhost" && location.hostname !== "127.0.0.1") {
      throw new Error("Webcam 需要 localhost 或 HTTPS");
    }
    const stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: "environment" },
      audio: false,
    });
    liveCamStream = stream;
    const liveVid = document.getElementById("liveVideo");
    liveVid.style.display = "";
    liveVid.srcObject = stream;
    await liveVid.play();
    const hint = document.getElementById("camHint");
    if (hint) hint.textContent = "鏡頭已開啟；衝突會亮紅並寫入下方 log／報告。";
  }

  function stopWebcam() {
    if (liveCamStream) {
      liveCamStream.getTracks().forEach((t) => t.stop());
      liveCamStream = null;
    }
    const liveVid = document.getElementById("liveVideo");
    if (liveVid) {
      liveVid.srcObject = null;
    }
  }

  async function liveTick() {
    if (!liveRunning) return;
    if (liveRtspMode) {
      try {
        const res = await fetch(
          `/api/vision/live/status?session_id=${encodeURIComponent(liveSessionId)}`
        );
        const data = await res.json().catch(() => ({}));
        if (data.last_result) applyLiveResult(data.last_result);
        if (data.rtsp_error) liveStatus(data.rtsp_error);
        if (data.rtsp_active === false && data.frame > 0) {
          liveStatus(data.rtsp_error || "串流已停止");
        }
        const st = document.getElementById("publicWatchStatus");
        if (st && (data.watch_mode || data.last_alert || activeMode === "public")) {
          const lr = data.last_result || {};
          const alert = data.last_alert || lr.last_alert;
          st.innerHTML = `
            <p>影格 ${data.frame ?? "—"}｜衝突事件 ${data.n_conflict_events ?? 0}｜自動通報 ${data.watch_alert_count ?? 0} 次</p>
            <p>目前等級 <b>${lr.level || "—"}</b>　分數 <b>${lr.score ?? "—"}</b></p>
            ${
              alert
                ? `<p style="color:var(--danger,#b00)"><b>最近通報</b> ${alert.time || ""}｜${alert.level || ""}｜${(alert.note || "").slice(0, 120)}</p>`
                : `<p class="muted">尚無自動通報（持續監看中）</p>`
            }`;
        }
        if (data.last_result?.auto_alert) {
          loadAlerts().catch(() => {});
        }
      } catch (e) {
        liveStatus("串流輪詢失敗");
      }
      return;
    }
    const liveVid = document.getElementById("liveVideo");
    const blob = await captureVideoToBlob(liveVid);
    if (blob) await liveSendFrameBlob(blob);
  }

  async function startLiveAnalysis() {
    if (liveRunning) return;
    const btnStart = document.getElementById("btnLiveStart");
    const btnStop = document.getElementById("btnLiveStop");
    try {
      liveStatus("建立 session…");
      liveRtspMode = false;
      await liveStartSession(activeMode || "live");

      const rtspVal = (document.getElementById("rtsp")?.value || "").trim();
      const useRtspPipeline =
        rtspVal.startsWith("rtsp://") ||
        (activeMode === "cam" && rtspVal.startsWith("/media/"));

      if (useRtspPipeline) {
        const rr = await fetch("/api/vision/live/rtsp/start", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ session_id: liveSessionId, url: rtspVal }),
        });
        const rd = await rr.json().catch(() => ({}));
        if (!rr.ok) throw new Error(typeof rd.detail === "string" ? rd.detail : "RTSP 啟動失敗");
        liveRtspMode = true;
        const liveVid = document.getElementById("liveVideo");
        if (liveVid) liveVid.style.display = "none";
        liveStatus("RTSP／本機 mp4 模擬抽幀中（後端 ~4FPS）…");
      } else if (activeMode === "cam") {
        await startWebcam();
        liveStatus("Webcam 即時分析中…");
      } else if (activeMode === "yt" || activeMode === "local" || activeMode === "upload") {
        const liveVid = document.getElementById("liveVideo");
        if (activeMode === "local") {
          // 本地即時改打未標註事故裁切，避免標註片框上加框
          liveVid.style.display = "";
          liveVid.srcObject = null;
          liveVid.src = mediaUrl("/media/clip_accident.mp4");
          try {
            await liveVid.play();
          } catch (_) {}
        } else {
          const srcVid = pickLiveSourceVideo();
          if (!srcVid || (!srcVid.src && !srcVid.currentSrc && srcVid.readyState < 2)) {
            throw new Error("請先載入／播放來源影片（YT 未標註原片或上傳片）");
          }
          await bindLiveVideoElement(srcVid);
          try {
            await srcVid.play();
          } catch (_) {}
        }
        liveStatus("邊播邊分析中（瀏覽器畫框）…");
      } else {
        throw new Error("未知來源模式");
      }

      liveRunning = true;
      liveFpsTick = performance.now();
      liveFrameCount = 0;
      if (btnStart) btnStart.disabled = true;
      if (btnStop) btnStop.disabled = false;
      liveTimer = setInterval(() => {
        liveTick().catch((e) => console.warn(e));
      }, LIVE_INTERVAL_MS);
    } catch (e) {
      liveStatus(e.message || String(e));
      await stopLiveAnalysis();
    }
  }

  async function stopLiveAnalysis() {
    liveRunning = false;
    if (liveTimer) {
      clearInterval(liveTimer);
      liveTimer = null;
    }
    if (liveSessionId) {
      try {
        if (liveRtspMode) {
          await fetch(
            `/api/vision/live/rtsp/stop?session_id=${encodeURIComponent(liveSessionId)}`,
            { method: "POST" }
          );
        }
        await fetch(`/api/vision/live/stop?session_id=${encodeURIComponent(liveSessionId)}`, {
          method: "POST",
        });
      } catch (_) {}
    }
    liveSessionId = null;
    liveRtspMode = false;
    stopWebcam();
    const liveVid = document.getElementById("liveVideo");
    if (liveVid) {
      liveVid.removeAttribute("src");
      liveVid.load?.();
      liveVid.style.display = "none";
    }
    const canvas = document.getElementById("liveCanvas");
    if (canvas) {
      const ctx = canvas.getContext("2d");
      ctx && ctx.clearRect(0, 0, canvas.width, canvas.height);
    }
    const btnStart = document.getElementById("btnLiveStart");
    const btnStop = document.getElementById("btnLiveStop");
    if (btnStart) btnStart.disabled = false;
    if (btnStop) btnStop.disabled = true;
    liveStatus("已停止即時分析");
    const sp = document.getElementById("liveSpeedPanel");
    if (sp) {
      sp.innerHTML = `<p class="muted">已停止。再按開始即可重算像素速度與馬路格。</p>`;
    }
  }

  function analysisHtml(data, best) {
    const cause = data?.cause || {};
    const linked = data?.linked_improve || {};
    const traj = cause.traj || {};
    const infraYes = cause.infra_gap_possible === true;
    const infraLabel = infraYes
      ? "可能相關（軌跡＋待對讀①）"
      : cause.infra_gap_possible === false
        ? "軌跡端偏低（仍以①為主）"
        : "—";
    const tags = (cause.cause_tags || [])
      .map((t) => `<span class="chip">${t}</span>`)
      .join(" ");
    const narrative = cause.narrative
      ? `<br/><span class="muted">示範說明：${cause.narrative}</span>`
      : "";
    const trajFixes = (cause.infra_fixes || linked.traj_fixes || [])
      .map((f) => `<li>${f}</li>`)
      .join("");
    const trajMetrics =
      traj.n_vehicle_trails != null || traj.n_active_trails != null
        ? `<p style="margin:0.35rem 0 0"><b>軌跡指標</b>：車輛軌跡 ${traj.n_vehicle_trails ?? traj.n_active_trails ?? 0}
          ${traj.n_active_trails != null ? `｜在場 ${traj.n_active_trails}` : ""}
          ${traj.n_exited_trails != null ? `｜已離場刪線 ${traj.n_exited_trails}` : ""}
          ｜交會 ${traj.n_path_crossings ?? 0}
          ｜接近 ${traj.n_approaches ?? 0}
          ｜轉向 ${traj.n_turning ?? 0}
          ｜平均位移 ${traj.mean_displacement_px ?? "—"}px
          ${
            (traj.cross_pairs || []).length
              ? `｜交會組 ${(traj.cross_pairs || []).join("、")}`
              : ""
          }
          ${
            (traj.conflict_vehicles || []).length
              ? `｜<b style="color:#c62828">衝突車 ${(traj.conflict_vehicles || []).join("、")}</b>`
              : ""
          }
          ${
            traj.trail_policy
              ? `<br/><span class="muted">${traj.trail_policy}</span>`
              : ""
          }</p>`
        : "";
    return `
      <div class="info-box" style="margin:0 0 0.65rem">
        <b>一、車禍分析（依車輛軌跡）</b><br/>
        風險等級：<b>${best?.level || data?.demo_level || "—"}</b>｜代理分數 <b>${best?.score ?? data?.demo_score ?? "—"}</b><br/>
        ${cause.cause_text || "—"} ${tags ? `<span style="margin-left:0.25rem">${tags}</span>` : ""}${narrative}
        ${trajMetrics}
        <span class="muted">${best?.report || best?.advice || ""}</span>
        ${
          (data?.speeds || []).length
            ? `<p style="margin:0.45rem 0 0"><b>像素速度</b>（${data.speed_unit || "px/s"}｜非 km/h）：${(data.speeds || [])
                .slice(0, 8)
                .map((s) => `#${s.track_id} ${s.cls_zh || ""} ${Math.round(s.speed_px_s || 0)}｜${s.grid_cell || "—"}`)
                .join("；")}</p>
               <span class="muted">${data.speed_note || "同格／同列才可比相對快慢"}</span>`
            : ""
        }
      </div>
      <div class="info-box" style="margin:0">
        <b>二、建設問題（軌跡推導＋對讀①）</b><br/>
        是否可能為建設不足：<b>${infraLabel}</b><br/>
        ${cause.infra_note || "—"}<br/>
        ${
          trajFixes
            ? `<p style="margin:0.45rem 0 0"><b>軌跡導向改善</b></p><ul class="muted" style="margin:0.25rem 0 0.5rem">${trajFixes}</ul>`
            : ""
        }
        <b>對讀①如何改</b>：${
          linked.name
            ? `路段「${linked.name}」→ ${linked.how_to_fix || linked.improve_short || linked.improve_plan || "—"}`
            : linked.how_to_fix || "尚無①路段對照（請確認主系統有資料包）"
        }<br/>
        ${
          linked.reasons_text
            ? `<span class="muted"><b>①原因摘錄</b>：${linked.reasons_text}</span><br/>`
            : ""
        }
        ${
          linked.improve_plan && linked.improve_plan !== linked.improve_short
            ? `<span class="muted"><b>①工法／計畫</b>：${linked.improve_plan}</span><br/>`
            : ""
        }
        <span class="muted">以車輛軌跡幾何為主做示意；不能證明「就是建設不足」。建設排序以① NB＋EB 為主。</span>
      </div>`;
  }

  function beforeAfterHtml(ba) {
    if (!ba) return "";
    const conf = (ba.conflict_vehicles || [])
      .map((c) => `<span class="chip" style="border-color:#c62828;color:#c62828">${c}</span>`)
      .join(" ");
    const side = (sideKey) => {
      const s = ba[sideKey] || {};
      if (!s.trajectory_image) return `<p class="muted">${s.label || sideKey}：無軌跡</p>`;
      const sc = (s.conflict_vehicles || [])
        .map((c) => `<span class="chip">${c}</span>`)
        .join(" ");
      return `
        <div class="panel stack" style="padding:0.55rem;margin:0">
          <div class="eyebrow">${s.label || sideKey}</div>
          <img src="${mediaUrl(s.trajectory_image)}" alt="${sideKey}"
            style="width:100%;border-radius:8px;border:1px solid var(--line);margin-top:0.3rem" />
          <p class="muted" style="margin:0.3rem 0 0">衝突車：${sc || "—"}</p>
          <p class="muted" style="margin:0.2rem 0 0">${s.cause_text || ""}</p>
        </div>`;
    };
    return `
      <div class="panel stack" style="padding:0.65rem;margin:0.65rem 0 0;border:1px solid #c62828">
        <div class="eyebrow">Before / After</div>
        <h3 style="margin:0.2rem 0 0.4rem">事故前／後軌跡對比</h3>
        <p class="muted" style="margin:0 0 0.45rem">${ba.note || "左前右後；粗紅＝衝突車"}</p>
        <p style="margin:0 0 0.45rem"><b>衝突車輛</b>：${conf || "—"}</p>
        ${
          ba.compare_image
            ? `<img src="${mediaUrl(ba.compare_image)}" alt="before-after"
                style="width:100%;border-radius:8px;border:1px solid var(--line);margin-bottom:0.55rem" />`
            : ""
        }
        <div class="duo" style="grid-template-columns:1fr 1fr;gap:0.55rem">${side("before")}${side("after")}</div>
      </div>`;
  }

  function trajBlockHtml(data) {
    const conf = (data?.conflict_vehicles || (data?.cause && data.cause.traj && data.cause.traj.conflict_vehicles) || [])
      .map((c) => `<span class="chip" style="border-color:#c62828;color:#c62828">${c}</span>`)
      .join(" ");
    const main = data?.trajectory_image
      ? `<img src="${mediaUrl(data.trajectory_image)}" alt="trajectories"
          style="width:100%;border-radius:8px;border:1px solid var(--line);margin-top:0.35rem" />`
      : `<p class="muted">尚無軌跡圖（媒體載入中或偵測為空）。</p>`;
    const nFrames = Number(data?.n_frames || 0);
    const note =
      nFrames <= 1
        ? "靜圖／單幀：彩色箭頭＝示意方向；粗紅＝衝突車。"
        : "多影格：彩色＝一般車軌跡；粗紅＋CONFLICT＝衝突車。";
    return `
      <div class="panel stack" style="padding:0.65rem;margin:0">
        <div class="eyebrow">行駛／衝突軌跡圖</div>
        ${main}
        <p style="margin:0.35rem 0 0"><b>衝突車輛</b>：${conf || "—"}</p>
        <p class="muted" style="margin:0.25rem 0 0">${note}</p>
        ${beforeAfterHtml(data?.before_after)}
      </div>`;
  }

  function paintSharedAnalysis(data, opts = {}) {
    const mode = opts.mode || data?.mode || activeMode || "yt";
    const best = data?.best || {};
    const hint = document.getElementById("sharedAnalysisHint");
    const modeLabel =
      mode === "yt" ? "YouTube 線上示範" : mode === "local" ? "本地模擬影片" : "上傳／影片連結分析";
    if (hint) {
      hint.textContent = `目前來源：${modeLabel}｜影格 ${data?.n_frames ?? "—"}｜追蹤 ${data?.n_tracks ?? "—"}`;
    }
    const traj = document.getElementById("sharedTrajBox");
    if (traj) traj.innerHTML = trajBlockHtml(data);
    const body = document.getElementById("sharedAnalysisBody");
    if (body) body.innerHTML = analysisHtml(data, best);

    // 各來源內嵌軌跡預覽
    if (mode === "yt") {
      const box = document.getElementById("ytTrajBox");
      if (box) {
        const hasFig = !!(data?.trajectory_image || data?.before_after || best?.image);
        box.style.display = hasFig ? "" : "none";
        // 預標註靜幀／片保持 setYt 策展圖；軌跡與分析圖放這裡，避免蓋掉右側對照又像「沒變」
        box.innerHTML = hasFig
          ? `${best?.image ? `<p class="muted" style="margin:0 0 0.35rem">外網原片 YOLO 分析幀（下方軌跡區；右側為預標註對照）</p><img src="${mediaUrl(best.image)}" alt="yolo-best" style="width:100%;border-radius:8px;border:1px solid var(--line);margin-bottom:0.45rem" />` : ""}${trajBlockHtml(data)}`
          : `<p class="muted">尚無軌跡圖：請確認 raw/_yt_raw 原片或稍候重試。</p>`;
      }
    }
    if (mode === "local") {
      const box = document.getElementById("localTrajBox");
      if (box) {
        box.style.display = data?.trajectory_image || data?.before_after ? "" : "none";
        box.innerHTML = data?.trajectory_image || data?.before_after ? trajBlockHtml(data) : "";
      }
      const baBox = document.getElementById("localBeforeAfterBox");
      if (baBox) {
        baBox.innerHTML = data?.before_after
          ? beforeAfterHtml(data.before_after)
          : `<p class="muted">尚無事故前／後對比（本地片分析中或失敗時會留空；可切回「播放本地模擬影片」再試）。</p>`;
      }
      const still = document.getElementById("localAnnStill");
      if (still && best?.image) {
        still.src = mediaUrl(best.image);
        still.style.display = "";
      }
    }
    if (mode === "upload") {
      const box = document.getElementById("uploadTrajBox");
      if (box) {
        box.style.display = data?.trajectory_image ? "" : "none";
        box.innerHTML = data?.trajectory_image ? trajBlockHtml(data) : "";
      }
      const panel = document.getElementById("uploadAnalysisPanel");
      const ab = document.getElementById("uploadAnalysisBody");
      if (panel && ab) {
        panel.style.display = "";
        ab.innerHTML = analysisHtml(data, best);
      }
    }

    // 風險面板：YouTube 示範保留策展分數，其餘用 YOLO best
    if (mode === "yt" && data?.demo_detail) {
      paintRisk(data.demo_level || best.level || current, data.demo_detail, data.place);
    } else if (best?.level) {
      paintRisk(best.level, best.detail || { score: best.score }, data?.place || "");
    }
  }

  let sourceReportSeq = 0;
  async function refreshSourceReport(mode) {
    const m = mode || activeMode || "yt";
    if (m === "upload") return null;
    const seq = ++sourceReportSeq;
    sourceReportBusy = true;
    const hint = document.getElementById("sharedAnalysisHint");
    if (hint) hint.textContent = `載入${m === "yt" ? "YouTube 外網原片" : "本地"}軌跡與事故分析…（首次需重跑 YOLO，可能数十秒）`;
    const ytBox = document.getElementById("ytTrajBox");
    if (m === "yt" && ytBox && !ytBox.innerHTML.trim()) {
      ytBox.style.display = "";
      ytBox.innerHTML = `<p class="muted">正在對外網原片跑 YOLO／軌跡，請稍候…</p>`;
    }
    try {
      const level = m === "local" ? "高" : current || "中";
      const res = await fetch(
        `/api/vision/source-report?mode=${encodeURIComponent(m)}&level=${encodeURIComponent(level)}&_=${Date.now()}`
      );
      const data = await res.json().catch(() => ({}));
      if (seq !== sourceReportSeq) return null; // 已切到其他等級／來源
      if (!res.ok) {
        const msg = typeof data.detail === "string" ? data.detail : "來源分析載入失敗";
        if (hint) hint.textContent = msg;
        if (m === "yt" && ytBox) ytBox.innerHTML = `<p class="muted">${msg}</p>`;
        return null;
      }
      paintSharedAnalysis(data, { mode: m });
      return data;
    } catch (e) {
      if (seq !== sourceReportSeq) return null;
      if (hint) hint.textContent = "來源分析載入失敗（請確認伺服器／YOLO）";
      if (m === "yt" && ytBox) {
        ytBox.style.display = "";
        ytBox.innerHTML = `<p class="muted">來源分析載入失敗（請確認伺服器／YOLO／_yt_raw 原片）。</p>`;
      }
      throw e;
    } finally {
      if (seq === sourceReportSeq) sourceReportBusy = false;
    }
  }

  function paintRisk(level, detail, place) {
    const score = Number(detail?.score || 0);
    const badge = document.getElementById("riskBadge");
    badge.className = `risk-badge ${LEVEL_CLASS[level] || "level-mid"}`;
    document.getElementById("levelBig").textContent = level;
    document.getElementById("scoreBig").textContent = score;
    document.getElementById("riskMetrics").innerHTML = `
      <div class="metric"><div class="k">P 行人</div><div class="v">${detail?.n_person ?? 0}</div></div>
      <div class="metric"><div class="k">C 汽車</div><div class="v">${detail?.n_car ?? 0}</div></div>
      <div class="metric"><div class="k">M 機車</div><div class="v">${detail?.n_motorcycle ?? 0}</div></div>
      <div class="metric"><div class="k">V 載具</div><div class="v">${detail?.n_vehicle ?? ((detail?.n_car ?? 0) + (detail?.n_motorcycle ?? 0) + (detail?.n_bus ?? 0) + (detail?.n_truck ?? 0) + (detail?.n_bicycle ?? 0))}</div></div>
      <div class="metric"><div class="k">X 衝突</div><div class="v">${detail?.n_conflicts ?? 0}</div></div>`;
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
    // 載入未標註原片供即時分析
    const rawVid = document.getElementById("ytRawVid");
    if (rawVid) {
      api(`/api/vision/raw-demo?level=${encodeURIComponent(level)}`)
        .then((pack) => {
          if (pack?.video) {
            rawVid.src = mediaUrl(pack.video);
            rawVid.load();
          } else {
            rawVid.removeAttribute("src");
            rawVid.load();
          }
        })
        .catch(() => {});
    }
    if (activeMode === "yt") {
      refreshSourceReport("yt").catch((e) => console.warn("yt source-report", e));
    }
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
        <td>${escHtml(a.level || "—")}</td>
        <td>${escHtml(a.place || "—")}</td>
        <td>${escHtml(a.source || "—")}</td>
        <td>${escHtml(a.status || "模擬通報")}</td>
        <td>${escHtml(a.note || "—")}</td>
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
    if (activeMode === "local") {
      refreshSourceReport("local").catch((e) => console.warn("local source-report", e));
    }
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
    tlChart = drawChart("tlChart", {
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

  let lastAnalyzePack = null;

  function analyzePlaceValue() {
    return (document.getElementById("analyzePlace")?.value || "").trim() || "上傳／連結分析（示意）";
  }

  function paintAnalyzeResult(data) {
    lastAnalyzePack = data || null;
    const best = data?.best || {};
    lastUploadBest = best;
    const place = data?.place || analyzePlaceValue();
    if (data && !data.mode) data.mode = "upload";
    if (data && !data.place) data.place = place;

    const msg = document.getElementById("uploadMsg");
    if (msg) {
      msg.textContent =
        data?.summary ||
        `完成：${data?.n_frames ?? 0} 影格｜最高 ${best.level}（分數 ${best.score}）`;
    }
    const legend = data?.legend || {};
    const lc = data?.level_counts || {};
    const legendLine = Object.keys(legend).length
      ? `<p class="muted"><b>圖例</b>：${Object.entries(legend)
          .map(([k, v]) => `${k}=${v}`)
          .join("｜")}</p>`
      : "";

    const sum = document.getElementById("uploadSummary");
    if (sum) {
      sum.style.display = "";
      sum.innerHTML = `
        <p><b>分析回報</b>：${data?.summary || "—"}</p>
        <p><b>來源</b>：${data?.source || "—"}｜影格 ${data?.n_frames ?? 0}
          ｜追蹤 ${data?.n_tracks ?? "—"}
          ｜高 ${lc["高"] ?? 0}／中 ${lc["中"] ?? 0}／低 ${lc["低"] ?? 0}</p>
        ${legendLine}
        <p class="muted">${data?.disclaimer || "延伸 demo｜非真 110"}</p>`;
    }

    const draft = document.getElementById("uploadAlertDraft");
    if (draft) {
      draft.style.display = "";
      draft.textContent = data?.alert_draft || "";
    }
    const box = document.getElementById("alertCopyBox");
    if (box && data?.alert_draft) box.textContent = data.alert_draft;

    const btnUp = document.getElementById("btnAlertUpload");
    if (btnUp) btnUp.disabled = !best.level;
    const btnCopy = document.getElementById("btnFillUploadCopy");
    if (btnCopy) btnCopy.disabled = !data?.alert_draft;

    document.getElementById("uploadResult").innerHTML = (data?.frames || [])
      .map((f) => {
        const t = f.t_sec != null ? `｜約 ${f.t_sec}s` : "";
        const peak = best && f.frame === best.frame ? " <span class=\"chip\">峰值</span>" : "";
        const d = f.detail || {};
        const metrics =
          `P${d.n_person ?? "—"} C${d.n_car ?? "—"} M${d.n_motorcycle ?? "—"} ` +
          `V${d.n_vehicle ?? "—"} X${d.n_conflicts ?? "—"}`;
        return `<div class="panel stack">
          <img src="${mediaUrl(f.image)}" alt="annotated" style="width:100%;border-radius:8px;border:1px solid var(--line)" />
          <p>影格 ${f.frame}${t}${peak}｜等級 <b>${f.level}</b>｜分數 ${f.score}｜${metrics}</p>
          <p class="muted">${f.report || ""}｜圖上含軌跡／方向箭頭／衝突連線</p>
        </div>`;
      })
      .join("");

    paintSharedAnalysis(data, { mode: "upload" });
  }

  async function analyzeUpload() {
    const file = document.getElementById("uploadFile").files?.[0];
    const msg = document.getElementById("uploadMsg");
    if (!file) {
      msg.textContent = "請先選擇本機圖檔或短影片。";
      return;
    }
    msg.textContent = "分析上傳檔中…（YOLO 首次可能較久）";
    const fd = new FormData();
    fd.append("file", file);
    const res = await fetch("/api/vision/analyze", { method: "POST", body: fd });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = typeof data.detail === "string" ? data.detail : `分析失敗（${res.status}）`;
      msg.textContent = detail;
      return;
    }
    if (data && !data.place) data.place = analyzePlaceValue();
    paintAnalyzeResult(data);
  }

  async function analyzeUrl() {
    const url = (document.getElementById("analyzeUrl")?.value || "").trim();
    const msg = document.getElementById("uploadMsg");
    if (!url) {
      msg.textContent = "請貼上 YouTube 連結或圖片網址。";
      return;
    }
    const maxSec = Number(document.getElementById("analyzeMaxSec")?.value || 35);
    msg.textContent = "抓取連結並分析中…（YouTube 需外網，可能需數十秒）";
    const res = await fetch("/api/vision/analyze-url", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url,
        max_sec: maxSec,
        place: analyzePlaceValue(),
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = typeof data.detail === "string" ? data.detail : `分析失敗（${res.status}）`;
      msg.textContent = detail;
      return;
    }
    paintAnalyzeResult(data);
  }

  async function init() {
    const meta = await api("/api/meta");
    if (meta.caption) document.getElementById("brandSub").textContent = meta.caption;
    const pageScope = document.getElementById("page3Scope");
    if (pageScope) {
      const city = meta.city?.label || meta.city_label || "";
      const dist = meta.district || meta.focus_label || "";
      const where = [city, dist].filter(Boolean).join("／") || "目前分析範圍";
      pageScope.textContent = `${where}｜影片為公開事故示意＋YOLO｜非真實 CCTV／110｜對讀①為同範圍路段卡（≠影片路口）`;
    }

    const demoPack = await api("/api/vision/demos");
    document.getElementById("rulesBox").textContent = demoPack.rules || "";
    (demoPack.demos || []).forEach((d) => { demos[d.level] = d; });

    try {
      const linked = await api("/api/vision/linked-segment");
      const s = linked.segment || {};
      const note =
        linked.link_note ||
        "右側對讀＝版面①目前範圍的事故風險路段；上方 YouTube／裁切為公開事故示意片，不是同一路口監視器。";
      document.getElementById("linkedBox").innerHTML = `
        <p class="info-box" style="margin:0 0 0.55rem">${note}</p>
        <div class="metric-row">
          <div class="metric"><div class="k">對照地點（①）</div><div class="v" style="font-size:1rem">${s.name || "—"}</div></div>
          <div class="metric"><div class="k">近一年件數</div><div class="v">${s.y_114 ?? s.y_113 ?? "—"}</div></div>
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
      el.addEventListener("change", () => {
        setYt(el.value);
        refreshAlertCopyStory(el.value);
      });
    });
    const btnCopy = document.getElementById("btnFillAlertCopy");
    if (btnCopy) {
      btnCopy.addEventListener("click", () => refreshAlertCopyStory(current));
    }
    refreshAlertCopyStory(current);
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
          place: "本地模擬監視（示意）",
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
    const btnAnalyzeUrl = document.getElementById("btnAnalyzeUrl");
    if (btnAnalyzeUrl) {
      btnAnalyzeUrl.addEventListener("click", () => {
        analyzeUrl().catch((e) => {
          console.error(e);
          document.getElementById("uploadMsg").textContent =
            "連結分析失敗：請確認外網、yt-dlp，或改上傳本機檔。";
        });
      });
    }
    const btnFillUploadCopy = document.getElementById("btnFillUploadCopy");
    if (btnFillUploadCopy) {
      btnFillUploadCopy.addEventListener("click", () => {
        const draft = lastAnalyzePack?.alert_draft;
        const box = document.getElementById("alertCopyBox");
        const draftBox = document.getElementById("uploadAlertDraft");
        if (draft && box) box.textContent = draft;
        if (draft && draftBox) {
          draftBox.style.display = "";
          draftBox.textContent = draft;
        }
        document.getElementById("alertMsgUpload").textContent = draft
          ? "已填入上方／本區通報文案（可口述）。"
          : "尚無分析結果。";
      });
    }
    const btnAlertUpload = document.getElementById("btnAlertUpload");
    if (btnAlertUpload) {
      btnAlertUpload.addEventListener("click", async () => {
        if (!lastUploadBest) return;
        const pack = lastAnalyzePack || {};
        try {
          await postAlert({
            level: lastUploadBest.level || "中",
            place: pack.place || analyzePlaceValue(),
            note:
              pack.summary ||
              `YOLO 分析｜等級 ${lastUploadBest.level}｜分數 ${lastUploadBest.score ?? "—"}`,
            source: pack.source || "upload",
            youtube_url: pack.youtube_url || "",
            detail: lastUploadBest.detail || lastUploadBest,
          });
          document.getElementById("alertMsgUpload").textContent =
            `已寫入｜等級 ${lastUploadBest.level}（分數 ${lastUploadBest.score ?? "—"}）｜來源 ${pack.source || "upload"}`;
        } catch (e) {
          document.getElementById("alertMsgUpload").textContent = "通報寫入失敗。";
        }
      });
    }

    const localVid = document.getElementById("localVid");
    if (localVid) bindLocalVidWatch(localVid);

    document.getElementById("btnLiveStart")?.addEventListener("click", () => {
      if (activeMode === "public") {
        startPublicStream({ watchMode: false }).catch((e) => liveStatus(e.message || String(e)));
        return;
      }
      startLiveAnalysis().catch((e) => liveStatus(e.message || String(e)));
    });
    document.getElementById("btnLiveStop")?.addEventListener("click", () => {
      stopLiveAnalysis().catch(() => {});
      const msg = document.getElementById("publicLiveMsg");
      if (msg) msg.textContent = "已停止公開直播分析。";
    });
    document.getElementById("btnPublicLive")?.addEventListener("click", () => {
      startPublicStream({ watchMode: false }).catch((e) => {
        const msg = document.getElementById("publicLiveMsg");
        if (msg) msg.textContent = e.message || String(e);
      });
    });
    document.getElementById("btnPublicWatch")?.addEventListener("click", () => {
      startPublicStream({ watchMode: true }).catch((e) => {
        const msg = document.getElementById("publicLiveMsg");
        if (msg) msg.textContent = e.message || String(e);
      });
    });
    document.getElementById("btnPublicStop")?.addEventListener("click", () => {
      stopLiveAnalysis().catch(() => {});
      const msg = document.getElementById("publicLiveMsg");
      if (msg) msg.textContent = "已停止。";
    });
    document.getElementById("uploadFile")?.addEventListener("change", () => {
      const f = document.getElementById("uploadFile").files?.[0];
      const uv = document.getElementById("uploadLiveVid");
      if (!uv) return;
      if (uv._objUrl) URL.revokeObjectURL(uv._objUrl);
      if (f && String(f.type || "").startsWith("video/")) {
        uv._objUrl = URL.createObjectURL(f);
        uv.src = uv._objUrl;
      } else if (f && String(f.type || "").startsWith("image/")) {
        uv._objUrl = URL.createObjectURL(f);
        uv.poster = uv._objUrl;
        uv.removeAttribute("src");
      }
    });

    setYt("中");
    setMode("yt");
    syncLocalSevere();
    await loadAlerts();
    refreshSourceReport("yt").catch((e) => console.warn("init source-report", e));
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
    const host = location.hostname || "";
    const localHint =
      host === "127.0.0.1" || host === "localhost"
        ? "請確認本機已啟動：uvicorn web.server:app --host 127.0.0.1 --port 8000"
        : "若開外網頁：請關 FortiClient VPN 後硬重新整理；或改開本機 http://127.0.0.1:8000/vision";
    alert(`影像頁載入失敗（${e && e.message ? e.message : e}）。\n${localHint}`);
  });
})();
