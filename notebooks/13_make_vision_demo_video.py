"""產生版面③用示範影片：街景＋YOLO框＋事故風險等級疊字。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.page_vision_alert import CLS, COLORS, draw_boxes, score_detections  # noqa: E402

OUT_DIR = ROOT / "raw" / "vision_demo"
OUT_DIR.mkdir(parents=True, exist_ok=True)
VIDEO_PATH = OUT_DIR / "yongkang_risk_sim.mp4"
META_PATH = OUT_DIR / "yongkang_risk_sim.json"
WEIGHTS = ROOT / "models" / "yolov8n.pt"


def level_color_bgr(level: str):
    return {"低": (60, 180, 60), "中": (0, 165, 255), "高": (40, 40, 220)}.get(level, (200, 200, 200))


def overlay_hud(frame, level: str, detail: dict, frame_i: int, total: int, place: str):
    out = frame.copy()
    h, w = out.shape[:2]
    # 半透明頂列
    bar = out.copy()
    cv2.rectangle(bar, (0, 0), (w, 78), (20, 20, 20), -1)
    cv2.addWeighted(bar, 0.55, out, 0.45, 0, out)
    color = level_color_bgr(level)
    cv2.putText(out, f"RISK {level}", (16, 42), cv2.FONT_HERSHEY_SIMPLEX, 1.2, color, 3)
    cv2.putText(
        out,
        f"score={detail.get('score', 0)}  P{detail.get('n_person', 0)} C{detail.get('n_car', 0)} M{detail.get('n_motorcycle', 0)}  conflict={detail.get('n_conflicts', 0)}",
        (16, 68),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.55,
        (230, 230, 230),
        1,
    )
    cv2.putText(out, place, (w - 280, 36), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (240, 240, 240), 2)
    cv2.putText(out, f"{frame_i + 1}/{total}", (w - 100, 68), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 200, 200), 1)
    # 右側等級條
    cv2.rectangle(out, (w - 28, 100), (w - 12, h - 20), (40, 40, 40), -1)
    fill_h = {"低": 0.25, "中": 0.55, "高": 0.92}[level]
    y1 = int(h - 20 - (h - 120) * fill_h)
    cv2.rectangle(out, (w - 28, y1), (w - 12, h - 20), color, -1)
    return out


def zoom_crop(img, t: float, amp: float = 0.08):
    """輕微縮放平移，模擬監視器視角微動。"""
    h, w = img.shape[:2]
    s = 1.0 + amp * (0.5 + 0.5 * np.sin(t * 2 * np.pi))
    cx = 0.5 + 0.03 * np.sin(t * 4 * np.pi)
    cy = 0.5 + 0.02 * np.cos(t * 3 * np.pi)
    nw, nh = int(w / s), int(h / s)
    x1 = int(np.clip(cx * w - nw / 2, 0, w - nw))
    y1 = int(np.clip(cy * h - nh / 2, 0, h - nh))
    crop = img[y1 : y1 + nh, x1 : x1 + nw]
    return cv2.resize(crop, (w, h), interpolation=cv2.INTER_LINEAR)


def shift_boxes(boxes, dx, dy, scale=1.0, w=1280, h=720):
    out = []
    for b in boxes:
        x1, y1, x2, y2 = b["xyxy"]
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        bw, bh = (x2 - x1) * scale, (y2 - y1) * scale
        nx1 = max(0, cx * scale + dx - bw / 2)
        ny1 = max(0, cy * scale + dy - bh / 2)
        nx2 = min(w - 1, nx1 + bw)
        ny2 = min(h - 1, ny1 + bh)
        out.append({**b, "xyxy": [nx1, ny1, nx2, ny2]})
    return out


def main():
    from ultralytics import YOLO

    imgs = []
    places = []
    for name, place in (
        ("demo_zhongshan.jpg", "中山路路口監視"),
        ("demo_bus.jpg", "中華路公車停靠"),
    ):
        p = ROOT / "raw" / "streetview" / name
        if p.exists():
            im = cv2.imread(str(p))
            if im is not None:
                imgs.append(im)
                places.append(place)
    if not imgs:
        raise SystemExit("no demo streetview images")

    model = YOLO(str(WEIGHTS) if WEIGHTS.exists() else "yolov8n.pt")
    # 示意偵測框（街景 YOLO 常框很少；競賽 demo 用固定佈局＋微動）
    seed_boxes = [
        {"cls": "car", "conf": 0.82, "xyxy": [520.0, 280.0, 780.0, 430.0]},
        {"cls": "car", "conf": 0.71, "xyxy": [120.0, 300.0, 310.0, 420.0]},
        {"cls": "motorcycle", "conf": 0.76, "xyxy": [430.0, 330.0, 510.0, 430.0]},
        {"cls": "motorcycle", "conf": 0.68, "xyxy": [350.0, 340.0, 420.0, 435.0]},
        {"cls": "person", "conf": 0.79, "xyxy": [300.0, 260.0, 350.0, 420.0]},
        {"cls": "person", "conf": 0.66, "xyxy": [800.0, 270.0, 845.0, 410.0]},
    ]
    base = []
    for im in imgs:
        imr = cv2.resize(im, (960, 540))
        res = model.predict(imr, verbose=False, conf=0.25)[0]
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
        # 偵測太少就用示意框，保證影片有人／車／機與風險曲線
        if len(boxes) < 4:
            boxes = [dict(b) for b in seed_boxes]
        base.append((imr, boxes))

    # 90 幀 @ 10fps ≈ 9 秒；兩場景各半，風險曲線：低→中→高→中
    n_frames = 90
    fps = 10
    h, w = 540, 960
    # 先寫暫存 mp4v，再轉 H.264 供瀏覽器播放
    tmp_path = OUT_DIR / "_tmp_mp4v.mp4"
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(tmp_path), fourcc, fps, (w, h))
    timeline = []

    for i in range(n_frames):
        t = i / max(n_frames - 1, 1)
        scene = 0 if i < n_frames // 2 else 1
        scene = min(scene, len(base) - 1)
        img0, boxes0 = base[scene]
        place = places[scene]

        # 風險曲線：前段低、中段升高、末段回落
        wave = 0.15 + 0.85 * (0.5 - 0.5 * np.cos(min(t, 0.85) / 0.85 * 2 * np.pi))
        if t > 0.85:
            wave = 0.45
        # 用位移讓人車靠近，提高衝突代理分數
        amp = 18 * wave
        dx = -amp if scene == 0 else amp * 0.6
        dy = amp * 0.25
        scale = 1.0 + 0.04 * wave
        boxes = shift_boxes(boxes0, dx, dy, scale=scale, w=w, h=h)

        # 高風險時複製幾個機車框製造密度（示意）
        extra = []
        if wave > 0.55:
            for j, b in enumerate([x for x in boxes if x["cls"] in ("motorcycle", "car")][:2]):
                x1, y1, x2, y2 = b["xyxy"]
                extra.append(
                    {
                        **b,
                        "xyxy": [
                            min(w - 40, x1 + 30 + 10 * j),
                            min(h - 40, y1 + 12),
                            min(w - 5, x2 + 30 + 10 * j),
                            min(h - 5, y2 + 12),
                        ],
                        "conf": max(0.4, b["conf"] - 0.1),
                    }
                )
        if wave > 0.7:
            # 加人靠近車
            for b in [x for x in boxes if x["cls"] == "car"][:1]:
                x1, y1, x2, y2 = b["xyxy"]
                cx = (x1 + x2) / 2
                cy = (y1 + y2) / 2
                extra.append(
                    {
                        "cls": "person",
                        "conf": 0.55,
                        "xyxy": [cx - 18, cy - 40, cx + 18, cy + 20],
                    }
                )
        boxes = boxes + extra

        frame = zoom_crop(img0, t)
        ann = draw_boxes(frame, boxes)
        score, level, detail = score_detections(boxes)
        hud = overlay_hud(ann, level, detail, i, n_frames, place)
        writer.write(hud)
        timeline.append(
            {
                "frame": i,
                "t_sec": round(i / fps, 2),
                "level": level,
                "score": int(score),
                "place": place,
                "detail": detail,
            }
        )

    writer.release()

    # 轉 H.264（Streamlit／瀏覽器較能播）
    try:
        import imageio_ffmpeg
        import subprocess

        ff = imageio_ffmpeg.get_ffmpeg_exe()
        cmd = [
            ff,
            "-y",
            "-i",
            str(tmp_path),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-an",
            str(VIDEO_PATH),
        ]
        subprocess.run(cmd, check=True, capture_output=True)
        tmp_path.unlink(missing_ok=True)
    except Exception as e:
        # 退回 mp4v
        if tmp_path.exists():
            tmp_path.replace(VIDEO_PATH)
        print("h264 encode failed, kept mp4v:", e)

    peak = max(timeline, key=lambda x: x["score"])
    meta = {
        "video": str(VIDEO_PATH.relative_to(ROOT)).replace("\\", "/"),
        "fps": fps,
        "n_frames": n_frames,
        "duration_sec": n_frames / fps,
        "district": "永康區",
        "note": "示範模擬影片；風險為 YOLO＋代理規則，非真實事故判定",
        "peak": peak,
        "level_counts": {
            "低": sum(1 for x in timeline if x["level"] == "低"),
            "中": sum(1 for x in timeline if x["level"] == "中"),
            "高": sum(1 for x in timeline if x["level"] == "高"),
        },
        "timeline": timeline,
    }
    META_PATH.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {VIDEO_PATH} ({VIDEO_PATH.stat().st_size} bytes)")
    print(f"wrote {META_PATH} peak={peak['level']} score={peak['score']}")


if __name__ == "__main__":
    main()
