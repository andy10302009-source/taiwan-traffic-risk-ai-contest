"""即時 YOLO session：追蹤預測、持續接近衝突、RTSP 抽幀。"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import numpy as np

# 安全：RTSP 同時連線上限
MAX_RTSP_SESSIONS = 1
RTSP_IDLE_SEC = 90
RTSP_CONNECT_TIMEOUT_SEC = 8
CONFLICT_STREAK = 2  # ~0.5s @4FPS；需連續接近
CONFLICT_COOLDOWN_SEC = 4.0
MAX_CONFLICT_EVENTS = 50
TRACK_COAST_FRAMES = 8
TRAIL_MAX_POINTS = 40


def _now_iso() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class LiveSession:
    session_id: str
    source: str = "live"
    place: str = ""
    created_at: float = field(default_factory=time.time)
    last_active: float = field(default_factory=time.time)
    next_tid: int = 1
    prev_boxes: list[dict] = field(default_factory=list)
    lost_tracks: dict[int, dict] = field(default_factory=dict)  # tid -> {box, miss, vx, vy}
    trails: dict[int, list[tuple[float, float]]] = field(default_factory=dict)
    trail_cls: dict[int, str] = field(default_factory=dict)
    # track_id → 最近幾次像素速度（平滑用）
    speed_hist: dict[int, list[float]] = field(default_factory=dict)
    last_frame_ts: float = 0.0
    pair_streak: dict[tuple[int, int], int] = field(default_factory=dict)
    pair_dist: dict[tuple[int, int], float] = field(default_factory=dict)
    pair_cooldown_until: dict[tuple[int, int], float] = field(default_factory=dict)
    conflict_events: list[dict] = field(default_factory=list)
    last_result: dict = field(default_factory=dict)
    frame_i: int = 0
    # 軌跡離場封存（事故原因仍可引用；畫面上已刪曲線）
    trails_archive: dict[int, list[tuple[float, float]]] = field(default_factory=dict)
    # RTSP / YouTube live
    rtsp_url: str = ""
    rtsp_thread: threading.Thread | None = None
    rtsp_stop: threading.Event = field(default_factory=threading.Event)
    rtsp_error: str = ""
    rtsp_active: bool = False
    youtube_id: str = ""
    youtube_url: str = ""
    # 長時監看：無預警高風險 → 自動通報＋原因
    watch_mode: bool = False
    watch_alert_cooldown_until: float = 0.0
    watch_baseline_score: float = 0.0
    watch_alert_count: int = 0
    last_alert: dict = field(default_factory=dict)


_SESSIONS: dict[str, LiveSession] = {}
_LOCK = threading.Lock()
_MODEL = None
_MODEL_LOCK = threading.Lock()
_PREDICT_LOCK = threading.Lock()  # 同一個模型不可多執行緒同時推論


def _get_yolo():
    global _MODEL
    with _MODEL_LOCK:
        if _MODEL is not None:
            return _MODEL
        from ultralytics import YOLO
        from web.server import MODELS

        weights = MODELS / "yolov8n.pt"
        _MODEL = YOLO(str(weights) if weights.exists() else "yolov8n.pt")
        return _MODEL


def get_session(session_id: str) -> LiveSession | None:
    with _LOCK:
        return _SESSIONS.get(session_id)


def create_session(*, source: str = "live", place: str = "") -> LiveSession:
    sid = uuid.uuid4().hex[:12]
    sess = LiveSession(session_id=sid, source=source or "live", place=place or "")
    with _LOCK:
        _SESSIONS[sid] = sess
    return sess


def stop_session(session_id: str) -> bool:
    with _LOCK:
        sess = _SESSIONS.pop(session_id, None)
    if not sess:
        return False
    sess.rtsp_stop.set()
    if sess.rtsp_thread and sess.rtsp_thread.is_alive():
        sess.rtsp_thread.join(timeout=2.0)
    return True


def list_rtsp_active() -> int:
    with _LOCK:
        return sum(1 for s in _SESSIONS.values() if s.rtsp_active)


def _box_center(xyxy) -> tuple[float, float]:
    return ((xyxy[0] + xyxy[2]) / 2, (xyxy[1] + xyxy[3]) / 2)


def _iou(a, b) -> float:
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


def _dist(a, b) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def _predict_xyxy(box: dict) -> list[float]:
    xy = list(box["xyxy"])
    vx = float(box.get("vx") or 0)
    vy = float(box.get("vy") or 0)
    return [xy[0] + vx, xy[1] + vy, xy[2] + vx, xy[3] + vy]


def match_tracks_predict(
    sess: LiveSession, curr: list[dict], *, iou_thr: float = 0.12, dist_thr: float = 80.0
) -> list[dict]:
    """IoU＋預測中心距離匹配；短暫漏抓 coast。"""
    prev = list(sess.prev_boxes)
    # 把仍在 coast 的 lost 併入候選 prev
    coast_prev: list[dict] = []
    for tid, info in list(sess.lost_tracks.items()):
        coast_prev.append(info["box"])
    candidates = prev + coast_prev

    used_prev: set[int] = set()
    used_curr: set[int] = set()
    scored: list[tuple[float, int, int]] = []
    for i, p in enumerate(candidates):
        pred = _predict_xyxy(p)
        pc = _box_center(pred)
        for j, c in enumerate(curr):
            if p.get("cls") != c.get("cls"):
                continue
            iou = _iou(pred, c["xyxy"])
            dc = _dist(pc, _box_center(c["xyxy"]))
            score = iou * 2.0 + max(0.0, 1.0 - dc / max(dist_thr, 1.0))
            if iou >= iou_thr or dc <= dist_thr:
                scored.append((score, i, j))
    scored.sort(reverse=True)
    for score, i, j in scored:
        if i in used_prev or j in used_curr:
            continue
        tid = candidates[i].get("track_id")
        curr[j]["track_id"] = tid
        # 速度
        pc0 = _box_center(candidates[i]["xyxy"])
        pc1 = _box_center(curr[j]["xyxy"])
        curr[j]["vx"] = pc1[0] - pc0[0]
        curr[j]["vy"] = pc1[1] - pc0[1]
        used_prev.add(i)
        used_curr.add(j)
        if tid in sess.lost_tracks:
            del sess.lost_tracks[tid]

    for j, c in enumerate(curr):
        if j in used_curr:
            continue
        c["track_id"] = sess.next_tid
        c["vx"] = 0.0
        c["vy"] = 0.0
        sess.next_tid += 1

    # 未匹配的 prev → lost coast
    matched_tids = {int(c.get("track_id") or 0) for c in curr}
    new_lost: dict[int, dict] = {}
    for i, p in enumerate(candidates):
        if i in used_prev:
            continue
        tid = int(p.get("track_id") or 0)
        if tid <= 0 or tid in matched_tids:
            continue
        prev_info = sess.lost_tracks.get(tid) or {"miss": 0, "box": p}
        miss = int(prev_info.get("miss") or 0) + 1
        if miss > TRACK_COAST_FRAMES:
            continue
        coast_box = dict(p)
        coast_box["xyxy"] = _predict_xyxy(p)
        new_lost[tid] = {"miss": miss, "box": coast_box}
    # keep unmatched previous lost that weren't in candidates this round
    for tid, info in sess.lost_tracks.items():
        if tid in matched_tids or tid in new_lost:
            continue
        miss = int(info.get("miss") or 0) + 1
        if miss <= TRACK_COAST_FRAMES:
            b = dict(info["box"])
            b["xyxy"] = _predict_xyxy(b)
            new_lost[tid] = {"miss": miss, "box": b}
    sess.lost_tracks = new_lost
    sess.prev_boxes = curr
    return curr


def _pair_key(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)


def update_conflicts(sess: LiveSession, boxes: list[dict]) -> tuple[set[int], list[dict]]:
    """連續接近且距離縮小 → 衝突；同組冷卻去重。"""
    from web.server import VEHICLE_CLS

    vehicles = [b for b in boxes if b.get("cls") in VEHICLE_CLS and b.get("track_id")]
    now = time.time()
    active_pairs: set[tuple[int, int]] = set()
    approaching: set[tuple[int, int]] = set()
    conflict_ids: set[int] = set()
    new_events: list[dict] = []

    for i in range(len(vehicles)):
        for j in range(i + 1, len(vehicles)):
            a, b = vehicles[i], vehicles[j]
            ta, tb = int(a["track_id"]), int(b["track_id"])
            key = _pair_key(ta, tb)
            ca, cb = _box_center(a["xyxy"]), _box_center(b["xyxy"])
            d = _dist(ca, cb)
            short = min(
                a["xyxy"][2] - a["xyxy"][0],
                a["xyxy"][3] - a["xyxy"][1],
                b["xyxy"][2] - b["xyxy"][0],
                b["xyxy"][3] - b["xyxy"][1],
            )
            near = d < 0.7 * max(short, 1) or _iou(a["xyxy"], b["xyxy"]) > 0.015
            if not near:
                continue
            active_pairs.add(key)
            prev_d = sess.pair_dist.get(key)
            # 正在靠近／未明顯拉開（允許偵測抖動）
            closing = prev_d is None or d <= prev_d + 2.0
            sess.pair_dist[key] = d
            if closing:
                approaching.add(key)
                sess.pair_streak[key] = int(sess.pair_streak.get(key) or 0) + 1
            else:
                # 距離明顯拉開：重置
                sess.pair_streak[key] = 0

    # 衰減未再出現的 pair
    for key in list(sess.pair_streak.keys()):
        if key not in active_pairs:
            sess.pair_streak[key] = max(0, int(sess.pair_streak.get(key) or 0) - 1)
            if sess.pair_streak[key] <= 0:
                sess.pair_streak.pop(key, None)
                sess.pair_dist.pop(key, None)

    for key in approaching:
        streak = int(sess.pair_streak.get(key) or 0)
        if streak < CONFLICT_STREAK:
            continue
        conflict_ids.add(key[0])
        conflict_ids.add(key[1])
        cool = float(sess.pair_cooldown_until.get(key) or 0)
        if now < cool:
            continue
        sess.pair_cooldown_until[key] = now + CONFLICT_COOLDOWN_SEC
        sess.pair_streak[key] = 0
        ev = {
            "t": _now_iso(),
            "frame": sess.frame_i,
            "pair": f"#{key[0]}×#{key[1]}",
            "track_ids": [key[0], key[1]],
            "note": "連續接近且距離縮小（示意衝突）",
        }
        new_events.append(ev)
        sess.conflict_events.append(ev)
        if len(sess.conflict_events) > MAX_CONFLICT_EVENTS:
            sess.conflict_events = sess.conflict_events[-MAX_CONFLICT_EVENTS:]

    # 本幀顯示：streak 達標中的也亮紅
    for key, streak in sess.pair_streak.items():
        if streak >= CONFLICT_STREAK - 1 and key in active_pairs:
            conflict_ids.add(key[0])
            conflict_ids.add(key[1])

    return conflict_ids, new_events


def process_bgr(sess: LiveSession, frame_bgr: np.ndarray) -> dict[str, Any]:
    """單幀：YOLO → 追蹤 → 衝突 → cause JSON（不強制回標註圖）。"""
    from web.server import (
        CLS,
        CLS_ZH,
        VEHICLE_CLS,
        _infer_vision_cause,
        _linked_improve_pack,
        _score_detections,
    )

    sess.last_active = time.time()
    sess.frame_i += 1
    model = _get_yolo()
    with _PREDICT_LOCK:
        res = model.predict(frame_bgr, verbose=False, conf=0.25)[0]
    boxes: list[dict] = []
    if res.boxes is not None:
        for box in res.boxes:
            cls_id = int(box.cls.item())
            name = CLS.get(cls_id)
            if not name:
                continue
            boxes.append(
                {
                    "cls": name,
                    "cls_zh": CLS_ZH.get(name, name),
                    "conf": float(box.conf.item()),
                    "xyxy": [float(x) for x in box.xyxy[0].tolist()],
                }
            )

    from web.vision_trails import dedupe_boxes

    boxes = dedupe_boxes(boxes)
    boxes = match_tracks_predict(sess, boxes)
    h, w = frame_bgr.shape[:2]
    now_ts = time.time()
    dt = (now_ts - sess.last_frame_ts) if sess.last_frame_ts > 0 else 0.22
    dt = max(0.05, min(float(dt), 1.0))
    sess.last_frame_ts = now_ts
    from web.vision_trails import (
        center_outside_frame,
        pixel_speed,
        prune_trails_left_frame,
        road_pixel_grid,
        smooth_speed,
    )

    for b in boxes:
        tid = int(b.get("track_id") or 0)
        if tid <= 0:
            continue
        cx, cy = _box_center(b["xyxy"])
        # 中心已出畫面：不延長曲線，直接刪除
        if center_outside_frame(cx, cy, w, h):
            if tid in sess.trails:
                sess.trails_archive[tid] = list(sess.trails.get(tid) or [])
                sess.trails.pop(tid, None)
                sess.trail_cls.pop(tid, None)
                sess.speed_hist.pop(tid, None)
            continue
        trail = sess.trails.setdefault(tid, [])
        # 像素速度：上一點車心 → 這一點／Δt
        if len(trail) >= 1:
            px0, py0 = trail[-1]
            sp = pixel_speed(px0, py0, cx, cy, dt)
        else:
            # 首幀用追蹤 vx/vy（每幀像素差）
            sp = ((float(b.get("vx") or 0) ** 2 + float(b.get("vy") or 0) ** 2) ** 0.5) / dt
        hist = sess.speed_hist.setdefault(tid, [])
        sm = smooth_speed(hist, sp, maxlen=5)
        b["speed_px_s"] = round(sp, 1)
        b["speed_smooth_px_s"] = round(sm, 1)
        trail.append((cx, cy))
        if len(trail) > TRAIL_MAX_POINTS:
            del trail[: len(trail) - TRAIL_MAX_POINTS]
        sess.trail_cls[tid] = b["cls"]

    # coast 結束（跟丟）或中心離場 → 刪除曲線
    active_ids = {int(b.get("track_id") or 0) for b in boxes if b.get("track_id")}
    coasting = set(sess.lost_tracks.keys())
    drop_gone = {
        tid
        for tid in list(sess.trails.keys())
        if tid not in active_ids and tid not in coasting
    }
    prune_trails_left_frame(
        sess.trails,
        sess.trail_cls,
        width=w,
        height=h,
        archive=sess.trails_archive,
        drop_tids=drop_gone,
    )
    for tid in drop_gone:
        sess.speed_hist.pop(tid, None)
    # 清掉已無軌跡的配對狀態，避免幽靈衝突
    for key in list(sess.pair_streak.keys()):
        if key[0] in drop_gone or key[1] in drop_gone:
            sess.pair_streak.pop(key, None)
            sess.pair_dist.pop(key, None)

    conflict_ids, new_events = update_conflicts(sess, boxes)
    score, level, detail = _score_detections(boxes)
    # 用衝突事件數微調顯示分數（不改變主規則過多）
    if new_events:
        score = max(score, 4 if level == "低" else score)
        level = "高" if score >= 9 else ("中" if score >= 4 else "低")
        detail = dict(detail)
        detail["score"] = score
        detail["level"] = level
        detail["n_conflicts"] = max(int(detail.get("n_conflicts") or 0), len(new_events))

    best = {"level": level, "score": score, "detail": detail, "frame": sess.frame_i}
    # 事故原因：在場軌跡＋離場封存（畫面只畫在場曲線）
    cause_trails = {**sess.trails_archive, **sess.trails}
    cause_cls = {
        **{tid: sess.trail_cls.get(tid) or "car" for tid in sess.trails_archive},
        **sess.trail_cls,
    }
    cause = _infer_vision_cause(
        best, cause_trails, trail_cls=cause_cls, boxes=boxes
    )
    # 衝突車以 live 規則為準
    traj = dict(cause.get("traj") or {})
    traj["conflict_track_ids"] = sorted(conflict_ids)
    traj["conflict_vehicles"] = [f"#{i}" for i in sorted(conflict_ids)]
    traj["n_active_trails"] = len(sess.trails)
    traj["n_exited_trails"] = len(sess.trails_archive)
    traj["trail_policy"] = "中心離開畫面即刪除曲線｜離場軌跡僅封存供原因分析"
    cause["traj"] = traj
    linked = _linked_improve_pack(cause)

    pixel_grid = road_pixel_grid(boxes, width=w, height=h, cols=8, rows=6, road_top_ratio=0.28)
    out_boxes = []
    for b in boxes:
        tid = int(b.get("track_id") or 0)
        out_boxes.append(
            {
                "track_id": tid,
                "cls": b["cls"],
                "cls_zh": b.get("cls_zh") or b["cls"],
                "conf": round(float(b.get("conf") or 0), 3),
                "xyxy": [round(x, 1) for x in b["xyxy"]],
                "conflict": tid in conflict_ids,
                "speed_px_s": round(float(b.get("speed_px_s") or 0), 1),
                "speed_smooth_px_s": round(float(b.get("speed_smooth_px_s") or 0), 1),
                "grid_cell": b.get("grid_cell"),
                "grid_row": b.get("grid_row"),
                "grid_col": b.get("grid_col"),
            }
        )
    # 前端 overlay：只送仍在畫面內的軌跡
    trails_out = {
        str(tid): [[round(x, 1), round(y, 1)] for x, y in pts[-24:]]
        for tid, pts in sess.trails.items()
        if sess.trail_cls.get(tid) in VEHICLE_CLS or sess.trail_cls.get(tid) == "person"
    }
    speed_rows = sorted(
        [
            {
                "track_id": b["track_id"],
                "cls_zh": b["cls_zh"],
                "speed_px_s": b["speed_smooth_px_s"],
                "grid_cell": b.get("grid_cell") or "—",
                "conflict": b["conflict"],
            }
            for b in out_boxes
            if b["cls"] in VEHICLE_CLS or b["cls"] == "person"
        ],
        key=lambda x: -float(x["speed_px_s"] or 0),
    )

    result = {
        "ok": True,
        "session_id": sess.session_id,
        "frame": sess.frame_i,
        "width": w,
        "height": h,
        "dt_sec": round(dt, 3),
        "boxes": out_boxes,
        "trails": trails_out,
        "trail_cls": {str(k): v for k, v in sess.trail_cls.items()},
        "conflict_ids": sorted(conflict_ids),
        "conflict_vehicles": [f"#{i}" for i in sorted(conflict_ids)],
        "new_events": new_events,
        "conflict_log": list(sess.conflict_events[-20:]),
        "n_conflict_events": len(sess.conflict_events),
        "level": level,
        "score": score,
        "detail": detail,
        "hud": f"L{level} S{score} P{detail.get('n_person', 0)} C{detail.get('n_car', 0)} M{detail.get('n_motorcycle', 0)} V{detail.get('n_vehicle', 0)} X{detail.get('n_conflicts', 0)}",
        "pixel_grid": pixel_grid,
        "speeds": speed_rows,
        "speed_unit": "px/s",
        "speed_note": "像素速度｜無地面座標｜同像素格／同列才可比相對快慢｜非 km/h",
        "cause": cause,
        "linked_improve": linked,
        "best": best,
        "place": sess.place or "即時分析（示意）",
        "source": sess.source,
        "watch_mode": sess.watch_mode,
        "watch_alert_count": sess.watch_alert_count,
        "last_alert": sess.last_alert or None,
        "disclaimer": "即時代理規則｜衝突需連續接近｜非鑑定／非真 110",
    }

    # 長時監看：無預警高風險／新衝突 → 自動通報並附原因分析
    if sess.watch_mode:
        now = time.time()
        spike = (
            level == "高"
            or (new_events and score >= 6)
            or (score >= 9)
            or (score - sess.watch_baseline_score >= 5 and score >= 6)
        )
        if spike and now >= sess.watch_alert_cooldown_until:
            cause_txt = ""
            if isinstance(cause, dict):
                cause_txt = str(
                    cause.get("summary")
                    or cause.get("why")
                    or cause.get("primary")
                    or ""
                )[:180]
            note = (
                f"【長時監看｜無預警觸發】等級{level} 分數{score}｜"
                f"{cause_txt or '偵測到衝突／接近代理分數突升'}｜非真 110"
            )
            try:
                entry = write_watch_alert(
                    level=level,
                    place=sess.place or "公開路口直播監看",
                    note=note,
                    source="public_live_watch",
                    detail=detail,
                    youtube_url=sess.youtube_url or "",
                    cause=cause if isinstance(cause, dict) else {},
                )
                sess.last_alert = entry
                sess.watch_alert_count += 1
                sess.watch_alert_cooldown_until = now + 45.0
                result["last_alert"] = entry
                result["watch_alert_count"] = sess.watch_alert_count
                result["auto_alert"] = True
            except Exception as e:
                result["auto_alert_error"] = str(e)[:120]
        if sess.frame_i <= 12:
            sess.watch_baseline_score = max(sess.watch_baseline_score, float(score))

    sess.last_result = result
    return result


def decode_image_bytes(raw: bytes):
    import cv2

    arr = np.frombuffer(raw, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    return img


def is_safe_rtsp_url(url: str) -> tuple[bool, str]:
    u = (url or "").strip()
    if not u:
        return False, "請提供 RTSP／示範路徑"
    # 允許本機檔模擬：file:// 或 專案相對 media 路徑
    if u.startswith("file://") or u.startswith("/media/") or u.endswith(".mp4"):
        return True, ""
    # 允許已解析的 HLS／HTTP 串流（僅由本機 yt-dlp 解析後寫入，不接受任意外部 URL 直接開）
    if u.startswith("yt-hls://"):
        return True, ""
    parsed = urlparse(u)
    if parsed.scheme not in ("rtsp", "rtsps"):
        return False, "僅允許 rtsp:// 或本機示範影片路徑"
    host = (parsed.hostname or "").lower()
    # 阻擋雲端任意 SSRF 常見目標：只允許私網／本機示範（比賽機）
    allowed_local = (
        host in ("127.0.0.1", "localhost", "::1")
        or host.startswith("192.168.")
        or host.startswith("10.")
        or host.startswith("172.16.")
        or host.startswith("172.17.")
        or host.startswith("172.18.")
        or host.startswith("172.19.")
        or host.startswith("172.2")
        or host.startswith("172.3")
    )
    if not allowed_local:
        return False, "安全限制：僅允許本機／區網 RTSP，或用本機 mp4 模擬"
    return True, ""


def resolve_youtube_stream_url(video_id: str) -> str:
    """用 yt-dlp 取公開 YouTube 直播／影片的直接串流 URL（HLS 等）。"""
    try:
        import yt_dlp
    except Exception as e:
        raise ValueError(f"未安裝 yt-dlp：{e}") from e
    vid = (video_id or "").strip()
    if not vid or len(vid) < 6:
        raise ValueError("無效的 YouTube video_id")
    url = f"https://www.youtube.com/watch?v={vid}"
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "format": "bv*[height<=720][protocol^=m3u8]/b[height<=720]/bv*[height<=480]/b",
        "skip_download": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        raise ValueError("無法取得 YouTube 資訊")
    # 直播優先 m3u8
    stream = info.get("url")
    if not stream and info.get("formats"):
        fmts = sorted(
            [f for f in info["formats"] if f.get("url")],
            key=lambda f: (
                0 if "m3u8" in str(f.get("protocol") or "") else 1,
                -(f.get("height") or 0),
            ),
        )
        if fmts:
            stream = fmts[0]["url"]
    if not stream:
        raise ValueError("找不到可開的串流 URL（可能離線或地區限制）")
    return stream


def write_watch_alert(
    *,
    level: str,
    place: str,
    note: str,
    source: str,
    detail: dict | None = None,
    youtube_url: str = "",
    cause: dict | None = None,
) -> dict:
    """長時監看觸發：寫入 alerts/log.json（模擬，非真 110）。"""
    import json
    from datetime import datetime, timezone

    alerts_dir = Path(__file__).resolve().parents[1] / "alerts"

    entry = {
        "time": datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S"),
        "ts": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "level": level if level in {"高", "中", "低"} else "中",
        "severity": level,
        "note": note,
        "place": place,
        "source": source,
        "detail": detail or {},
        "cause": cause or {},
        "youtube_url": youtube_url,
        "rtsp": "",
        "status": "長時監看｜模擬自動通報",
        "channel": "alerts/log.json",
        "real_110": False,
        "unexpected": True,
    }
    path = alerts_dir / "log.json"
    try:
        logs = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(logs, list):
            logs = []
    except Exception:
        logs = []
    logs.insert(0, entry)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(logs[:100], ensure_ascii=False, indent=2), encoding="utf-8")
    return entry


def resolve_rtsp_source(url: str, root: Path) -> str:
    """把 /media/xxx.mp4 轉成本機路徑；其餘原樣。"""
    u = (url or "").strip()
    if u.startswith("/media/"):
        name = Path(u).name
        p = root / "raw" / "vision_demo" / name
        return str(p) if p.exists() else u
    if u.startswith("file://"):
        return u.replace("file:///", "").replace("file://", "")
    if u.endswith(".mp4") and not u.startswith("rtsp"):
        p = Path(u)
        if p.exists():
            return str(p)
        p2 = root / "raw" / "vision_demo" / Path(u).name
        if p2.exists():
            return str(p2)
    return u


def _start_capture_loop(
    sess: LiveSession,
    src: str,
    *,
    source_label: str,
    idle_sec: float | None = None,
    loop_file: bool = True,
) -> None:
    """共用抽幀迴圈：RTSP／本機 mp4／YouTube HLS。"""
    if list_rtsp_active() >= MAX_RTSP_SESSIONS and not sess.rtsp_active:
        raise ValueError(f"串流同時連線上限 {MAX_RTSP_SESSIONS}，請先停止其他連線")

    sess.rtsp_stop.set()
    if sess.rtsp_thread and sess.rtsp_thread.is_alive():
        sess.rtsp_thread.join(timeout=2.0)
    sess.rtsp_stop = threading.Event()
    sess.rtsp_error = ""
    sess.rtsp_active = True
    sess.source = source_label
    idle = float(idle_sec if idle_sec is not None else RTSP_IDLE_SEC)
    # 長時監看放寬閒置（仍需前端輪詢 status 刷新 last_active）
    if sess.watch_mode:
        idle = max(idle, 600.0)

    def _loop():
        import cv2

        cap = cv2.VideoCapture(src)
        if not cap.isOpened():
            sess.rtsp_error = "無法開啟串流／影片來源"
            sess.rtsp_active = False
            return
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass
        fail = 0
        while not sess.rtsp_stop.is_set():
            if time.time() - sess.last_active > idle and sess.frame_i > 0:
                sess.rtsp_error = "閒置逾時，已自動停止"
                break
            ok_f, frame = cap.read()
            if not ok_f or frame is None:
                fail += 1
                if fail > 40:
                    if loop_file:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        fail = 0
                    else:
                        # 直播偶斷：重開
                        cap.release()
                        time.sleep(1.0)
                        cap = cv2.VideoCapture(src)
                        fail = 0
                        if not cap.isOpened():
                            sess.rtsp_error = "串流中斷且無法重連"
                            break
                time.sleep(0.08)
                continue
            fail = 0
            try:
                h, w = frame.shape[:2]
                if w > 960:
                    scale = 960 / w
                    frame = cv2.resize(frame, (960, int(h * scale)))
                process_bgr(sess, frame)
            except Exception as e:
                sess.rtsp_error = f"分析失敗：{e}"
                break
            time.sleep(0.22)  # ~4 FPS
        try:
            cap.release()
        except Exception:
            pass
        sess.rtsp_active = False

    t = threading.Thread(target=_loop, name=f"stream-{sess.session_id}", daemon=True)
    sess.rtsp_thread = t
    t.start()


def start_rtsp(sess: LiveSession, url: str, root: Path) -> None:
    ok, err = is_safe_rtsp_url(url)
    if not ok:
        raise ValueError(err)
    src = resolve_rtsp_source(url, root)
    sess.rtsp_url = url
    sess.youtube_id = ""
    sess.youtube_url = ""
    sess.watch_mode = False
    _start_capture_loop(sess, src, source_label="rtsp", loop_file=True)


def start_youtube_live(
    sess: LiveSession,
    video_id: str,
    *,
    place: str = "",
    watch_mode: bool = False,
    youtube_url: str = "",
) -> str:
    """公開 YouTube 直播／影片 → yt-dlp 取串流 → OpenCV 抽幀分析。"""
    stream = resolve_youtube_stream_url(video_id)
    sess.rtsp_url = f"youtube:{video_id}"
    sess.youtube_id = video_id
    sess.youtube_url = youtube_url or f"https://www.youtube.com/watch?v={video_id}"
    if place:
        sess.place = place
    sess.watch_mode = bool(watch_mode)
    sess.watch_baseline_score = 0.0
    sess.watch_alert_count = 0
    sess.last_alert = {}
    sess.watch_alert_cooldown_until = time.time() + 8.0  # 暖機後才通報
    _start_capture_loop(
        sess,
        stream,
        source_label="youtube_live" if watch_mode else "youtube_stream",
        idle_sec=600.0 if watch_mode else 120.0,
        loop_file=False,
    )
    return stream[:80] + ("…" if len(stream) > 80 else "")
