"""為既有專案 pack 回填擦撞／追撞／交叉側撞占比，並更新 reasons 文字。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline import city_run  # noqa: E402
from web import projects as up  # noqa: E402


def _assign_nearest(cases: pd.DataFrame, segs: pd.DataFrame, max_m: float = 120.0) -> pd.Series:
    """平面近似：1 deg lat≈111km；lon 依緯度縮放。"""
    if cases.empty or segs.empty:
        return pd.Series(dtype=object)
    lat0 = float(segs["lat"].mean())
    m_lat = 111_000.0
    m_lon = 111_000.0 * max(np.cos(np.radians(lat0)), 0.2)
    c_xy = np.column_stack(
        [
            cases["lon"].astype(float).values * m_lon,
            cases["lat"].astype(float).values * m_lat,
        ]
    )
    s_xy = np.column_stack(
        [
            segs["lon"].astype(float).values * m_lon,
            segs["lat"].astype(float).values * m_lat,
        ]
    )
    ids = segs["segment_id"].astype(str).values
    out = []
    # 分塊避免記憶體爆
    step = 800
    for i in range(0, len(c_xy), step):
        block = c_xy[i : i + step]
        # (n, m)
        d2 = ((block[:, None, :] - s_xy[None, :, :]) ** 2).sum(axis=2)
        j = d2.argmin(axis=1)
        dist = np.sqrt(d2[np.arange(len(j)), j])
        for jj, dd in zip(j, dist):
            out.append(ids[jj] if dd <= max_m else None)
    return pd.Series(out, index=cases.index)


def enrich_project(project_id: str) -> dict:
    man = up.read_manifest(project_id)
    city_id = man.get("city_id") or "taipei"
    district = man.get("district") or None
    city_label = {"taipei": "臺北市", "tainan": "臺南市", "yongkang": "臺南市"}.get(city_id, "臺北市")
    base = up._proj_dir(project_id)
    feat_path = base / "pack" / "features" / "segment_features.parquet"
    segs_path = base / "pack" / "features" / "segments.parquet"
    cards_path = base / "pack" / "risk" / "segment_cards.json"
    if not feat_path.exists() or not cards_path.exists():
        raise FileNotFoundError("pack 不完整")

    print(f"load cases {city_label} {district or ''}…")
    cases = city_run._load_raw_cases(city_label, district=district)
    if cases.empty:
        raise RuntimeError("讀不到 raw 案件，請確認 raw/npa_* 資料")
    if "is_sideswipe" not in cases.columns:
        raise RuntimeError("案件缺少碰撞型態欄位")

    segs = pd.read_parquet(segs_path)
    if "lat" not in segs.columns or "lon" not in segs.columns:
        raise RuntimeError("segments 缺 lat/lon")
    id_col = "segment_id" if "segment_id" in segs.columns else "unit_id"
    segs = segs.copy()
    segs["segment_id"] = segs[id_col].astype(str)

    ok = cases.dropna(subset=["lat", "lon"]).copy()
    print(f"assign {len(ok)} cases → {len(segs)} units…")
    ok["segment_id"] = _assign_nearest(ok, segs[["segment_id", "lat", "lon"]])
    ok = ok[ok["segment_id"].notna()].copy()
    print(f"matched {len(ok)}")

    g = ok.groupby("segment_id")
    stats = g.agg(
        pct_sideswipe=("is_sideswipe", "mean"),
        pct_rear_end=("is_rear_end", "mean"),
        pct_angle=("is_angle", "mean"),
        pct_other_crash=("is_other_crash", "mean"),
        n=("is_sideswipe", "size"),
    ).reset_index()
    # 正規化
    s = (
        stats["pct_sideswipe"]
        + stats["pct_rear_end"]
        + stats["pct_angle"]
        + stats["pct_other_crash"]
    )
    for c in ("pct_sideswipe", "pct_rear_end", "pct_angle", "pct_other_crash"):
        stats[c] = np.where(s > 1e-9, stats[c] / s, 0.0)

    feat = pd.read_parquet(feat_path)
    for c in ("pct_sideswipe", "pct_rear_end", "pct_angle", "pct_other_crash"):
        if c in feat.columns:
            feat = feat.drop(columns=[c])
    feat = feat.merge(stats.drop(columns=["n"]), on="segment_id", how="left")
    for c in ("pct_sideswipe", "pct_rear_end", "pct_angle", "pct_other_crash"):
        feat[c] = feat[c].fillna(0.0)
    feat.to_parquet(feat_path, index=False)

    cards = pd.read_json(cards_path)
    for c in ("pct_sideswipe", "pct_rear_end", "pct_angle", "pct_other_crash"):
        if c in cards.columns:
            cards = cards.drop(columns=[c])
    cards = cards.merge(stats.drop(columns=["n"]), on="segment_id", how="left")
    for c in ("pct_sideswipe", "pct_rear_end", "pct_angle", "pct_other_crash"):
        cards[c] = cards[c].fillna(0.0)

    # reuse city_run reason builders via a thin apply
    def _form(row):
        parts = [
            ("擦撞", float(row.get("pct_sideswipe") or 0)),
            ("追撞", float(row.get("pct_rear_end") or 0)),
            ("交叉／側撞", float(row.get("pct_angle") or 0)),
            ("其他", float(row.get("pct_other_crash") or 0)),
        ]
        parts = [(n, p) for n, p in parts if p >= 0.05]
        if not parts:
            return ""
        top_n, _ = max(parts, key=lambda x: x[1])
        detail = "、".join(f"{n}約 {int(round(p * 100))}%" for n, p in sorted(parts, key=lambda x: -x[1])[:3])
        return f"{top_n}較多（{detail}）"

    def _rebuild_reasons(row):
        reasons = row.get("reasons")
        if hasattr(reasons, "tolist"):
            reasons = reasons.tolist()
        if not isinstance(reasons, list):
            reasons = []
        form = _form(row)
        out = []
        attached = False
        for x in reasons:
            if not isinstance(x, dict):
                continue
            item = dict(x)
            item.pop("form", None)
            if form and not attached and item.get("label") in {"機車相關", "路口衝突"}:
                item["form"] = form
                attached = True
            out.append(item)
        if form and not any(x.get("form") for x in out):
            top = max(
                [
                    ("擦撞", float(row.get("pct_sideswipe") or 0)),
                    ("追撞", float(row.get("pct_rear_end") or 0)),
                    ("交叉／側撞", float(row.get("pct_angle") or 0)),
                    ("其他", float(row.get("pct_other_crash") or 0)),
                ],
                key=lambda x: x[1],
            )
            out.append({"label": f"碰撞型態・{top[0]}較多", "pct": int(round(top[1] * 100)), "form": form})
        return out

    def _text(xs):
        bits = []
        for x in xs or []:
            if not isinstance(x, dict):
                bits.append(str(x))
                continue
            base = f"{x.get('label', '')}（約 {x.get('pct', '')}%"
            if x.get("form"):
                base += f"，{x['form']}"
            base += "）"
            bits.append(base)
        return "；".join(bits)

    cards["reasons"] = cards.apply(_rebuild_reasons, axis=1)
    cards["reasons_text"] = cards["reasons"].map(_text)
    cards.to_json(cards_path, orient="records", force_ascii=False)

    sample = cards.sort_values("y_train", ascending=False).head(3)
    print("sample reasons_text:")
    for _, r in sample.iterrows():
        print(" ", r["segment_id"], r["reasons_text"][:120])
    return {"ok": True, "matched_cases": int(len(ok)), "units": int(len(feat))}


def main():
    pid = None
    if len(sys.argv) > 1:
        pid = sys.argv[1]
    else:
        pid = up.get_active_project_id()
    if not pid:
        raise SystemExit("無作用中專案，請傳 project_id")
    print(enrich_project(pid))


if __name__ == "__main__":
    main()
