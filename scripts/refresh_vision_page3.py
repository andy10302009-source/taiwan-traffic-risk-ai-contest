"""刷新版面③：正確事故片（YouTube 台籍路口）＋YOLO 中文方框。

- 下載三級 YouTube 示範片
- 只在事故秒數附近標「事故地點」紅框（不沿途亂標）
- 嚴重≈25s／中級≈16s（馬賽克）／輕微≈6s
- 以嚴重片事故時刻切事故前／中／後
"""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.request
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.page_vision_alert import score_detections  # noqa: E402

OUT_DEMO = ROOT / "raw" / "vision_demo"
OUT_YOLO = ROOT / "features" / "yolo_annotated"
WEIGHTS = ROOT / "models" / "yolov8n.pt"
FONT_PATH = Path(r"C:\Windows\Fonts\msjh.ttc")
FFMPEG = None

# COCO：person / car / motorcycle / bus / truck → 顯示為車
CLS = {0: "person", 2: "car", 3: "motorcycle", 5: "car", 7: "car"}
LABEL_ZH = {"person": "行人", "car": "汽車", "motorcycle": "機車"}
COLORS = {"person": (40, 180, 40), "car": (40, 40, 220), "motorcycle": (220, 140, 40)}

YT = [
    {
        "key": "sev_high",
        "level": "高",
        "video_id": "rWdVBVlCPV8",
        "place": "台中北屯・南興三路／順興街口",
        "accident_sec": 25.0,
        "prefer_mosaic": False,
    },
    {
        "key": "sev_mid",
        "level": "中",
        "video_id": "eL5HK4Vzhuk",
        "place": "台中烏日・中山路二段／三民街口",
        # 右下片自 YT 第 3 秒起；車禍約在相對第 1 秒（原片第 4 秒）→ 紅框從片頭就標
        "accident_sec": 4.0,
        "clip_start_sec": 3.0,
        "mark_window": 2.5,
        "draw_objects_always": True,
        "prefer_mosaic": False,
    },
    {
        "key": "sev_low",
        "level": "低",
        # 較穩的後照鏡擦撞（取代過度晃動片）
        "video_id": "aXnCRkBFiBs",
        "place": "新竹竹東・中興路四段｜後照鏡輕微擦撞",
        "accident_sec": 6.0,
        "prefer_mosaic": False,
    },
]
MARK_WINDOW = 1.8  # 僅事故前後此秒數內畫紅框


def ffmpeg_exe() -> str:
    global FFMPEG
    if FFMPEG:
        return FFMPEG
    try:
        import imageio_ffmpeg

        FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        FFMPEG = "ffmpeg"
    return FFMPEG


def ensure_ffmpeg_on_path() -> Path:
    """yt-dlp 需要名為 ffmpeg 的可執行檔；imageio 的檔名不同，做一份 ffmpeg.exe 連結。"""
    import os
    import shutil

    src = Path(ffmpeg_exe())
    shim_dir = ROOT / "raw" / "vision_demo" / "_ffmpeg_shim"
    shim_dir.mkdir(parents=True, exist_ok=True)
    shim = shim_dir / "ffmpeg.exe"
    if not shim.exists() or shim.stat().st_size != src.stat().st_size:
        shim.unlink(missing_ok=True)
        try:
            os.link(src, shim)
        except OSError:
            try:
                os.symlink(src, shim)
            except OSError:
                shutil.copy2(src, shim)
    return shim_dir


def load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if FONT_PATH.exists():
        try:
            return ImageFont.truetype(str(FONT_PATH), size=size, index=0)
        except Exception:
            pass
    return ImageFont.load_default()


def iou(a, b) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    if inter <= 0:
        return 0.0
    aa = max(0, a[2] - a[0]) * max(0, a[3] - a[1])
    bb = max(0, b[2] - b[0]) * max(0, b[3] - b[1])
    return inter / max(aa + bb - inter, 1e-9)


def conflict_boxes(boxes: list[dict]) -> list[list[float]]:
    persons = [b for b in boxes if b["cls"] == "person"]
    vehicles = [b for b in boxes if b["cls"] in ("car", "motorcycle")]
    out = []
    for p in persons:
        for v in vehicles:
            pa, va = p["xyxy"], v["xyxy"]
            cx1, cy1 = (pa[0] + pa[2]) / 2, (pa[1] + pa[3]) / 2
            cx2, cy2 = (va[0] + va[2]) / 2, (va[1] + va[3]) / 2
            dist = ((cx1 - cx2) ** 2 + (cy1 - cy2) ** 2) ** 0.5
            short = min(pa[2] - pa[0], pa[3] - pa[1], va[2] - va[0], va[3] - va[1])
            if iou(pa, va) > 0.05 or dist < 0.4 * max(short, 1):
                out.append(
                    [
                        min(pa[0], va[0]),
                        min(pa[1], va[1]),
                        max(pa[2], va[2]),
                        max(pa[3], va[3]),
                    ]
                )
    return out


def close_vehicle_boxes(boxes: list[dict]) -> list[list[float]]:
    """車／機彼此過近 → 可能擦撞／碰撞點。"""
    vehs = [b for b in boxes if b["cls"] in ("car", "motorcycle")]
    out = []
    for i, a in enumerate(vehs):
        for b in vehs[i + 1 :]:
            pa, va = a["xyxy"], b["xyxy"]
            cx1, cy1 = (pa[0] + pa[2]) / 2, (pa[1] + pa[3]) / 2
            cx2, cy2 = (va[0] + va[2]) / 2, (va[1] + va[3]) / 2
            dist = ((cx1 - cx2) ** 2 + (cy1 - cy2) ** 2) ** 0.5
            short = min(pa[2] - pa[0], pa[3] - pa[1], va[2] - va[0], va[3] - va[1])
            if iou(pa, va) > 0.02 or dist < 0.55 * max(short, 1):
                out.append(
                    [
                        min(pa[0], va[0]),
                        min(pa[1], va[1]),
                        max(pa[2], va[2]),
                        max(pa[3], va[3]),
                    ]
                )
    return out


def detect_mosaic_bbox(frame: np.ndarray) -> list[int] | None:
    """偵測新聞馬賽克／像素化區塊（中級示範的事故遮罩）。"""
    h, w = frame.shape[:2]
    best_box = None
    best_score = -1.0
    for bs in (12, 16, 20, 24):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.float32)
        rows, cols = h // bs, w // bs
        if rows < 6 or cols < 6:
            continue
        means = np.zeros((rows, cols), np.float32)
        vars_ = np.zeros((rows, cols), np.float32)
        for i in range(rows):
            for j in range(cols):
                p = gray[i * bs : (i + 1) * bs, j * bs : (j + 1) * bs]
                means[i, j] = float(p.mean())
                vars_[i, j] = float(p.var())
        d = np.zeros_like(means)
        d[1:] += np.abs(means[1:] - means[:-1])
        d[:-1] += np.abs(means[:-1] - means[1:])
        d[:, 1:] += np.abs(means[:, 1:] - means[:, :-1])
        d[:, :-1] += np.abs(means[:, :-1] - means[:, 1:])
        d /= 4.0
        cand = (vars_ < 45) & (d > 10) & (means > 35) & (means < 200)
        cand[: max(1, rows // 10), :] = False
        cand[-int(rows * 0.30) :, :] = False
        score = np.where(cand, (d + 1.0) / (np.sqrt(vars_) + 1.0), 0.0)
        if float(score.max()) < 2.0:
            continue
        pos = score[score > 0]
        thr = max(2.5, float(np.percentile(pos, 75)))
        mask = (score >= thr).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8), iterations=2)
        n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        for i in range(1, n):
            area = int(stats[i, cv2.CC_STAT_AREA])
            if area < 6 or area > rows * cols * 0.10:
                continue
            x, y, bw, bh = (int(stats[i, k]) for k in range(4))
            if min(bw, bh) < 2:
                continue
            if max(bw / max(bh, 1), bh / max(bw, 1)) > 3.5:
                continue
            cy = (y + bh / 2) / rows
            cx = (x + bw / 2) / cols
            if not (0.18 < cy < 0.72 and 0.12 < cx < 0.88):
                continue
            dens = float(score[labels == i].sum()) / area
            total = dens * float(np.sqrt(area))
            if total > best_score:
                best_score = total
                pad = bs // 2
                best_box = [
                    max(0, x * bs - pad),
                    max(0, y * bs - pad),
                    min(w - 1, (x + bw) * bs + pad),
                    min(h - 1, (y + bh) * bs + pad),
                ]
    if best_box is None or best_score < 1.2:
        return None
    return [int(v) for v in best_box]


def pick_accident_box(
    frame: np.ndarray,
    boxes: list[dict],
    *,
    prefer_mosaic: bool = False,
) -> tuple[list[int] | None, str]:
    """選一個紅色『事故地點』框：中級優先馬賽克，其餘用衝突／近車對。"""
    if prefer_mosaic:
        mos = detect_mosaic_bbox(frame)
        if mos is not None:
            return mos, "事故地點"
    # 一般：最大的人車衝突，否則近車對
    cands = conflict_boxes(boxes) or close_vehicle_boxes(boxes)
    if not cands and not prefer_mosaic:
        mos = detect_mosaic_bbox(frame)
        if mos is not None:
            return mos, "事故地點"
    if not cands:
        if prefer_mosaic:
            # 中級找不到馬賽克時仍試一次衝突
            cands = conflict_boxes(boxes) or close_vehicle_boxes(boxes)
        if not cands:
            return None, "事故地點"
    # 取面積適中、靠近畫面中下的框（避開儀表板）
    h, w = frame.shape[:2]

    def rank(b):
        x1, y1, x2, y2 = b
        area = max(1.0, (x2 - x1) * (y2 - y1))
        cx, cy = (x1 + x2) / 2 / w, (y1 + y2) / 2 / h
        # 懲罰過大／貼邊／底部儀表
        pen = 0.0
        if area > 0.35 * w * h:
            pen += 5
        if cy > 0.82:
            pen += 4
        if cy < 0.12:
            pen += 2
        center = 1.0 - ((cx - 0.5) ** 2 + (cy - 0.45) ** 2)
        return center * 3 + min(area / (w * h), 0.12) * 10 - pen

    best = max(cands, key=rank)
    return [int(v) for v in best], "事故地點"


def annotate_bgr(
    frame: np.ndarray,
    boxes: list[dict],
    hud: dict | None = None,
    *,
    prefer_mosaic: bool = False,
    mark_accident: bool = False,
    draw_objects: bool = True,
) -> np.ndarray:
    """BGR frame → annotated BGR；紅框僅在 mark_accident=True 時畫（不沿途標）。"""
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    im = Image.fromarray(rgb)
    draw = ImageDraw.Draw(im)
    font = load_font(18)
    font_sm = load_font(15)
    font_hud = load_font(22)
    font_acc = load_font(20)

    if draw_objects:
        for b in boxes:
            x1, y1, x2, y2 = map(int, b["xyxy"])
            color = COLORS.get(b["cls"], (200, 200, 200))
            draw.rectangle([x1, y1, x2, y2], outline=color, width=3)
            label = f"{LABEL_ZH.get(b['cls'], b['cls'])} {b.get('conf', 0):.2f}"
            tw, th = draw.textbbox((0, 0), label, font=font_sm)[2:]
            ty = max(0, y1 - th - 4)
            draw.rectangle([x1, ty, x1 + tw + 6, ty + th + 4], fill=color)
            draw.text((x1 + 3, ty + 1), label, fill=(255, 255, 255), font=font_sm)

    acc = None
    lab = "事故地點"
    if mark_accident:
        acc, lab = pick_accident_box(frame, boxes, prefer_mosaic=prefer_mosaic)
        if acc is None:
            # 事故秒仍強制紅框：優先最大機車／汽車，否則畫面中央車道
            h, w = frame.shape[:2]
            vehs = [
                b
                for b in boxes
                if b["cls"] in ("motorcycle", "car", "person")
            ]
            vehs.sort(
                key=lambda b: -((b["xyxy"][2] - b["xyxy"][0]) * (b["xyxy"][3] - b["xyxy"][1]))
            )
            if vehs:
                acc = [int(v) for v in vehs[0]["xyxy"]]
            else:
                acc = [int(w * 0.28), int(h * 0.32), int(w * 0.62), int(h * 0.72)]
    if acc is not None:
        x1, y1, x2, y2 = acc
        # 雙層紅框，醒目標事故地點
        draw.rectangle([x1 - 2, y1 - 2, x2 + 2, y2 + 2], outline=(255, 40, 40), width=5)
        draw.rectangle([x1, y1, x2, y2], outline=(255, 220, 220), width=2)
        tw, th = draw.textbbox((0, 0), lab, font=font_acc)[2:]
        ty = max(0, y1 - th - 8)
        draw.rectangle([x1, ty, x1 + tw + 10, ty + th + 6], fill=(220, 30, 30))
        draw.text((x1 + 5, ty + 2), lab, fill=(255, 255, 255), font=font_acc)

    if hud:
        h, w = frame.shape[:2]
        bar_h = 56
        overlay = Image.new("RGBA", (w, bar_h), (20, 20, 20, 170))
        im = im.convert("RGBA")
        im.alpha_composite(overlay, (0, 0))
        draw = ImageDraw.Draw(im)
        level = hud.get("level", "")
        title = hud.get("title", "")
        score = hud.get("score", 0)
        d = hud.get("detail") or {}
        line1 = f"{title}｜等級 {level}｜分數 {score}"
        line2 = (
            f"行人 {d.get('n_person', 0)}｜車 {d.get('n_car', 0)}｜"
            f"機 {d.get('n_motorcycle', 0)}｜衝突 {d.get('n_conflicts', 0)}"
            + ("｜紅框＝事故地點" if acc is not None else "")
        )
        lc = {"高": (255, 80, 80), "中": (255, 170, 40), "低": (80, 200, 80)}.get(level, (230, 230, 230))
        draw.text((12, 6), line1, fill=lc, font=font_hud)
        draw.text((12, 32), line2, fill=(230, 230, 230), font=font_sm)
        im = im.convert("RGB")

    return cv2.cvtColor(np.asarray(im.convert("RGB")), cv2.COLOR_RGB2BGR)


def predict_boxes(model, frame) -> list[dict]:
    res = model.predict(frame, verbose=False, conf=0.25)[0]
    boxes = []
    if res.boxes is None:
        return boxes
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
    return boxes


def to_h264(src: Path, dst: Path) -> None:
    ff = ffmpeg_exe()
    cmd = [
        ff,
        "-y",
        "-i",
        str(src),
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-an",
        str(dst),
    ]
    subprocess.run(cmd, check=True, capture_output=True)


def download_yt(video_id: str, out_mp4: Path, max_sec: int = 45) -> bool:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://www.youtube.com/watch?v={video_id}"
    stem = out_mp4.with_suffix("")
    tmp_tmpl = str(stem) + ".%(ext)s"
    # 清掉舊暫存
    for p in out_mp4.parent.glob(stem.name + ".*"):
        if p != out_mp4:
            p.unlink(missing_ok=True)
    try:
        import yt_dlp

        shim_dir = ensure_ffmpeg_on_path()
        opts = {
            "outtmpl": tmp_tmpl,
            # YouTube 常只有分離影音軌，需 ffmpeg 合併
            "format": "bv*[height<=720][ext=mp4]+ba[ext=m4a]/bv*[height<=720]+ba/b",
            "merge_output_format": "mp4",
            "quiet": True,
            "no_warnings": True,
            "ffmpeg_location": str(shim_dir),
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
    except Exception as e:
        print(f"  yt-dlp fail {video_id}: {e}")
        return False

    found = None
    if out_mp4.exists() and out_mp4.stat().st_size > 50_000:
        found = out_mp4
    else:
        for p in sorted(out_mp4.parent.glob(stem.name + ".*"), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.suffix.lower() in {".mp4", ".mkv", ".webm"}:
                found = p
                break
        if not found:
            cands = sorted(
                out_mp4.parent.glob(f"*{video_id}*"),
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            )
            for c in cands:
                if c.suffix.lower() in {".mp4", ".mkv", ".webm"}:
                    found = c
                    break
    if not found:
        return False

    # 裁前 max_sec 秒並轉 H.264（輸入可能已是 out_mp4，先寫 trim 再覆蓋）
    trimmed = out_mp4.with_name(out_mp4.stem + ".trim.mp4")
    try:
        ff = ffmpeg_exe()
        cmd = [
            ff,
            "-y",
            "-i",
            str(found),
            "-t",
            str(max_sec),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-an",
            str(trimmed),
        ]
        subprocess.run(cmd, check=True, capture_output=True)
        if found != out_mp4 and found.exists():
            found.unlink(missing_ok=True)
        if out_mp4.exists() and out_mp4 != trimmed:
            out_mp4.unlink(missing_ok=True)
        trimmed.replace(out_mp4)
        return out_mp4.exists() and out_mp4.stat().st_size > 1000
    except Exception as e:
        print(f"  encode/trim fail {video_id}: {e}")
        return out_mp4.exists() and out_mp4.stat().st_size > 50_000


def fetch_thumb(video_id: str, out_jpg: Path) -> bool:
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    for name in ("maxresdefault", "sddefault", "hqdefault"):
        url = f"https://img.youtube.com/vi/{video_id}/{name}.jpg"
        try:
            urllib.request.urlretrieve(url, out_jpg)
            im = cv2.imread(str(out_jpg))
            if im is not None and im.size > 1000 and im.shape[0] > 80:
                return True
        except Exception:
            continue
    return False


def annotate_video(
    model,
    src: Path,
    dst: Path,
    title: str,
    *,
    accident_sec: float = 10.0,
    mark_window: float = MARK_WINDOW,
    pad_before: float = 6.0,
    pad_after: float = 8.0,
    clip_start_sec: float | None = None,
    draw_objects_always: bool = False,
    target_fps: float = 6.0,
    prefer_mosaic: bool = False,
) -> list[dict]:
    """只輸出事故前後片段；紅框僅在 accident_sec±mark_window 內。"""
    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise RuntimeError(f"cannot open {src}")
    src_fps = float(cap.get(cv2.CAP_PROP_FPS) or 25) or 25.0
    n_total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    duration = n_total / src_fps if src_fps > 0 else 0
    if clip_start_sec is not None:
        t0 = max(0.0, float(clip_start_sec))
    else:
        t0 = max(0.0, float(accident_sec) - pad_before)
    # 至少保留事故後數秒畫面
    t1 = min(duration, max(float(accident_sec) + pad_after, t0 + 12.0))
    if t1 <= t0 + 1.0:
        t1 = min(duration, t0 + 12.0)

    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 960)
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 540)
    out_w = 960
    out_h = max(360, int(h * out_w / max(w, 1)))
    if out_h % 2:
        out_h += 1

    tmp = dst.with_suffix(".tmp.mp4")
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(tmp), fourcc, target_fps, (out_w, out_h))
    timeline = []
    kept = 0
    # 依時間取樣
    t = t0
    while t <= t1 + 1e-6:
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
        ok, fr = cap.read()
        if not ok:
            t += 1.0 / target_fps
            continue
        fr = cv2.resize(fr, (out_w, out_h))
        boxes = predict_boxes(model, fr)
        score, level, detail = score_detections(boxes)
        mark = abs(t - accident_sec) <= mark_window
        # 預設只在事故附近畫物件框；中等右下片可全程標示
        draw_obj = True if draw_objects_always else (abs(t - accident_sec) <= max(mark_window, 3.0))
        ann = annotate_bgr(
            fr,
            boxes,
            hud={
                "title": title,
                "level": level if mark else detail.get("level", level),
                "score": score,
                "detail": detail,
            },
            prefer_mosaic=prefer_mosaic,
            mark_accident=mark,
            draw_objects=draw_obj,
        )
        writer.write(ann)
        timeline.append(
            {
                "frame": kept,
                "t_sec": round(t, 2),  # 原片絕對秒數
                "t_rel": round(t - t0, 2),
                "level": level,
                "score": int(score),
                "detail": detail,
                "has_accident_box": mark,
                "accident_sec": accident_sec,
            }
        )
        kept += 1
        t += 1.0 / target_fps
    cap.release()
    writer.release()
    try:
        to_h264(tmp, dst)
        tmp.unlink(missing_ok=True)
    except Exception as e:
        print("  h264 fallback", e)
        if tmp.exists():
            tmp.replace(dst)
    return timeline


def cut_clip(src: Path, dst: Path, t0: float, t1: float) -> None:
    ff = ffmpeg_exe()
    dur = max(0.3, t1 - t0)
    cmd = [
        ff,
        "-y",
        "-ss",
        f"{t0:.2f}",
        "-i",
        str(src),
        "-t",
        f"{dur:.2f}",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-an",
        str(dst),
    ]
    subprocess.run(cmd, check=True, capture_output=True)


def best_still_from_video(src: Path, dst: Path, prefer_high: bool = True) -> dict:
    """從下方播放用 clip 影片截一幀當上圖（優先中段、且紅框／高對比較明顯）。"""
    cap = cv2.VideoCapture(str(src))
    n_hint = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 30)
    best = None
    best_fr = None
    best_i = 0
    i = 0
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        # 紅通道偏高 → 較可能含「事故地點」紅框
        b, g, r = cv2.split(fr)
        redish = float(((r.astype(np.int16) - g.astype(np.int16)) > 40).mean())
        mid_bonus = 0.35 if abs(i - n_hint // 2) < max(2, n_hint // 5) else 0.0
        score = redish * 3.0 + mid_bonus + (0.001 * i if prefer_high else 0)
        if best is None or score > best:
            best = score
            best_fr = fr.copy()
            best_i = i
        i += 1
    cap.release()
    if best_fr is None:
        raise RuntimeError(f"empty video {src}")
    cv2.imwrite(str(dst), best_fr, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
    return {"frame": best_i}


def main():
    from ultralytics import YOLO

    OUT_DEMO.mkdir(parents=True, exist_ok=True)
    OUT_YOLO.mkdir(parents=True, exist_ok=True)
    model = YOLO(str(WEIGHTS) if WEIGHTS.exists() else "yolov8n.pt")

    raw_dir = OUT_DEMO / "_yt_raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    yt_meta = {}
    high_ann = None
    high_timeline = []
    high_accident_sec = 25.0
    high_pad_before = 6.0

    for item in YT:
        vid = item["video_id"]
        key = item["key"]
        level = item["level"]
        print(f"== {key} {vid} ==")
        raw_mp4 = raw_dir / f"{key}.mp4"
        ann_mp4 = OUT_YOLO / f"yt_{key}_ann.mp4"
        ann_still = OUT_YOLO / f"yt_{key}_still.jpg"
        thumb = raw_dir / f"{key}_thumb.jpg"

        accident_sec = float(item.get("accident_sec") or 10)
        pad_before = float(item.get("pad_before") or 6.0)
        mark_window = float(item.get("mark_window") or MARK_WINDOW)
        clip_start = item.get("clip_start_sec")
        clip_start_sec = float(clip_start) if clip_start is not None else None
        if clip_start_sec is not None:
            pad_before = max(0.0, accident_sec - clip_start_sec)
        draw_objects_always = bool(item.get("draw_objects_always"))
        prefer_mosaic = bool(item.get("prefer_mosaic"))
        # video_id 變更或過短 → 重抓
        id_tag = raw_dir / f"{key}.videoid"
        need_dl = (
            not raw_mp4.exists()
            or raw_mp4.stat().st_size < 50_000
            or (not id_tag.exists())
            or id_tag.read_text(encoding="utf-8").strip() != vid
        )
        ok_dl = False
        if need_dl:
            print("  downloading…")
            raw_mp4.unlink(missing_ok=True)
            ok_dl = download_yt(vid, raw_mp4, max_sec=max(50, int(accident_sec) + 25))
            if ok_dl:
                id_tag.write_text(vid, encoding="utf-8")
        else:
            ok_dl = True
            print("  reuse raw")

        timeline = []
        if ok_dl and raw_mp4.exists():
            print(
                f"  annotating video… (accident @{accident_sec}s, "
                f"start={clip_start_sec if clip_start_sec is not None else accident_sec - pad_before}, "
                f"boxes_always={draw_objects_always})"
            )
            timeline = annotate_video(
                model,
                raw_mp4,
                ann_mp4,
                title=item["place"][:18],
                accident_sec=accident_sec,
                mark_window=mark_window,
                pad_before=pad_before,
                clip_start_sec=clip_start_sec,
                draw_objects_always=draw_objects_always,
                prefer_mosaic=prefer_mosaic,
                target_fps=8.0 if draw_objects_always else 6.0,
            )
            # 代表幀：事故秒數那一幀（有紅框）
            if timeline:
                with_acc = [x for x in timeline if x.get("has_accident_box")]
                peak = min(
                    with_acc or timeline,
                    key=lambda x: abs(float(x.get("t_sec", 0)) - accident_sec),
                )
                cap = cv2.VideoCapture(str(ann_mp4))
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(peak["frame"]))
                ok, fr = cap.read()
                cap.release()
                if ok:
                    cv2.imwrite(str(ann_still), fr, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
                else:
                    best_still_from_video(ann_mp4, ann_still)
            else:
                fetch_thumb(vid, thumb)
                im = cv2.imread(str(thumb))
                if im is not None:
                    boxes = predict_boxes(model, im)
                    score, lv, detail = score_detections(boxes)
                    ann = annotate_bgr(
                        im,
                        boxes,
                        hud={"title": item["place"][:18], "level": lv, "score": score, "detail": detail},
                        prefer_mosaic=prefer_mosaic,
                        mark_accident=True,
                    )
                    cv2.imwrite(str(ann_still), ann, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
                    timeline = [{"frame": 0, "t_sec": accident_sec, "level": lv, "score": score, "detail": detail}]
        else:
            print("  thumb fallback…")
            fetch_thumb(vid, thumb)
            im = cv2.imread(str(thumb))
            if im is None:
                print("  SKIP no media")
                continue
            boxes = predict_boxes(model, im)
            score, lv, detail = score_detections(boxes)
            ann = annotate_bgr(
                im,
                boxes,
                hud={"title": item["place"][:18], "level": lv, "score": score, "detail": detail},
                prefer_mosaic=prefer_mosaic,
                mark_accident=True,
            )
            cv2.imwrite(str(ann_still), ann, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            # 用靜態圖做極短「影片」備援
            tmp = ann_mp4.with_suffix(".tmp.mp4")
            h, w = ann.shape[:2]
            if w % 2:
                ann = cv2.copyMakeBorder(ann, 0, 0, 0, 1, cv2.BORDER_REPLICATE)
                w += 1
            if h % 2:
                ann = cv2.copyMakeBorder(ann, 0, 1, 0, 0, cv2.BORDER_REPLICATE)
                h += 1
            writer = cv2.VideoWriter(str(tmp), cv2.VideoWriter_fourcc(*"mp4v"), 2, (w, h))
            for _ in range(16):
                writer.write(ann)
            writer.release()
            try:
                to_h264(tmp, ann_mp4)
                tmp.unlink(missing_ok=True)
            except Exception:
                tmp.replace(ann_mp4)
            timeline = [{"frame": 0, "t_sec": 0.0, "level": lv, "score": score, "detail": detail}]

        near = [x for x in timeline if abs(float(x.get("t_sec", 0)) - accident_sec) <= MARK_WINDOW]
        peak = max(near or timeline, key=lambda x: x["score"]) if timeline else {
            "level": level,
            "score": 0,
            "detail": {"n_person": 0, "n_car": 0, "n_motorcycle": 0, "n_conflicts": 0, "score": 0, "level": level},
        }
        yt_meta[level] = {
            "key": key,
            "video_id": vid,
            "accident_sec": accident_sec,
            "pad_before": pad_before,
            "accident_rel_sec": min(pad_before, max(0.0, accident_sec)),
            "annotated_image": f"/media-yolo/{ann_still.name}",
            "annotated_video": f"/media-yolo/{ann_mp4.name}" if ann_mp4.exists() else None,
            "peak": peak,
        }
        print(f"  still={ann_still.name} @{accident_sec}s peak={peak.get('level')} score={peak.get('score')}")
        if key == "sev_high" and ann_mp4.exists():
            high_ann = ann_mp4
            high_timeline = timeline
            high_accident_sec = accident_sec

    # —— 本地完整模擬片：用嚴重事故標註片 ——
    sim_path = OUT_DEMO / "yongkang_risk_sim.mp4"
    if high_ann and high_ann.exists():
        sim_path.write_bytes(high_ann.read_bytes())
        print(f"wrote sim ← {high_ann.name}")
    else:
        print("WARN: no high annotated video; keep old sim")

    # 嚴重事故固定約第 25 秒：前／中／後以該時刻切（標註片時間軸從 accident-6s 起）
    peak_t = float(high_accident_sec)
    ann_origin = peak_t - high_pad_before  # 與 annotate_video pad_before 對齊

    def abs_to_rel(t_abs: float) -> float:
        return max(0.0, float(t_abs) - ann_origin)

    # 絕對秒（原片）→ 再轉成標註片相對秒供裁切
    ranges_abs = {
        "before": (peak_t - 6.0, peak_t - 1.2, "事故前"),
        "accident": (peak_t - 1.2, peak_t + 1.5, "事故中"),
        "after": (peak_t + 1.5, peak_t + 8.0, "事故後"),
    }
    ranges = {
        k: (abs_to_rel(a), abs_to_rel(b), lab)
        for k, (a, b, lab) in ranges_abs.items()
    }
    # meta 對外顯示原片秒數
    ranges_meta_t = {k: (a, b) for k, (a, b, _) in ranges_abs.items()}

    clips = {}
    advice = {
        "before": "建議加強監看；可模擬通報備查。",
        "accident": "建議立即模擬通報警局／救援（僅寫入 log，非真 110）。",
        "after": "建議加強監看；可模擬通報備查。",
    }
    for key, (t0, t1, label) in ranges.items():
        clip_path = OUT_DEMO / f"clip_{key}.mp4"
        still_path = OUT_YOLO / f"clip_{key}_still.jpg"
        src = sim_path if sim_path.exists() else high_ann
        if src and src.exists():
            try:
                cut_clip(src, clip_path, t0, t1)
            except Exception as e:
                print(f"cut {key} fail: {e}")
                clip_path.write_bytes(src.read_bytes())
            # 上圖＝下方 clip 影片截圖（同一支，避免畫面不一致）
            try:
                best_still_from_video(clip_path, still_path)
            except Exception as e:
                print(f"still from clip {key} fail: {e}")
        a0, a1 = ranges_meta_t[key]
        segs = (
            [x for x in high_timeline if a0 <= float(x.get("t_sec", 0)) <= a1]
            if high_timeline
            else []
        )
        if segs:
            peak = max(segs, key=lambda x: x["score"])
            score, level, detail = int(peak["score"]), peak["level"], peak["detail"]
            if key == "accident" and level != "高":
                level = "高"
                score = max(score, 9)
                detail = {**detail, "level": "高", "score": score}
            elif key == "before" and score >= 9:
                level = "中"
                score = min(score, 8)
                detail = {**detail, "level": "中", "score": score}
        else:
            score, level, detail = 0, "中", {
                "n_person": 0,
                "n_car": 0,
                "n_motorcycle": 0,
                "n_conflicts": 0,
                "score": 0,
                "level": "中",
            }

        a0, a1 = ranges_meta_t[key]
        clips[key] = {
            "key": key,
            "label": label,
            "t0": round(t0, 2),  # 標註完整片相對秒（給跳轉）
            "t1": round(t1, 2),
            "t0_src": round(a0, 2),  # 原片絕對秒
            "t1_src": round(a1, 2),
            "video": f"/media/clip_{key}.mp4",
            "still": f"/media-yolo/clip_{key}_still.jpg",
            "best": {"level": level, "score": int(score), "detail": detail},
            "advice": advice[key],
        }
        print(f"clip {key}: src {a0:.1f}-{a1:.1f}s → rel {t0:.1f}-{t1:.1f}s level={level} score={score}")

    rr = {
        "summary": (
            f"事故前 {clips['before']['best']['level']}（{clips['before']['best']['score']}）→ "
            f"事故中 {clips['accident']['best']['level']}（{clips['accident']['best']['score']}，"
            f"衝突 {clips['accident']['best']['detail'].get('n_conflicts', 0)}）→ "
            f"事故後 {clips['after']['best']['level']}（{clips['after']['best']['score']}）。"
        ),
        "before": clips["before"]["best"],
        "accident": clips["accident"]["best"],
        "after": clips["after"]["best"],
        "action": advice["accident"],
    }
    clips_meta = {
        "has_real_cctv": False,
        "source_note": (
            f"嚴重事故約原片第 {peak_t:.0f} 秒；僅事故當下標紅框（不沿途標示）。"
            "事故前／中／後依此時刻裁切。非真實永康 CCTV、非真 110。"
        ),
        "place": "台中北屯・南興三路／順興街口（示範）",
        "sim_video": "/media/yongkang_risk_sim.mp4",
        "accident_peak_sec": round(peak_t, 2),
        "clips": clips,
        "legend": {"行人": "綠框", "汽車": "藍框", "機車": "橙框", "事故地點": "粗紅框"},
        "risk_report": rr,
        "yt_annotated": yt_meta,
        "still_bust": str(int(__import__("time").time())),
    }
    (OUT_DEMO / "clips_meta.json").write_text(
        json.dumps(clips_meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # demo-meta 時間軸（給完整片滑桿）
    if high_timeline:
        meta = {
            "video": "raw/vision_demo/yongkang_risk_sim.mp4",
            "fps": 8,
            "n_frames": len(high_timeline),
            "duration_sec": high_timeline[-1]["t_sec"] if high_timeline else 0,
            "district": "示範｜台灣路口事故",
            "place": "台中北屯・南興三路／順興街口",
            "note": "YouTube 事故實況＋YOLO 標註；風險為代理規則，非真實判定",
            "peak": max(high_timeline, key=lambda x: x["score"]),
            "timeline": high_timeline,
            "frames": high_timeline,
        }
        (OUT_DEMO / "yongkang_risk_sim.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    (OUT_YOLO / "yt_demos_meta.json").write_text(
        json.dumps(yt_meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("done.")


if __name__ == "__main__":
    main()
