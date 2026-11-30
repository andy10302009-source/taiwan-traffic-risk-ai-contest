"""版面 3：影片模擬監視＋事故風險等級＋模擬通報（延伸）。"""

from __future__ import annotations

import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from app.common import ALERTS, FEAT, MODELS, RISK, ROOT, format_reasons, improve_text, place_label

# 線上 YouTube demo：三級路口監測情境（第三方公開；非本隊 CCTV、不下載重製）
# 等級對應本系統 高／中／低；內容為示意解說，非逐幀自動判定。
YT_DEMOS = [
    {
        "key": "sev_high",
        "level": "高",
        "severity_label": "嚴重",
        "label": "嚴重｜可能有重大傷亡",
        "video_id": "rWdVBVlCPV8",
        "url": "https://www.youtube.com/watch?v=rWdVBVlCPV8",
        "place": "台中北屯・南興三路／順興街口",
        "why": "無號誌路口碰撞、傷者彈飛需救護；示意「重大傷亡風險→立即模擬通報／救援」。",
        "cause": "無號誌路口未停讓／視線死角導致路口衝突；騎士遭撞彈飛，屬重大傷亡風險。",
        "video_info": {
            "source": "行車紀錄器／公開事故影片",
            "road": "無號誌丁字／交叉路口",
            "parties": "汽機車多方衝突",
            "time_of_day": "日間",
        },
        "detail": {
            "n_person": 2,
            "n_car": 1,
            "n_motorcycle": 2,
            "n_conflicts": 4,
            "score": 14,
            "level": "高",
            "note": "嚴重級示意：可能重大傷亡",
        },
        "score": 14,
    },
    {
        "key": "sev_mid",
        "level": "中",
        "severity_label": "中等",
        "label": "中等｜人車損傷、影響車流",
        "video_id": "eL5HK4Vzhuk",
        "url": "https://www.youtube.com/watch?v=eL5HK4Vzhuk",
        "place": "台中烏日・中山路二段／三民街口",
        "why": "左轉汽車與直行機車碰撞（無整塊馬賽克）；事故約第 10 秒，示意「中等→備查／加強監看」。",
        "cause": "汽車左轉未禮讓對向／側向直行機車，動線交織導致碰撞；機車倒地、路口車流受阻。",
        "video_info": {
            "source": "行車紀錄器／公開事故影片",
            "road": "市區幹道交叉口（近超商）",
            "parties": "左轉汽車 × 直行機車",
            "time_of_day": "日間晴朗",
        },
        "detail": {
            "n_person": 1,
            "n_car": 2,
            "n_motorcycle": 2,
            "n_conflicts": 2,
            "score": 6,
            "level": "中",
            "note": "中等級示意：損傷＋車流影響",
        },
        "score": 6,
    },
    {
        "key": "sev_low",
        "level": "低",
        "severity_label": "輕微",
        "label": "輕微｜小挫傷／擦撞",
        "video_id": "aXnCRkBFiBs",
        "url": "https://www.youtube.com/watch?v=aXnCRkBFiBs",
        "place": "新竹竹東・中興路四段｜後照鏡輕微擦撞",
        "why": "後照鏡／輕接觸類擦撞；示意「僅小挫傷或擦撞→持續監看、通常不必急報」。",
        "cause": "車道寬度不足或距離判斷失誤，兩車後照鏡輕擦；無明顯倒地，屬輕微財損／擦撞。",
        "video_info": {
            "source": "行車紀錄器／公開事故影片",
            "road": "一般市區車道並排／交會",
            "parties": "兩車後照鏡輕接觸",
            "time_of_day": "日間",
        },
        "detail": {
            "n_person": 0,
            "n_car": 2,
            "n_motorcycle": 0,
            "n_conflicts": 0,
            "score": 2,
            "level": "低",
            "note": "輕微級示意：小挫傷／擦撞",
        },
        "score": 2,
    },
]


def embed_youtube(video_id: str, height: int = 420) -> None:
    components.html(
        f"""
        <iframe width="100%" height="{height}"
          src="https://www.youtube.com/embed/{video_id}?rel=0"
          title="YouTube demo" frameborder="0"
          allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture"
          allowfullscreen
          style="border-radius:8px;max-width:960px;"></iframe>
        """,
        height=height + 20,
    )

CLS = {0: "person", 2: "car", 3: "motorcycle"}
COLORS = {"person": (40, 180, 40), "car": (40, 40, 220), "motorcycle": (220, 140, 40)}
LEVEL_STYLE = {
    "低": {"color": "#2ca02c", "emoji": "●", "advice": "持續監看；無需模擬通報。"},
    "中": {"color": "#fd8d3c", "emoji": "●", "advice": "建議加強留意；可模擬通報警局備查。"},
    "高": {"color": "#d62728", "emoji": "●", "advice": "建議模擬通報警局／救援（僅寫入 log，非真報案）。"},
}

DEMO_VIDEO = ROOT / "raw" / "vision_demo" / "yongkang_risk_sim.mp4"
DEMO_META = ROOT / "raw" / "vision_demo" / "yongkang_risk_sim.json"

RULES = """
風險分數（示意代理，非真實事故判定）：
- 每人框 +1，每車／機框 +1
- 人與車／機框 IoU>0.05 或中心距 < 短邊 40% → 每次衝突 +3
- 機車數 ≥3 → +2；人≥3 且車／機≥2 → +2
映射：分數 <4 低｜4–8 中｜≥9 高
"""


def load_alerts() -> list:
    ALERTS.mkdir(parents=True, exist_ok=True)
    path = ALERTS / "log.json"
    if not path.exists():
        path.write_text("[]", encoding="utf-8")
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_alert(entry: dict) -> None:
    logs = load_alerts()
    logs.insert(0, entry)
    logs = logs[:100]
    (ALERTS / "log.json").write_text(json.dumps(logs, ensure_ascii=False, indent=2), encoding="utf-8")


def load_demo_meta() -> dict:
    if DEMO_META.exists():
        return json.loads(DEMO_META.read_text(encoding="utf-8"))
    return {}


def iou(a, b) -> float:
    x1 = max(a[0], b[0])
    y1 = max(a[1], b[1])
    x2 = min(a[2], b[2])
    y2 = min(a[3], b[3])
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    if inter <= 0:
        return 0.0
    area_a = max(0, a[2] - a[0]) * max(0, a[3] - a[1])
    area_b = max(0, b[2] - b[0]) * max(0, b[3] - b[1])
    return inter / max(area_a + area_b - inter, 1e-9)


def score_detections(boxes: list[dict]) -> tuple[int, str, dict]:
    persons = [b for b in boxes if b["cls"] == "person"]
    vehicles = [b for b in boxes if b["cls"] in ("car", "motorcycle")]
    motos = [b for b in boxes if b["cls"] == "motorcycle"]
    score = len(boxes)
    conflicts = 0
    for p in persons:
        for v in vehicles:
            pa, va = p["xyxy"], v["xyxy"]
            cx1, cy1 = (pa[0] + pa[2]) / 2, (pa[1] + pa[3]) / 2
            cx2, cy2 = (va[0] + va[2]) / 2, (va[1] + va[3]) / 2
            dist = ((cx1 - cx2) ** 2 + (cy1 - cy2) ** 2) ** 0.5
            short = min(pa[2] - pa[0], pa[3] - pa[1], va[2] - va[0], va[3] - va[1])
            if iou(pa, va) > 0.05 or dist < 0.4 * max(short, 1):
                conflicts += 1
                score += 3
    if len(motos) >= 3:
        score += 2
    if len(persons) >= 3 and len(vehicles) >= 2:
        score += 2
    if score >= 9:
        level = "高"
    elif score >= 4:
        level = "中"
    else:
        level = "低"
    detail = {
        "n_person": len(persons),
        "n_car": len([b for b in boxes if b["cls"] == "car"]),
        "n_motorcycle": len(motos),
        "n_conflicts": conflicts,
        "score": score,
        "level": level,
    }
    return score, level, detail


def draw_boxes(frame, boxes):
    out = frame.copy()
    for b in boxes:
        x1, y1, x2, y2 = map(int, b["xyxy"])
        color = COLORS.get(b["cls"], (200, 200, 200))
        cv2.rectangle(out, (x1, y1), (x2, y2), color, 2)
        cv2.putText(
            out,
            f"{b['cls']} {b['conf']:.2f}",
            (x1, max(16, y1 - 6)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            color,
            1,
        )
    return out


def run_yolo_on_image(img_bgr: np.ndarray) -> tuple[np.ndarray, list[dict]]:
    from ultralytics import YOLO

    weights = MODELS / "yolov8n.pt"
    model = YOLO(str(weights) if weights.exists() else "yolov8n.pt")
    res = model.predict(img_bgr, verbose=False, conf=0.25)[0]
    boxes = []
    if res.boxes is not None:
        for box in res.boxes:
            cls_id = int(box.cls.item())
            name = CLS.get(cls_id)
            if not name:
                continue
            boxes.append(
                {
                    "cls": name,
                    "conf": float(box.conf.item()),
                    "xyxy": box.xyxy[0].tolist(),
                }
            )
    return draw_boxes(img_bgr, boxes), boxes


def frames_from_upload(data: bytes, suffix: str, max_frames: int = 8) -> list[np.ndarray]:
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(data)
        path = Path(tmp.name)
    if suffix.lower() in {".jpg", ".jpeg", ".png", ".bmp", ".webp"}:
        im = cv2.imread(str(path))
        path.unlink(missing_ok=True)
        return [im] if im is not None else []
    cap = cv2.VideoCapture(str(path))
    frames = []
    if cap.isOpened():
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        idxs = np.linspace(0, max(n - 1, 0), num=min(max_frames, max(n, 1)), dtype=int)
        for i in idxs:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
            ok, fr = cap.read()
            if ok:
                frames.append(fr)
    cap.release()
    path.unlink(missing_ok=True)
    return frames


def level_badge_html(level: str, score: int) -> str:
    sty = LEVEL_STYLE.get(level, LEVEL_STYLE["低"])
    return f"""
    <div style="border:3px solid {sty['color']};border-radius:12px;padding:18px 22px;
    background:linear-gradient(135deg,#111 0%,#1a1a1a 100%);text-align:center;">
      <div style="font-size:14px;color:#aaa;letter-spacing:2px;">事故風險等級</div>
      <div style="font-size:56px;font-weight:800;color:{sty['color']};line-height:1.1;margin:6px 0;">{level}</div>
      <div style="font-size:18px;color:#eee;">代理分數 <b>{score}</b></div>
      <div style="font-size:12px;color:#888;margin-top:8px;">低 &lt;4　｜　中 4–8　｜　高 ≥9</div>
    </div>
    """


def render_risk_panel(level: str, detail: dict, place: str = ""):
    score = int(detail.get("score", 0))
    st.markdown(level_badge_html(level, score), unsafe_allow_html=True)
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("行人", detail.get("n_person", 0))
    m2.metric("汽車", detail.get("n_car", 0))
    m3.metric("機車", detail.get("n_motorcycle", 0))
    m4.metric("衝突代理", detail.get("n_conflicts", 0))
    if place:
        st.caption(f"監視點示意：{place}")
    st.info(LEVEL_STYLE.get(level, {}).get("advice", ""))


def pick_linked_segment(df: pd.DataFrame, missed: dict):
    """對讀主系統高風險路段，供影像頁對照。"""
    mid = missed.get("segment_id")
    if mid and mid in set(df["segment_id"]):
        row = df[df["segment_id"] == mid].iloc[0]
        return row
    if "r" in df.columns and len(df):
        return df.nlargest(1, "r").iloc[0]
    return None


def render(df, capture, missed, budgets, versions, snap):
    st.header("③ 影像風險與通報（延伸應用）")
    st.caption("永康區｜**影片模擬監視**＋YOLO 人／車／機＋事故風險等級（低／中／高）｜非真實 110")
    st.warning(
        "本頁為延伸 demo：影片為街景＋偵測框模擬；風險等級為代理規則，"
        "不是主模型。主預測請看版面 ① NB＋EB。"
    )
    with st.expander("風險規則（可重現）"):
        st.code(RULES)

    mode = st.radio(
        "來源",
        ["YouTube 線上示範", "播放本地模擬影片", "上傳畫面／短影片分析"],
        horizontal=True,
        key="p3_mode",
    )

    # —— 與主系統事故風險對讀 ——
    linked = pick_linked_segment(df, missed)
    with st.expander("對讀主系統事故風險（路段卡）", expanded=True):
        if linked is not None:
            place = place_label(linked)
            c1, c2, c3 = st.columns(3)
            c1.metric("對照地點", place)
            c2.metric("近一年件數", int(linked.get("y_114") or 0))
            c3.metric("單位風險 r", f"{float(linked.get('r') or 0):.3f}")
            st.write(f"**可能原因**：{format_reasons(linked.get('reasons'))}")
            st.write(f"**如何改善**：{improve_text(linked)}")
            st.caption("影像監視為示意位置；未做真實攝影機定位對準。")
        else:
            st.caption("尚無對照路段。")

    st.subheader("RTSP 延伸（假連線）")
    rtsp = st.text_input("RTSP 網址（示範欄位，不連真實攝影機）", value="rtsp://yongkang-demo/cam-zhongshan")
    st.caption("連線狀態：示範／未取流（競賽版只播本地模擬影片）")

    level = "低"
    detail = {"score": 0, "n_person": 0, "n_car": 0, "n_motorcycle": 0, "n_conflicts": 0, "level": "低"}
    source_name = ""
    ann_bgr = None
    place_label_txt = "永康監視示意"

    if mode.startswith("YouTube"):
        st.subheader("路口監測三級示範（YouTube）")
        st.caption(
            "三支公開路口影片對應 **嚴重／中等／輕微** → 系統風險 **高／中／低**。"
            "僅嵌入播放；非本隊 CCTV、不下載重製；非真實傷亡判定。"
        )
        # 嚴重度選片（預設中等，較適合一般解說）
        sev_opts = ["嚴重（高）", "中等（中）", "輕微（低）"]
        sev_pick = st.radio("路口嚴重度／對應影片", sev_opts, index=1, horizontal=True, key="p3_sev")
        demo = YT_DEMOS[{"嚴重（高）": 0, "中等（中）": 1, "輕微（低）": 2}[sev_pick]]
        level = demo["level"]
        detail = dict(demo["detail"])
        place_label_txt = demo.get("place") or demo["label"]
        source_name = f"youtube:{demo['video_id']}"

        # 三級對照卡
        c_a, c_b, c_c = st.columns(3)
        for col, d in zip((c_a, c_b, c_c), YT_DEMOS):
            active = d["key"] == demo["key"]
            with col:
                st.markdown(
                    f"{'▶️ ' if active else ''}"
                    f"**{d['severity_label']} → 風險{d['level']}**  \n"
                    f"{d['label'].split('｜', 1)[-1]}"
                )

        st.info(f"**{demo['severity_label']}（風險{level}）**：{demo['why']}")
        embed_youtube(demo["video_id"])
        st.markdown(f"[在 YouTube 開啟]({demo['url']})｜地點示意：{place_label_txt}")

        left, right = st.columns([1.1, 1])
        with left:
            render_risk_panel(level, detail, place_label_txt)
        with right:
            st.markdown("**三級怎麼講（評審 30 秒）**")
            st.write(
                {
                    "嚴重→高": "可能重大傷亡 → 模擬通報警局／救援（只寫 log）",
                    "中等→中": "人車損傷、車流受阻 → 備查／加強監看",
                    "輕微→低": "小挫傷／擦撞 → 持續監看，通常不必急報",
                }
            )
            st.caption("實際部署仍須人工確認；本頁不做真 110。")
            if st.button("依本級模擬通報", type="primary", key="p3_alert_yt"):
                entry = {
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "source": source_name,
                    "rtsp": rtsp,
                    "level": level,
                    "severity": demo["severity_label"],
                    "detail": detail,
                    "place": place_label_txt,
                    "youtube_url": demo["url"],
                    "status": "simulated",
                    "channel": "alerts/log.json",
                    "note": f"YouTube 三級demo｜{demo['severity_label']}→{level}；非真實110",
                }
                save_alert(entry)
                st.success(f"已模擬通報（{demo['severity_label']}／風險{level}）→ alerts/log.json")

    elif mode.startswith("播放本地"):
        meta = load_demo_meta()
        timeline = meta.get("timeline") or []
        peak = meta.get("peak") or {}
        st.subheader("模擬監視影片（永康・本地）")
        if DEMO_VIDEO.exists():
            st.video(str(DEMO_VIDEO))
            st.caption(
                f"時長約 {meta.get('duration_sec', '?')} 秒｜"
                f"等級分布 低{meta.get('level_counts', {}).get('低', 0)}／"
                f"中{meta.get('level_counts', {}).get('中', 0)}／"
                f"高{meta.get('level_counts', {}).get('高', 0)}｜"
                f"峰值「{peak.get('level', '?')}」分數 {peak.get('score', '?')}"
            )
        else:
            st.error("示範影片尚未產生，請執行 notebooks/13_make_vision_demo_video.py")

        # 時間軸風險等級
        if timeline:
            tdf = pd.DataFrame(timeline)[["t_sec", "level", "score", "place"]]
            st.markdown("#### 影片時間軸・事故風險等級")
            chart_df = tdf.set_index("t_sec")[["score"]]
            st.line_chart(chart_df, height=180)
            # 互動：拖到某秒看等級
            t_pick = st.slider(
                "檢視時間（秒）",
                0.0,
                float(tdf["t_sec"].max()),
                float(peak.get("t_sec", 0) or 0),
                0.1,
            )
            row = tdf.iloc[(tdf["t_sec"] - t_pick).abs().argmin()]
            level = str(row["level"])
            # 還原該幀 detail
            raw = next((x for x in timeline if abs(x["t_sec"] - float(row["t_sec"])) < 1e-6), None)
            detail = (raw or {}).get("detail") or {
                "score": int(row["score"]),
                "level": level,
                "n_person": 0,
                "n_car": 0,
                "n_motorcycle": 0,
                "n_conflicts": 0,
            }
            place_label_txt = str(row.get("place") or place_label_txt)
            source_name = DEMO_VIDEO.name

            left, right = st.columns([1.1, 1])
            with left:
                render_risk_panel(level, detail, place_label_txt)
            with right:
                # 等級時間分布表
                st.markdown("**等級片段摘要**")
                segs = []
                cur = timeline[0]["level"]
                start = timeline[0]["t_sec"]
                for x in timeline[1:]:
                    if x["level"] != cur:
                        segs.append({"起秒": start, "迄秒": x["t_sec"], "等級": cur})
                        cur = x["level"]
                        start = x["t_sec"]
                segs.append({"起秒": start, "迄秒": timeline[-1]["t_sec"], "等級": cur})
                st.dataframe(pd.DataFrame(segs), use_container_width=True, hide_index=True)

                if st.button("依目前等級模擬通報", type="primary", key="p3_alert_demo"):
                    entry = {
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "source": source_name,
                        "rtsp": rtsp,
                        "level": level,
                        "detail": detail,
                        "place": place_label_txt,
                        "t_sec": float(row["t_sec"]),
                        "status": "simulated",
                        "channel": "alerts/log.json",
                        "note": "影片模擬監視；非真實 110／簡訊／Line",
                    }
                    save_alert(entry)
                    st.success(f"已模擬通報（等級 {level}）→ alerts/log.json")
                    (RISK / "vision_last_alert.json").write_text(
                        json.dumps(entry, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
        else:
            st.caption("無時間軸 metadata。")

    else:
        st.subheader("上傳畫面／短影片")
        up = st.file_uploader("圖片或影片", type=["jpg", "jpeg", "png", "mp4", "avi", "mov"])
        use_demo = st.checkbox("使用既有示範街景圖", value=up is None)

        frames = []
        if up is not None:
            suffix = Path(up.name).suffix or ".jpg"
            frames = frames_from_upload(up.getvalue(), suffix)
            source_name = up.name
        elif use_demo:
            for name in ("demo_zhongshan.jpg", "demo_bus.jpg"):
                p = ROOT / "raw" / "streetview" / name
                if p.exists():
                    frames = [cv2.imread(str(p))]
                    source_name = name
                    place_label_txt = "示範街景"
                    break

        if frames:
            with st.spinner("YOLO 分析中…"):
                best = None
                best_score = -1
                thumb_rgb = []
                for fr in frames:
                    if fr is None:
                        continue
                    ann, boxes = run_yolo_on_image(fr)
                    score, lv, det = score_detections(boxes)
                    thumb_rgb.append(cv2.cvtColor(ann, cv2.COLOR_BGR2RGB))
                    if score > best_score:
                        best_score = score
                        best = (ann, boxes, det, lv)
            if best:
                ann_bgr, boxes, detail, level = best
                left, right = st.columns([1.2, 1])
                with left:
                    st.image(
                        cv2.cvtColor(ann_bgr, cv2.COLOR_BGR2RGB),
                        caption=f"最高風險幀｜{source_name}",
                        use_container_width=True,
                    )
                    if len(thumb_rgb) > 1:
                        st.caption("抽樣幀預覽")
                        st.image(thumb_rgb, width=160)
                with right:
                    render_risk_panel(level, detail, place_label_txt)
                    if st.button("模擬通報警局／救援", type="primary", key="p3_alert_upload"):
                        entry = {
                            "ts": datetime.now(timezone.utc).isoformat(),
                            "source": source_name,
                            "rtsp": rtsp,
                            "level": level,
                            "detail": detail,
                            "status": "simulated",
                            "channel": "alerts/log.json",
                            "note": "非真實 110／簡訊／Line",
                        }
                        save_alert(entry)
                        st.success("已寫入 alerts/log.json（模擬）")
                        out_dir = FEAT / "yolo_annotated"
                        out_dir.mkdir(parents=True, exist_ok=True)
                        out_path = out_dir / f"alert_{level}_{Path(source_name).stem}.jpg"
                        cv2.imwrite(str(out_path), ann_bgr)
        else:
            st.info("請上傳圖片／影片，或勾選示範街景。")

    st.subheader("通報紀錄（最近）")
    logs = load_alerts()
    if logs:
        show = pd.DataFrame(logs)
        cols = [c for c in ("ts", "level", "place", "source", "status", "note") if c in show.columns]
        st.dataframe(show[cols] if cols else show, use_container_width=True, hide_index=True)
    else:
        st.caption("尚無模擬通報。")
