"""γ1：YOLO 人／機／車偵測 → features/video_features.csv＋框選圖。"""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW_V = ROOT / "raw" / "videos"
RAW_S = ROOT / "raw" / "streetview"
OUT = ROOT / "features" / "video_features.csv"
ANN = ROOT / "features" / "yolo_annotated"
RISK = ROOT / "risk"
META = ROOT / "features" / "yolo_run_meta.json"

CLS = {0: "person", 2: "car", 3: "motorcycle"}
COLORS = {"person": (40, 180, 40), "car": (40, 40, 220), "motorcycle": (220, 140, 40)}


def ensure_demo_media() -> list[Path]:
    RAW_V.mkdir(parents=True, exist_ok=True)
    RAW_S.mkdir(parents=True, exist_ok=True)
    files = list(RAW_V.glob("*.*")) + list(RAW_S.glob("*.*"))
    files = [p for p in files if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".mp4", ".avi", ".mov"}]
    # 優先真實樣本圖
    files = sorted(files, key=lambda p: (0 if "bus" in p.name else 1, p.name))
    if files:
        return files

    img = np.full((480, 640, 3), 40, dtype=np.uint8)
    cv2.rectangle(img, (0, 300), (640, 480), (70, 70, 70), -1)
    cv2.rectangle(img, (80, 220), (140, 360), (200, 180, 160), -1)
    cv2.rectangle(img, (280, 260), (420, 340), (90, 90, 200), -1)
    cv2.rectangle(img, (480, 280), (540, 340), (60, 180, 60), -1)
    demo = RAW_S / "demo_zhongshan.jpg"
    cv2.imwrite(str(demo), img)
    return [demo]


def frames_from(path: Path, max_frames: int = 8) -> list[np.ndarray]:
    if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".bmp", ".webp"}:
        im = cv2.imread(str(path))
        return [im] if im is not None else []
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return []
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    idxs = np.linspace(0, max(n - 1, 0), num=min(max_frames, max(n, 1)), dtype=int)
    out = []
    for i in idxs:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
        ok, frame = cap.read()
        if ok:
            out.append(frame)
    cap.release()
    return out


def draw_boxes(frame, result):
    out = frame.copy()
    if result.boxes is None:
        return out
    names = result.names
    for box in result.boxes:
        cls_id = int(box.cls.item())
        label = CLS.get(cls_id) or names.get(cls_id, str(cls_id))
        if label not in COLORS and cls_id not in CLS:
            continue
        name = CLS.get(cls_id, label)
        if name not in COLORS:
            continue
        x1, y1, x2, y2 = map(int, box.xyxy[0].tolist())
        color = COLORS[name]
        conf = float(box.conf.item())
        cv2.rectangle(out, (x1, y1), (x2, y2), color, 2)
        cv2.putText(out, f"{name} {conf:.2f}", (x1, max(16, y1 - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1)
    return out


def main():
    from ultralytics import YOLO

    missed = json.loads((RISK / "missed_case.json").read_text(encoding="utf-8"))
    cards = pd.read_json(RISK / "segment_cards.json")
    demo_ids = [missed["segment_id"]] + cards.nlargest(5, "r")["segment_id"].tolist()
    demo_ids = list(dict.fromkeys(demo_ids))[:6]

    media = ensure_demo_media()
    weights = ROOT / "models" / "yolov8n.pt"
    model = YOLO(str(weights) if weights.exists() else "yolov8n.pt")
    ANN.mkdir(parents=True, exist_ok=True)

    rows = []
    annotated_files = []
    for i, path in enumerate(media):
        seg = demo_ids[i % len(demo_ids)]
        frames = frames_from(path)
        counts = {"person": 0, "car": 0, "motorcycle": 0, "n_frames": 0}
        best_ann = None
        best_n = -1
        for fr in frames:
            counts["n_frames"] += 1
            res = model.predict(fr, verbose=False, conf=0.25)[0]
            n_box = 0
            if res.boxes is not None:
                for c in res.boxes.cls.cpu().numpy().astype(int):
                    name = CLS.get(int(c))
                    if name:
                        counts[name] += 1
                        n_box += 1
            ann = draw_boxes(fr, res)
            if n_box > best_n:
                best_n = n_box
                best_ann = ann
        if best_ann is not None:
            out_img = ANN / f"{seg}_{path.stem}_ann.jpg"
            cv2.imwrite(str(out_img), best_ann)
            annotated_files.append(str(out_img.relative_to(ROOT)))

        total = max(counts["person"] + counts["car"] + counts["motorcycle"], 1)
        rows.append(
            {
                "segment_id": seg,
                "source": path.name,
                "n_frames": counts["n_frames"],
                "n_person": counts["person"],
                "n_car": counts["car"],
                "n_motorcycle": counts["motorcycle"],
                "share_person": round(counts["person"] / total, 3),
                "share_car": round(counts["car"] / total, 3),
                "share_motorcycle": round(counts["motorcycle"] / total, 3),
                "annotated": annotated_files[-1] if annotated_files else "",
                "note": "demo_synthetic" if path.name.startswith("demo_zhongshan") else "field_or_streetview",
            }
        )

    OUT.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(OUT, index=False, encoding="utf-8-sig")
    META.write_text(
        json.dumps(
            {
                "model": "yolov8n",
                "classes": ["person", "car", "motorcycle"],
                "stage": "A_pretrained",
                "n_sources": len(media),
                "annotated_dir": str(ANN.relative_to(ROOT)),
                "annotated_files": annotated_files,
                "output": str(OUT.relative_to(ROOT)),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("wrote", OUT, "rows", len(rows), "annotated", len(annotated_files))


if __name__ == "__main__":
    main()
