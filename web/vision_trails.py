"""車輛軌跡：固定類別色、貼中心的曲線、離場刪線。"""

from __future__ import annotations

# OpenCV BGR。同一類別永遠同一色，不依 track 亂換。
CLASS_BGR = {
    "person": (46, 184, 46),
    "bicycle": (40, 184, 184),
    "car": (220, 80, 40),
    "motorcycle": (40, 150, 230),
    "bus": (180, 60, 200),
    "truck": (140, 90, 40),
}
CONFLICT_BGR = (36, 36, 220)
BOX_THICK = 2
CONFLICT_THICK = 3
TRAIL_THICK = 2
CONFLICT_TRAIL_THICK = 3


def center_outside_frame(
    cx: float,
    cy: float,
    w: int | float,
    h: int | float,
    *,
    margin: float = 4.0,
) -> bool:
    """車框中心是否已離開畫面（含極小邊界 margin）。"""
    if w <= 0 or h <= 0:
        return False
    return (
        cx < -margin
        or cy < -margin
        or cx > float(w) + margin
        or cy > float(h) + margin
    )


def prune_trails_left_frame(
    trails: dict,
    trail_cls: dict | None = None,
    *,
    width: int | float,
    height: int | float,
    margin: float = 4.0,
    archive: dict | None = None,
    drop_tids: set[int] | None = None,
) -> list[int]:
    """中心點離開畫面（或指定 drop）→ 刪除該車軌跡曲線。

    archive：可選，刪除前把點列封存，供事故原因分析仍可引用。
    """
    trail_cls = trail_cls if trail_cls is not None else {}
    removed: list[int] = []
    drop = set(drop_tids or ())

    for tid in list(trails.keys()):
        pts = trails.get(tid) or []
        reason_drop = tid in drop
        outside = False
        if pts:
            cx, cy = pts[-1]
            outside = center_outside_frame(cx, cy, width, height, margin=margin)
        else:
            reason_drop = True

        if not outside and not reason_drop:
            continue

        if archive is not None and pts:
            archive[tid] = list(pts)
        trails.pop(tid, None)
        trail_cls.pop(tid, None)
        removed.append(int(tid))
    return removed


def _iou_xyxy(a, b) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    if inter <= 0:
        return 0.0
    aa = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    bb = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    return inter / max(aa + bb - inter, 1e-9)


def dedupe_boxes(boxes: list[dict], iou_thr: float = 0.5) -> list[dict]:
    """同類重疊框只留信心較高的一格，避免方框疊在一起。"""
    ordered = sorted(boxes or [], key=lambda b: float(b.get("conf") or 0), reverse=True)
    kept: list[dict] = []
    for b in ordered:
        xy = b.get("xyxy")
        if not xy or len(xy) < 4:
            continue
        if any(
            k.get("cls") == b.get("cls") and _iou_xyxy(k["xyxy"], xy) >= iou_thr
            for k in kept
        ):
            continue
        kept.append(b)
    return kept


def smooth_centers(pts: list) -> list[tuple[float, float]]:
    """輕微平滑抖動，起點與終點維持真實車心，曲線才貼得準。"""
    if not pts:
        return []
    raw = [(float(p[0]), float(p[1])) for p in pts]
    if len(raw) < 3:
        return raw
    out = [raw[0]]
    for i in range(1, len(raw) - 1):
        x = (raw[i - 1][0] + 2.0 * raw[i][0] + raw[i + 1][0]) / 4.0
        y = (raw[i - 1][1] + 2.0 * raw[i][1] + raw[i + 1][1]) / 4.0
        out.append((x, y))
    out.append(raw[-1])
    return out


def class_bgr(name: str | None, *, conflict: bool = False) -> tuple[int, int, int]:
    if conflict:
        return CONFLICT_BGR
    return CLASS_BGR.get(name or "", CLASS_BGR["car"])


def pixel_speed(
    cx0: float,
    cy0: float,
    cx1: float,
    cy1: float,
    dt: float,
) -> float:
    """兩點車心位移 ÷ 時間差 → 像素／秒。"""
    if dt <= 1e-6:
        return 0.0
    return ((cx1 - cx0) ** 2 + (cy1 - cy0) ** 2) ** 0.5 / dt


def smooth_speed(hist: list[float], value: float, *, maxlen: int = 5) -> float:
    """最近幾次像素速度平均，抑制框抖。"""
    hist.append(float(value))
    if len(hist) > maxlen:
        del hist[: len(hist) - maxlen]
    if not hist:
        return 0.0
    return sum(hist) / len(hist)


def road_pixel_grid(
    boxes: list[dict],
    *,
    width: int | float,
    height: int | float,
    cols: int = 8,
    rows: int = 6,
    road_top_ratio: float = 0.28,
) -> dict:
    """馬路像素格分析：畫面下方為路面帶，格內統計車數與平均像素速度。

    無地面座標時用像素格做對標／比較（同列深度較接近）。
    """
    w = max(float(width), 1.0)
    h = max(float(height), 1.0)
    cols = max(2, int(cols))
    rows = max(2, int(rows))
    road_top = h * float(road_top_ratio)
    road_h = max(h - road_top, 1.0)
    cell_w = w / cols
    cell_h = road_h / rows

    cells: dict[str, dict] = {}
    for r in range(rows):
        for c in range(cols):
            cid = f"R{r}C{c}"
            cells[cid] = {
                "id": cid,
                "row": r,
                "col": c,
                "x0": round(c * cell_w, 1),
                "y0": round(road_top + r * cell_h, 1),
                "x1": round((c + 1) * cell_w, 1),
                "y1": round(road_top + (r + 1) * cell_h, 1),
                "n": 0,
                "speeds": [],
                "mean_speed_px_s": 0.0,
                "track_ids": [],
            }

    for b in boxes or []:
        xy = b.get("xyxy") or []
        if len(xy) < 4:
            continue
        # 用底邊中點（較接近輪胎／路面）對格
        cx = (float(xy[0]) + float(xy[2])) / 2.0
        cy = float(xy[3])
        if cy < road_top:
            b["grid_cell"] = None
            b["grid_note"] = "路面帶外"
            continue
        col = min(cols - 1, max(0, int((cx / w) * cols)))
        row = min(rows - 1, max(0, int(((cy - road_top) / road_h) * rows)))
        cid = f"R{row}C{col}"
        cell = cells[cid]
        cell["n"] += 1
        tid = int(b.get("track_id") or 0)
        if tid:
            cell["track_ids"].append(tid)
        sp = float(b.get("speed_smooth_px_s") or b.get("speed_px_s") or 0)
        if sp > 0:
            cell["speeds"].append(sp)
        b["grid_cell"] = cid
        b["grid_row"] = row
        b["grid_col"] = col

    out_cells = []
    for cell in cells.values():
        spds = cell.pop("speeds")
        cell["mean_speed_px_s"] = round(sum(spds) / len(spds), 1) if spds else 0.0
        out_cells.append(cell)

    return {
        "cols": cols,
        "rows": rows,
        "cell_w": round(cell_w, 1),
        "cell_h": round(cell_h, 1),
        "road_top": round(road_top, 1),
        "road_top_ratio": road_top_ratio,
        "unit": "px/s",
        "note": "無地面座標｜像素格對標馬路帶｜同列深度較接近才可比相對快慢",
        "cells": out_cells,
    }


def active_trails_only(
    trails: dict,
    *,
    width: int | float,
    height: int | float,
    margin: float = 4.0,
    active_ids: set[int] | None = None,
) -> dict:
    """繪圖用：只保留中心仍在畫面內（且可選仍在場）的軌跡。"""
    out = {}
    for tid, pts in (trails or {}).items():
        if not pts or len(pts) < 1:
            continue
        if active_ids is not None and int(tid) not in active_ids:
            continue
        cx, cy = pts[-1]
        if center_outside_frame(cx, cy, width, height, margin=margin):
            continue
        out[tid] = pts
    return out
