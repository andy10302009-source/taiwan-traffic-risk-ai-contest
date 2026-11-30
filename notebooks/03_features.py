"""α3：單元（路口／路段）特徵表。僅用 112–113 建特徵；114 只當答案（防洩漏）。"""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely import wkt
from shapely.geometry import Point

ROOT = Path(__file__).resolve().parents[1]
CLEAN = ROOT / "clean"
FEAT = ROOT / "features"
RAW = ROOT / "raw"
CRS_TM2 = "EPSG:3826"


def load_units() -> gpd.GeoDataFrame:
    df = pd.read_parquet(FEAT / "segments.parquet")
    gdf = gpd.GeoDataFrame(df, geometry=df["wkt"].map(wkt.loads), crs="EPSG:4326")
    return gdf.to_crs(CRS_TM2)


def ped_phase_flag(segs: gpd.GeoDataFrame) -> pd.Series:
    ped_path = RAW / "tainan_ped_phase.csv"
    if not ped_path.exists():
        return pd.Series(0, index=segs.index)
    ped = pd.read_csv(ped_path, encoding="utf-8-sig")
    ped = ped[ped["區域"].astype(str).str.contains("永康", na=False)].copy()
    if ped.empty:
        return pd.Series(0, index=segs.index)
    names = segs["name"].fillna("").astype(str)
    crossings = ped["路口"].astype(str).tolist()
    flags = []
    for nm in names:
        hit = 0
        if nm and nm != "nan":
            for c in crossings:
                if any(part and part in c for part in nm.replace(" ", "").split("、") if len(part) >= 2):
                    hit = 1
                    break
        flags.append(hit)
    return pd.Series(flags, index=segs.index)


def school_flag(segs_wgs: gpd.GeoDataFrame) -> pd.Series:
    schools = [
        (23.0215, 120.2595), (23.0268, 120.2570), (23.0298, 120.2355),
        (23.0275, 120.2548), (23.0390, 120.2540), (23.0055, 120.2490),
        (23.0008, 120.2495), (23.0210, 120.2245), (23.0335, 120.2320),
        (23.0165, 120.2460),
    ]
    g_sch = gpd.GeoDataFrame(
        geometry=[Point(lon, lat) for lat, lon in schools], crs="EPSG:4326"
    ).to_crs(CRS_TM2)
    segs_tm = segs_wgs.to_crs(CRS_TM2)
    buffered = g_sch.geometry.buffer(150)
    try:
        buf = buffered.union_all()
    except AttributeError:
        buf = buffered.unary_union
    flags = segs_tm.geometry.intersects(buf).astype(int)
    print("near_school positives", int(flags.sum()))
    return pd.Series(flags.values, index=segs_wgs.index)


def pop_proxy(segs_wgs: gpd.GeoDataFrame) -> pd.Series:
    """村里人口密度（若有 raw/yongkang_village_pop.csv）；否則 NaN，不硬造。"""
    path = RAW / "yongkang_village_pop.csv"
    if not path.exists():
        print("pop_density: no village file, leave NaN")
        return pd.Series(np.nan, index=segs_wgs.index)
    # 期望欄位：lon,lat,pop_density
    pop = pd.read_csv(path)
    if not {"lon", "lat", "pop_density"}.issubset(pop.columns):
        return pd.Series(np.nan, index=segs_wgs.index)
    g = gpd.GeoDataFrame(
        pop, geometry=gpd.points_from_xy(pop["lon"], pop["lat"]), crs="EPSG:4326"
    ).to_crs(CRS_TM2)
    segs_tm = segs_wgs.to_crs(CRS_TM2)
    vals = []
    sindex = g.sindex
    for geom in segs_tm.geometry:
        pt = geom.centroid if geom.geom_type != "Point" else geom
        cand = list(sindex.nearest(pt.bounds, return_all=False)) if hasattr(sindex, "nearest") else list(sindex.intersection(pt.buffer(500).bounds))
        if not cand:
            vals.append(np.nan)
            continue
        near = g.iloc[cand[0] if isinstance(cand[0], (int, np.integer)) else cand[0]]
        vals.append(float(near["pop_density"]))
    return pd.Series(vals, index=segs_wgs.index)


def main() -> None:
    segs = load_units()
    # 兼容：用 segment_id 當鍵（路口／路段皆有）
    if "unit_id" in segs.columns:
        segs["segment_id"] = segs["unit_id"]
    cases = pd.read_parquet(CLEAN / "cases_snapped.parquet")
    cases = cases[cases["snapped"]].copy()
    # 統一 unit 鍵
    if "unit_id" in cases.columns:
        cases["segment_id"] = cases["unit_id"].fillna(cases.get("segment_id"))

    def year_counts(y: str) -> pd.Series:
        sub = cases[cases["roc_year"] == y]
        return sub.groupby("segment_id").size().rename(f"y_{y}")

    y112, y113, y114 = year_counts("112"), year_counts("113"), year_counts("114")
    train = cases[cases["roc_year"].isin(["112", "113"])]

    # 嚴重度（附錄）：訓練期合計
    if "severity_S" in train.columns:
        sev = train.groupby("segment_id")["severity_S"].sum().rename("severity_train")
        sev114 = cases[cases["roc_year"] == "114"].groupby("segment_id")["severity_S"].sum().rename("severity_114")
    else:
        sev = pd.Series(dtype=float)
        sev114 = pd.Series(dtype=float)

    base_cols = ["name", "length_m"]
    for c in ("highway", "road_class", "oneway", "lanes", "unit_type", "ix_density_per_km"):
        if c in segs.columns:
            base_cols.append(c)

    feat = segs.set_index("segment_id")[base_cols].copy()
    feat["y_112"] = y112
    feat["y_113"] = y113
    feat["y_114"] = y114
    feat[["y_112", "y_113", "y_114"]] = feat[["y_112", "y_113", "y_114"]].fillna(0).astype(int)
    feat["y_train"] = feat["y_112"] + feat["y_113"]
    if len(sev):
        feat["severity_train"] = sev
        feat["severity_114"] = sev114
        feat[["severity_train", "severity_114"]] = feat[["severity_train", "severity_114"]].fillna(0)
    else:
        feat["severity_train"] = 0.0
        feat["severity_114"] = 0.0

    def mean_flag(col: str) -> pd.Series:
        return train.groupby("segment_id")[col].mean()

    # ★ 特徵僅來自 112–113（train）；絕不使用 114 年型態占比
    feat["pct_no_signal"] = mean_flag("no_signal")
    feat["pct_intersection"] = mean_flag("is_intersection")
    feat["pct_night"] = mean_flag("is_night")
    feat["pct_rain"] = mean_flag("is_rain")
    feat["pct_motorcycle"] = mean_flag("pct_motorcycle")
    feat["pct_pedestrian"] = mean_flag("pct_pedestrian")
    feat["pct_car"] = mean_flag("pct_car")
    feat["pct_poor_sight"] = mean_flag("poor_sight")
    feat["speed_median"] = train.groupby("segment_id")["速限"].median()

    segs_idx = segs.set_index("segment_id")
    # 連結度：對線用中點，對面用 centroid
    mids = []
    for geom in segs_idx.geometry:
        if geom.geom_type in ("Polygon", "MultiPolygon"):
            mids.append(geom.centroid)
        else:
            try:
                mids.append(geom.interpolate(0.5, normalized=True))
            except Exception:
                mids.append(geom.centroid)
    mid = gpd.GeoSeries(mids, index=segs_idx.index, crs=segs_idx.crs)
    sindex = segs_idx.sindex
    degrees = []
    for pt in mid:
        cand = list(sindex.intersection(pt.buffer(15).bounds))
        degrees.append(len(cand))
    feat["degree_proxy"] = degrees

    def bearing(line) -> float:
        try:
            if line.geom_type in ("Polygon", "MultiPolygon"):
                return 0.0
            coords = list(line.coords)
            x0, y0 = coords[0]
            x1, y1 = coords[-1]
            return float(np.degrees(np.arctan2(y1 - y0, x1 - x0)))
        except Exception:
            return 0.0

    feat["bearing"] = segs_idx.geometry.map(bearing)
    if "ix_density_per_km" not in feat.columns:
        feat["ix_density_per_km"] = 0.0
    if "oneway" not in feat.columns:
        feat["oneway"] = 0
    if "lanes" not in feat.columns:
        feat["lanes"] = np.nan
    # 車道數缺值：依道路等級中位數填補（交叉口常缺）
    if "lanes" in feat.columns:
        lanes = pd.to_numeric(feat["lanes"], errors="coerce")
        if "road_class" in feat.columns:
            med_by = feat.assign(_lanes=lanes).groupby("road_class")["_lanes"].transform("median")
            lanes = lanes.fillna(med_by)
        feat["lanes"] = lanes.fillna(float(lanes.median()) if lanes.notna().any() else 2.0)
    if "road_class" not in feat.columns:
        feat["road_class"] = "其他"
    if "unit_type" not in feat.columns:
        feat["unit_type"] = "segment"

    feat["is_intersection_unit"] = (feat["unit_type"] == "intersection").astype(int)
    feat["ped_phase"] = ped_phase_flag(segs).values
    feat["near_school"] = school_flag(segs.to_crs("EPSG:4326")).values
    feat["pop_density"] = pop_proxy(segs.to_crs("EPSG:4326")).values

    for c in [
        "pct_no_signal", "pct_intersection", "pct_night", "pct_rain",
        "pct_motorcycle", "pct_pedestrian", "pct_car", "pct_poor_sight",
        "speed_median", "ix_density_per_km", "oneway",
    ]:
        feat[c] = feat[c].fillna(0)

    feat["sample_insufficient"] = (feat["y_train"] < 5).astype(int)
    feat = feat.reset_index()
    out = FEAT / "segment_features.parquet"
    feat.to_parquet(out, index=False)
    print(f"wrote {out} rows={len(feat):,} train_cases={int(feat['y_train'].sum()):,}")
    print("NOTE: features from 112-113 only; y_114 is label only (no leakage).")
    print("done α3")


if __name__ == "__main__":
    main()
