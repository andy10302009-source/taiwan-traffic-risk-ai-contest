"""輕量縣市計算：匯入事故或篩選既有 clean 案件 → 叢集單元 → NB/EB → 專案 pack。

不寫入原永康 risk/features；輸出到 user_projects/{id}/pack。
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


ProgressCb = Callable[[float, str, str], None]


def _noop(p: float, step: str, msg: str) -> None:
    return None


def _city_label(city_id: str) -> str:
    from web.cities import get_city_by_id

    c = get_city_by_id(city_id) or {}
    return str(c.get("label") or city_id)


def _load_imported_accidents(project_id: str) -> pd.DataFrame:
    from web.projects import list_rows

    rows = [r for r in list_rows(project_id, "accidents") if r.get("enabled")]
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    df["lat"] = df["lat"].astype(float)
    df["lon"] = df["lon"].astype(float)
    df["roc_year"] = df["year"].astype(str).str.extract(r"(11[2-5])", expand=False)
    # infer year from date if missing
    miss = df["roc_year"].isna()
    if miss.any():
        y2 = df.loc[miss, "date"].astype(str).str.extract(r"(11[2-5]|202[3-6])", expand=False)
        df.loc[miss, "roc_year"] = y2.map(
            lambda x: x if isinstance(x, str) and x.startswith("11") else (str(int(x) - 1911) if pd.notna(x) and str(x).isdigit() else None)
        )
    df["roc_year"] = df["roc_year"].fillna("113")
    df["發生地點"] = df.get("note", "")
    df["city"] = df.get("city", "").astype(str).str.replace("台", "臺", regex=False)
    df["district"] = df.get("district", "").astype(str)
    df["pct_motorcycle"] = 0.5
    df["pct_pedestrian"] = 0.1
    df["pct_car"] = 0.4
    df["no_signal"] = 0
    df["is_intersection"] = 0
    df["is_night"] = 0
    df["is_rain"] = 0
    df["poor_sight"] = 0
    df["severity_S"] = 1.0
    return df


RAW_USECOLS = [
    "發生日期",
    "發生時間",
    "事故類別名稱",
    "發生地點",
    "經度",
    "緯度",
    "死亡受傷人數",
    "天候名稱",
    "光線名稱",
    "道路型態大類別名稱",
    "事故位置大類別名稱",
    "號誌-號誌種類名稱",
    "道路障礙-視距名稱",
    "當事者區分-類別-大類別名稱-車種",
    "肇因研判子類別名稱-主要",
    "事故類型及型態大類別名稱",
    "事故類型及型態子類別名稱",
]


def _load_repo_cases(
    city_id: str,
    city_label: str,
    district: str | None = None,
    progress: ProgressCb | None = None,
) -> pd.DataFrame:
    path = ROOT / "clean" / "cases_tainan.parquet"
    if city_id == "tainan" and path.exists():
        df = pd.read_parquet(path)
        if district and "district" in df.columns:
            df = df[df["district"].astype(str).str.strip() == district].copy()
        return df
    return _load_raw_cases(city_label, district=district, progress=progress)


def _iter_raw_chunks(path: Path, usecols: list[str]):
    for enc in ("utf-8-sig", "utf-8", "cp950", "big5"):
        try:
            yield from pd.read_csv(
                path,
                encoding=enc,
                usecols=lambda c: c in usecols,
                chunksize=120_000,
                low_memory=False,
            )
            return
        except ValueError:
            continue
        except Exception:
            continue
    return


def _parse_casualties(s: object) -> tuple[int, int]:
    text = str(s) if pd.notna(s) else ""
    import re

    d = re.search(r"死亡\s*(\d+)", text)
    i = re.search(r"受傷\s*(\d+)", text)
    return int(d.group(1) if d else 0), int(i.group(1) if i else 0)


def _extract_city_district(place: object) -> tuple[str, str]:
    import re

    s = str(place or "").replace("台", "臺")
    m = re.search(
        r"(基隆市|臺北市|新北市|桃園市|新竹市|新竹縣|苗栗縣|臺中市|彰化縣|南投縣|雲林縣|嘉義市|嘉義縣|臺南市|高雄市|屏東縣|宜蘭縣|花蓮縣|臺東縣|澎湖縣|金門縣|連江縣)([^\s、,，/]+?[區鄉鎮市])",
        s,
    )
    if m:
        return m.group(1), m.group(2)
    m2 = re.search(
        r"(基隆市|臺北市|新北市|桃園市|新竹市|新竹縣|苗栗縣|臺中市|彰化縣|南投縣|雲林縣|嘉義市|嘉義縣|臺南市|高雄市|屏東縣|宜蘭縣|花蓮縣|臺東縣|澎湖縣|金門縣|連江縣)",
        s,
    )
    return (m2.group(1), "") if m2 else ("", "")


def _load_raw_cases(
    city_label: str,
    district: str | None = None,
    progress: ProgressCb | None = None,
) -> pd.DataFrame:
    """從全省 raw CSV 篩縣市／行政區。只讀必要欄、分塊，避免整檔卡住。"""
    cb = progress or _noop
    raw_dir = ROOT / "raw"
    city_label = city_label.replace("台", "臺")
    district = (district or "").strip()
    files: list[tuple[str, Path]] = []
    for year in ("112", "113", "114"):
        folder = raw_dir / f"npa_{year}"
        if not folder.exists():
            continue
        for csv in sorted(folder.glob("*.csv")):
            if csv.name in {"file.csv", "manifest.csv", "schema-file.csv"}:
                continue
            if "A1" not in csv.name and "A2" not in csv.name:
                continue
            files.append((year, csv))
    parts = []
    total = max(len(files), 1)
    for i, (year, csv) in enumerate(files, start=1):
        cb(5 + 20 * i / total, "load", f"讀 {year} {csv.name}（{i}/{total}）…")
        for chunk in _iter_raw_chunks(csv, RAW_USECOLS):
            if chunk is None or chunk.empty or "發生地點" not in chunk.columns:
                continue
            place = chunk["發生地點"].astype(str).str.replace("台", "臺", regex=False)
            mask = place.str.contains(city_label, na=False)
            if district:
                mask = mask & place.str.contains(district, na=False)
            hit = chunk.loc[mask].copy()
            if hit.empty:
                continue
            hit["roc_year"] = year
            parts.append(hit)
    if not parts:
        return pd.DataFrame()
    cb(26, "dedup", "去重合案…")
    raw = pd.concat(parts, ignore_index=True)
    raw["lon"] = pd.to_numeric(raw.get("經度"), errors="coerce")
    raw["lat"] = pd.to_numeric(raw.get("緯度"), errors="coerce")
    raw["lon5"] = raw["lon"].round(5)
    raw["lat5"] = raw["lat"].round(5)
    raw["dt_key"] = (
        raw["發生日期"].astype(str)
        + "_"
        + raw["發生時間"].astype(str)
        + "_"
        + raw["事故類別名稱"].astype(str)
        + "_"
        + raw["lon5"].astype(str)
        + "_"
        + raw["lat5"].astype(str)
    )
    raw = raw.drop_duplicates("dt_key", keep="first").reset_index(drop=True)
    cas = raw["死亡受傷人數"].map(_parse_casualties) if "死亡受傷人數" in raw.columns else [(0, 0)] * len(raw)
    raw["death"] = [a for a, _ in cas]
    raw["injure"] = [b for _, b in cas]
    pairs = raw["發生地點"].map(_extract_city_district)
    raw["city"] = [a for a, _ in pairs]
    raw["district"] = [b for _, b in pairs]
    if district:
        raw = raw[(raw["district"] == district) | raw["發生地點"].astype(str).str.contains(district, na=False)].copy()
    veh = raw.get("當事者區分-類別-大類別名稱-車種", pd.Series("", index=raw.index)).astype(str)
    cause = raw.get("肇因研判子類別名稱-主要", pd.Series("", index=raw.index)).astype(str)
    typ = raw.get("事故類型及型態子類別名稱", pd.Series("", index=raw.index)).astype(str)
    kind = raw.get("事故類型及型態大類別名稱", pd.Series("", index=raw.index)).astype(str)
    road = raw.get("道路型態大類別名稱", pd.Series("", index=raw.index)).astype(str)
    pos = raw.get("事故位置大類別名稱", pd.Series("", index=raw.index)).astype(str)
    sig = raw.get("號誌-號誌種類名稱", pd.Series("", index=raw.index)).astype(str)
    sight = raw.get("道路障礙-視距名稱", pd.Series("", index=raw.index)).astype(str)
    light = raw.get("光線名稱", pd.Series("", index=raw.index)).astype(str)
    weather = raw.get("天候名稱", pd.Series("", index=raw.index)).astype(str)
    raw["severity_S"] = raw["injure"] + 10 * raw["death"]
    raw["pct_motorcycle"] = veh.str.contains("機車", na=False).astype(float)
    raw["pct_pedestrian"] = (
        veh.str.contains("行人", na=False)
        | kind.str.contains("人與", na=False)
        | cause.str.contains("行人", na=False)
        | typ.str.contains("穿越道路", na=False)
    ).astype(float)
    raw["pct_car"] = veh.str.contains("小客車|大客車|貨車|汽車", na=False, regex=True).astype(float)
    # 碰撞型態：擦撞／追撞／交叉側撞／其他
    blob = (typ.fillna("") + "｜" + kind.fillna("")).astype(str)
    raw["is_sideswipe"] = blob.str.contains("擦撞", na=False).astype(float)
    raw["is_rear_end"] = blob.str.contains("追撞", na=False).astype(float)
    raw["is_angle"] = (
        blob.str.contains(r"交叉撞|側撞|路口閃|直角", na=False, regex=True)
        & ~blob.str.contains("擦撞|追撞", na=False, regex=True)
    ).astype(float)
    typed = blob.str.len().gt(1) & ~blob.str.match(r"^\s*(nan|None|｜)?\s*$", na=False)
    claimed = (raw["is_sideswipe"] + raw["is_rear_end"] + raw["is_angle"]) > 0
    raw["is_other_crash"] = (typed & ~claimed).astype(float)
    raw["no_signal"] = sig.str.contains("無號誌", na=False).astype(int)
    raw["is_intersection"] = (road.str.contains("交叉", na=False) | pos.str.contains("交叉|路口", na=False, regex=True)).astype(int)
    raw["is_night"] = (light.str.contains("夜|昏暗", na=False, regex=True)).astype(int)
    raw["is_rain"] = weather.str.contains("雨", na=False).astype(int)
    raw["poor_sight"] = (~sight.str.contains("良好", na=False)).astype(int)
    raw["coord_ok"] = raw["lon"].notna() & raw["lat"].notna()
    return raw[
        [
            "roc_year",
            "發生地點",
            "city",
            "district",
            "lon",
            "lat",
            "severity_S",
            "pct_motorcycle",
            "pct_pedestrian",
            "pct_car",
            "is_sideswipe",
            "is_rear_end",
            "is_angle",
            "is_other_crash",
            "no_signal",
            "is_intersection",
            "is_night",
            "is_rain",
            "poor_sight",
            "coord_ok",
        ]
    ]

def _cluster_units(cases: pd.DataFrame, cell_deg: float = 0.004) -> pd.DataFrame:
    """以經緯網格當分析單元（OSM 失敗時備援）。"""
    c = cases.dropna(subset=["lat", "lon"]).copy()
    if c.empty:
        raise ValueError("沒有可用座標的事故資料")
    c["gx"] = (c["lon"] / cell_deg).round().astype(int)
    c["gy"] = (c["lat"] / cell_deg).round().astype(int)
    c["segment_id"] = c.apply(lambda r: f"G{r.gx}_{r.gy}", axis=1)
    c["unit_type"] = "segment"
    c["snap_lat"] = c["lat"]
    c["snap_lon"] = c["lon"]
    c["snap_name"] = ""
    return c


def _osm_snap_units(
    cases: pd.DataFrame,
    *,
    city_label: str,
    district: str | None = None,
    progress: ProgressCb | None = None,
) -> pd.DataFrame:
    """把事故吸附到 OSM 真實交叉口（優先）／路段，讓地圖點落在路口上。"""
    import geopandas as gpd
    import osmnx as ox
    from shapely.geometry import LineString

    cb = progress or _noop
    c = cases.dropna(subset=["lat", "lon"]).copy()
    if c.empty:
        raise ValueError("沒有可用座標的事故資料")
    place = f"{district}, {city_label}, Taiwan" if district else f"{city_label}, Taiwan"
    cb(32, "osm", f"下載 OSM 路網：{place}…")
    ox.settings.use_cache = True
    ox.settings.log_console = False
    try:
        G = ox.graph_from_place(place, network_type="drive", simplify=True)
    except Exception:
        # 用案件 bbox 備援
        pad = 0.01
        north, south = float(c["lat"].max()) + pad, float(c["lat"].min()) - pad
        east, west = float(c["lon"].max()) + pad, float(c["lon"].min()) - pad
        G = ox.graph_from_bbox(bbox=(west, south, east, north), network_type="drive", simplify=True)

    nodes, edges = ox.graph_to_gdfs(G, nodes=True, edges=True)
    nodes = nodes.to_crs(3826)
    edges = edges.to_crs(3826)
    if "street_count" in nodes.columns:
        ix = nodes[nodes["street_count"].fillna(0).astype(int) >= 3].copy()
    else:
        deg = dict(G.degree())
        ix = nodes.loc[[i for i, d in deg.items() if d >= 3]].copy()
    if ix.empty:
        ix = nodes.copy()
    ix = ix.reset_index(drop=False)
    ix["unit_id"] = [f"IX{i:05d}" for i in range(len(ix))]
    ix["unit_type"] = "intersection"
    ix["name"] = ix["unit_id"].map(lambda x: f"路口_{x}")
    ix_cent = ix.copy()
    ix_cent["geometry"] = ix.geometry

    # 路段：保留必要 highway
    keep = {
        "motorway", "trunk", "primary", "secondary", "tertiary", "unclassified",
        "residential", "living_street", "primary_link", "secondary_link",
        "tertiary_link", "trunk_link", "motorway_link",
    }

    def _hw(v):
        if isinstance(v, list):
            v = v[0] if v else ""
        return str(v) if pd.notna(v) else ""

    edges = edges.copy()
    edges["highway_norm"] = edges["highway"].map(_hw)
    edges = edges[edges["highway_norm"].isin(keep)].copy()
    edges = edges[~edges.geometry.is_empty & edges.geometry.notna()].copy()
    edges = edges.reset_index(drop=True)
    edges["unit_id"] = [f"S{i:06d}" for i in range(len(edges))]
    edges["unit_type"] = "segment"
    edges["name"] = edges.get("name", "").map(
        lambda n: (n[0] if isinstance(n, list) and n else (str(n) if pd.notna(n) else ""))
    )

    g_cases = gpd.GeoDataFrame(
        c,
        geometry=gpd.points_from_xy(c["lon"], c["lat"]),
        crs="EPSG:4326",
    ).to_crs(3826)
    if "dt_key" not in g_cases.columns:
        g_cases["dt_key"] = (
            g_cases["lon"].round(5).astype(str)
            + "_"
            + g_cases["lat"].round(5).astype(str)
            + "_"
            + g_cases.get("roc_year", pd.Series("0", index=g_cases.index)).astype(str)
            + "_"
            + pd.Series(range(len(g_cases)), index=g_cases.index).astype(str)
        )

    cb(36, "osm", "吸附交叉路口…")
    j_ix = gpd.sjoin_nearest(
        g_cases,
        ix_cent[["unit_id", "unit_type", "name", "geometry"]],
        how="left",
        max_distance=40.0,
        distance_col="ix_dist_m",
    )
    j_ix = j_ix.sort_values("ix_dist_m").drop_duplicates(subset=["dt_key"], keep="first")
    hit_ix = j_ix[j_ix["unit_id"].notna()].copy()
    remain = g_cases[~g_cases["dt_key"].isin(set(hit_ix["dt_key"]))].copy()

    if not remain.empty and not edges.empty:
        cb(38, "osm", "其餘吸附路段…")
        j_seg = gpd.sjoin_nearest(
            remain,
            edges[["unit_id", "unit_type", "name", "geometry"]],
            how="left",
            max_distance=35.0,
            distance_col="seg_dist_m",
        )
        j_seg = j_seg.sort_values("seg_dist_m").drop_duplicates(subset=["dt_key"], keep="first")
    else:
        j_seg = remain.copy()
        j_seg["unit_id"] = pd.NA
        j_seg["unit_type"] = "segment"
        j_seg["name"] = ""

    # 路口／路段中心座標（WGS84）
    ix_ll = ix_cent.to_crs(4326)
    ix_pos = {
        str(r.unit_id): (float(r.geometry.y), float(r.geometry.x), str(r.name or r.unit_id))
        for r in ix_ll.itertuples()
    }
    edges_ll = edges.to_crs(4326)
    seg_pos = {}
    for r in edges_ll.itertuples():
        g = r.geometry
        if g is None or g.is_empty:
            continue
        pt = g.interpolate(0.5, normalized=True) if g.geom_type != "Point" else g
        seg_pos[str(r.unit_id)] = (float(pt.y), float(pt.x), str(r.name or r.unit_id))

    frames = []
    for frame, kind in ((hit_ix, "intersection"), (j_seg, "segment")):
        if frame is None or frame.empty:
            continue
        f = frame.copy()
        f["segment_id"] = f["unit_id"].astype(str)
        snaps = []
        for _, row in f.iterrows():
            uid = str(row.get("unit_id") or "")
            if kind == "intersection" and uid in ix_pos:
                lat, lon, nm = ix_pos[uid]
            elif uid in seg_pos:
                lat, lon, nm = seg_pos[uid]
            else:
                lat, lon, nm = float(row["lat"]), float(row["lon"]), str(row.get("發生地點") or uid)
            snaps.append((lat, lon, nm, "intersection" if uid in ix_pos else "segment"))
        f["snap_lat"] = [a for a, _, _, _ in snaps]
        f["snap_lon"] = [b for _, b, _, _ in snaps]
        f["snap_name"] = [c for _, _, c, _ in snaps]
        f["unit_type"] = [d for _, _, _, d in snaps]
        frames.append(f)

    out = pd.concat(frames, ignore_index=True) if frames else c
    # 未吸附者退回原點並自成單元
    missing = c[~c["dt_key"].isin(set(out["dt_key"]))].copy() if "dt_key" in c.columns else pd.DataFrame()
    if not missing.empty:
        missing["segment_id"] = [f"U{i:06d}" for i in range(len(missing))]
        missing["snap_lat"] = missing["lat"]
        missing["snap_lon"] = missing["lon"]
        missing["snap_name"] = missing.get("發生地點", "")
        missing["unit_type"] = "segment"
        out = pd.concat([out, missing], ignore_index=True)
    out["lat"] = out["snap_lat"]
    out["lon"] = out["snap_lon"]
    return out


def _year_counts(g: pd.DataFrame, years: list[str]) -> dict[str, int]:
    out = {}
    for y in years:
        out[y] = int((g["roc_year"].astype(str) == str(y)).sum())
    return out


def run_city_pipeline(
    project_id: str,
    *,
    city_id: str,
    train_years: list[str] | None = None,
    predict_year: str = "115",
    district: str | None = None,
    progress: ProgressCb | None = None,
) -> dict:
    from web.projects import (
        _proj_dir,
        pack_ready,
        read_manifest,
        write_manifest,
        write_progress,
    )

    cb = progress or _noop
    # 預設不含 114：回測／Capture 常用 y_114 當答案年，避免訓練洩漏
    train_years = [str(y) for y in (train_years or ["112", "113"])]
    predict_year = str(predict_year or "115")
    # 若使用者把答案年（114）勾進訓練，仍保留年欄，但 y_train／EB 改用不含 114 的年分，並標記誠實旗標
    label_years_for_holdout = {"114"}
    train_years_fit = [y for y in train_years if y not in label_years_for_holdout or predict_year == y]
    if not train_years_fit:
        train_years_fit = ["112", "113"]
    train_leak_holdout = [y for y in train_years if y in label_years_for_holdout and y != predict_year]
    district = (district or "").strip()
    city_label = _city_label(city_id)
    out_root = _proj_dir(project_id) / "pack"
    risk_dir = out_root / "risk"
    feat_dir = out_root / "features"
    risk_dir.mkdir(parents=True, exist_ok=True)
    feat_dir.mkdir(parents=True, exist_ok=True)

    def tick(p: float, step: str, msg: str) -> None:
        write_progress(project_id, p, step, msg)
        cb(p, step, msg)

    tick(5, "load", "載入事故資料…")
    cases = _load_imported_accidents(project_id)
    source = "import"
    if cases.empty:
        cases = _load_repo_cases(city_id, city_label, district=district, progress=tick)
        source = "repo_clean" if city_id == "tainan" else "repo_raw"
    if cases.empty:
        raise ValueError(
            f"「{city_label}」沒有可用事故資料。請先在專案匯入含 lat/lon 的事故 CSV，或確認 raw/npa_112~114 有該縣市案件。"
        )

    if source == "import" and "city" in cases.columns:
        cc = cases["city"].astype(str).str.replace("台", "臺", regex=False).str.strip()
        if (cc != "").any():
            cases = cases[(cc == city_label.replace("台", "臺")) | (cc == "")].copy()
            if cases.empty:
                raise ValueError(f"匯入資料內沒有 {city_label} 的事故列")

    if district and "district" in cases.columns:
        cases = cases[cases["district"].astype(str).str.strip() == district].copy()
        if cases.empty:
            raise ValueError(f"{city_label}／{district} 沒有可用事故資料")

    source_label = source + (("／" + district) if district else "")
    tick(20, "filter", f"可用案件 {len(cases)} 筆（來源 {source_label}）")
    # 訓練年過濾（保留預測年若有，供回測）
    years_keep = set(train_years) | {predict_year}
    if "roc_year" in cases.columns:
        cases = cases[cases["roc_year"].astype(str).isin(years_keep) | cases["roc_year"].isna()].copy()
        if cases.empty:
            raise ValueError("篩選訓練／預測年後無案件")
    # 座標品質
    cases = cases.dropna(subset=["lat", "lon"]).copy()
    cases = cases[
        (cases["lat"].astype(float) >= 21.5)
        & (cases["lat"].astype(float) <= 26.5)
        & (cases["lon"].astype(float) >= 118.0)
        & (cases["lon"].astype(float) <= 123.0)
    ]
    if "usable_coord" in cases.columns:
        cases = cases[cases["usable_coord"].fillna(True).astype(bool)]
    if "coord_ok" in cases.columns:
        cases = cases[cases["coord_ok"].fillna(True).astype(bool)]
    if cases.empty:
        raise ValueError("篩選有效座標後無案件")

    tick(35, "cluster", "OSM 吸附交叉路口…")
    try:
        cases = _osm_snap_units(cases, city_label=city_label, district=district, progress=tick)
        snap_method = "osm_intersection"
    except Exception as e:
        tick(35, "cluster", f"OSM 失敗改網格：{str(e)[:80]}")
        cases = _cluster_units(cases)
        snap_method = "grid_cluster"
    all_years = sorted(set(train_years) | {predict_year, "112", "113", "114", "115"})

    rows = []
    for sid, g in cases.groupby("segment_id"):
        yc = _year_counts(g, ["112", "113", "114", "115"])
        y_train = sum(yc.get(y, 0) for y in train_years_fit)
        lat = float(g["snap_lat"].iloc[0]) if "snap_lat" in g.columns else float(g["lat"].mean())
        lon = float(g["snap_lon"].iloc[0]) if "snap_lon" in g.columns else float(g["lon"].mean())
        # 路口用直徑代理；路段約 100m
        utype = str(g["unit_type"].iloc[0]) if "unit_type" in g.columns else "segment"
        if utype != "intersection":
            # 若多數原始事故是路口型，仍標成路口
            pct_ix_raw = float(g["is_intersection"].mean()) if "is_intersection" in g.columns else 0.0
            if pct_ix_raw >= 0.5:
                utype = "intersection"
        length_m = 50.0 if utype == "intersection" else 100.0
        name = ""
        if "snap_name" in g.columns and str(g["snap_name"].iloc[0] or "").strip():
            name = str(g["snap_name"].iloc[0]).strip()
        if not name or name.startswith("路口_"):
            raw_name = str(g["發生地點"].dropna().astype(str).head(1).tolist()[0] if "發生地點" in g.columns else sid)
            if raw_name:
                name = raw_name
        if len(name) > 40:
            name = name[:37] + "…"
        pct_m = float(g["pct_motorcycle"].mean()) if "pct_motorcycle" in g.columns else 0.5
        pct_p = float(g["pct_pedestrian"].mean()) if "pct_pedestrian" in g.columns else 0.1
        pct_c = float(g["pct_car"].mean()) if "pct_car" in g.columns else 0.4
        pct_ss = float(g["is_sideswipe"].mean()) if "is_sideswipe" in g.columns else 0.0
        pct_re = float(g["is_rear_end"].mean()) if "is_rear_end" in g.columns else 0.0
        pct_ang = float(g["is_angle"].mean()) if "is_angle" in g.columns else 0.0
        pct_oth = float(g["is_other_crash"].mean()) if "is_other_crash" in g.columns else 0.0
        # 正規化型態占比（僅在有型態標記時）
        form_sum = pct_ss + pct_re + pct_ang + pct_oth
        if form_sum > 1e-9:
            pct_ss, pct_re, pct_ang, pct_oth = (
                pct_ss / form_sum,
                pct_re / form_sum,
                pct_ang / form_sum,
                pct_oth / form_sum,
            )
        pct_ns = float(g["no_signal"].mean()) if "no_signal" in g.columns else 0.0
        pct_ix = 1.0 if utype == "intersection" else (float(g["is_intersection"].mean()) if "is_intersection" in g.columns else 0.0)
        pct_n = float(g["is_night"].mean()) if "is_night" in g.columns else 0.0
        pct_r = float(g["is_rain"].mean()) if "is_rain" in g.columns else 0.0
        pct_ps = float(g["poor_sight"].mean()) if "poor_sight" in g.columns else 0.0
        # 地圖用短線段代表路口／路段中心
        d = 0.00018
        wkt = f"LINESTRING ({lon - d} {lat}, {lon + d} {lat})"
        rows.append(
            {
                "segment_id": sid,
                "name": name or sid,
                "unit_type": utype,
                "lat": lat,
                "lon": lon,
                "wkt": wkt,
                "length_m": length_m,
                "y_112": yc.get("112", 0),
                "y_113": yc.get("113", 0),
                "y_114": yc.get("114", 0),
                "y_115": yc.get("115", 0),
                "y_train": y_train,
                "pct_motorcycle": pct_m,
                "pct_pedestrian": pct_p,
                "pct_car": pct_c,
                "pct_sideswipe": pct_ss,
                "pct_rear_end": pct_re,
                "pct_angle": pct_ang,
                "pct_other_crash": pct_oth,
                "pct_no_signal": pct_ns,
                "pct_intersection": pct_ix,
                "pct_night": pct_n,
                "pct_rain": pct_r,
                "pct_poor_sight": pct_ps,
                "near_school": 0,
                "ped_phase": 0,
                "degree_proxy": 3.0,
                "bearing": 0.0,
                "ix_density_per_km": pct_ix,
                "oneway": 0,
                "lanes": 2,
                "speed_median": 50.0,
                "road_class": "一般市區",
                "severity_train": float(g["severity_S"].sum()) if "severity_S" in g.columns else float(y_train),
                "severity_114": float(g.loc[g["roc_year"].astype(str) == "114", "severity_S"].sum())
                if "severity_S" in g.columns
                else float(yc.get("114", 0)),
            }
        )

    feat = pd.DataFrame(rows)
    if feat.empty:
        raise ValueError("叢集後無單元")

    tick(55, "features", f"特徵單元 {len(feat)} 處")
    # 簡易 NB：mu = 全域率 * length；EB 收縮
    tick(70, "model", "擬合 NB／EB…")
    length = np.maximum(feat["length_m"].astype(float).values, 1.0)
    y = feat["y_train"].astype(float).values
    rate = float(y.sum() / length.sum()) if length.sum() else 0.01
    mu = np.maximum(rate * length, 1e-6)
    # 過度離散 phi
    resid = y - mu
    s2 = float(np.var(resid)) if len(resid) > 1 else 1.0
    mu_bar = float(np.mean(mu)) or 1.0
    phi = max(s2 / mu_bar, 1.0)
    w = mu / (mu + phi)
    eb = w * mu + (1.0 - w) * y
    r = eb / length
    feat["mu_nb"] = mu
    feat["eb"] = eb
    feat["r"] = r
    feat["psi"] = eb - mu
    feat["sample_insufficient"] = (feat["y_train"] < 3).astype(int)
    feat["is_intersection_unit"] = (feat["unit_type"] == "intersection").astype(int)

    # Capture vs predict_year if labels exist
    label_col = f"y_{predict_year}"
    if label_col not in feat.columns:
        feat[label_col] = 0
    actual = feat[label_col].astype(float)
    has_label = float(actual.sum()) > 0

    def capture_at(score: pd.Series, pct: float) -> float:
        n = len(score)
        k = max(1, int(math.ceil(pct * n)))
        top = score.nlargest(k).index
        den = float(actual.sum())
        if den <= 0:
            return 0.0
        return float(actual.loc[top].sum()) / den

    hot = feat["y_113"].astype(float) if "y_113" in feat.columns else feat["y_train"].astype(float)
    # 也算 y_114 回測（①② 常用），即使 predict_year=115
    y114 = feat["y_114"].astype(float) if "y_114" in feat.columns else pd.Series(0.0, index=feat.index)

    def capture_vs(score: pd.Series, actual_s: pd.Series, pct: float) -> float:
        den = float(actual_s.sum())
        if den <= 0:
            return 0.0
        k = max(1, int(math.ceil(pct * len(score))))
        return float(actual_s.loc[score.nlargest(k).index].sum()) / den

    capture = {
        "phi": phi,
        "phi_train_only": phi,
        "model_used": "nb+eb",
        "train_years": train_years,
        "train_years_fit": train_years_fit,
        "train_leak_holdout": train_leak_holdout,
        "predict_year": predict_year,
        "label_available": has_label,
        "Capture_model_10pct": capture_at(feat["r"], 0.10) if has_label else capture_vs(feat["r"], y114, 0.10),
        "Capture_model_20pct": capture_at(feat["r"], 0.20) if has_label else capture_vs(feat["r"], y114, 0.20),
        "Capture_model_30pct": capture_at(feat["r"], 0.30) if has_label else capture_vs(feat["r"], y114, 0.30),
        "Capture_hotspot113_10pct": capture_at(hot, 0.10) if has_label else capture_vs(hot, y114, 0.10),
        "Capture_random_10pct_mean": 0.10,
        "length_coverage_model_10pct": 0.10,
        "disclaimer": (
            f"訓練年（UI）{','.join(train_years)}；實際擬合 {','.join(train_years_fit)}；預測年 {predict_year}。"
            + (
                f" 已從 y_train／EB 剔除答案年 holdout：{','.join(train_leak_holdout)}，避免 Capture 洩漏。"
                if train_leak_holdout
                else ""
            )
            + ("已有答案年可算 Capture。" if has_label else "預測年尚無標籤時，Capture 暫以 114 對照（若有）。")
            + " CMF 僅排序參考。"
        ),
    }

    tick(85, "rank", "排序／CMF／預算卡片…")
    feat = feat.sort_values("r", ascending=False).reset_index(drop=True)
    n = len(feat)
    k10 = max(1, int(math.ceil(0.1 * n)))
    top10 = set(feat.nlargest(k10, "r")["segment_id"])
    hot10 = set(feat.nlargest(k10, "y_113" if "y_113" in feat.columns else "y_train")["segment_id"])
    feat["in_model_top10"] = feat["segment_id"].isin(top10)
    feat["in_hot_top10"] = feat["segment_id"].isin(hot10)
    feat["pct_above_city"] = ((feat["r"] / max(float(feat["r"].mean()), 1e-9)) - 1.0) * 100.0

    def _crash_form_clause(row) -> str:
        ss = float(row.get("pct_sideswipe") or 0)
        re_ = float(row.get("pct_rear_end") or 0)
        ang = float(row.get("pct_angle") or 0)
        oth = float(row.get("pct_other_crash") or 0)
        parts = [("擦撞", ss), ("追撞", re_), ("交叉／側撞", ang), ("其他", oth)]
        parts = [(n, p) for n, p in parts if p >= 0.05]
        if not parts:
            return ""
        top_n, top_p = max(parts, key=lambda x: x[1])
        detail = "、".join(f"{n}約 {int(round(p * 100))}%" for n, p in sorted(parts, key=lambda x: -x[1])[:3])
        return f"{top_n}較多（{detail}）"

    def _reasons(row):
        items = []
        mapping = [
            ("機車相關", "pct_motorcycle"),
            ("行人相關", "pct_pedestrian"),
            ("夜間", "pct_night"),
            ("無號誌", "pct_no_signal"),
            ("路口衝突", "pct_intersection"),
            ("視距", "pct_poor_sight"),
        ]
        form = _crash_form_clause(row)
        attached = False
        for lab, col in mapping:
            pct = int(100 * float(row.get(col) or 0))
            if pct >= 15:
                item = {"label": lab, "pct": pct}
                if form and not attached and lab in {"機車相關", "路口衝突"}:
                    item["form"] = form
                    attached = True
                items.append(item)
        if form and not any(x.get("form") for x in items):
            top = max(
                [
                    ("擦撞", float(row.get("pct_sideswipe") or 0)),
                    ("追撞", float(row.get("pct_rear_end") or 0)),
                    ("交叉／側撞", float(row.get("pct_angle") or 0)),
                    ("其他", float(row.get("pct_other_crash") or 0)),
                ],
                key=lambda x: x[1],
            )
            items.append({"label": f"碰撞型態・{top[0]}較多", "pct": int(round(top[1] * 100)), "form": form})
        return items[:5] or [{"label": "綜合風險", "pct": 50}]

    def _reasons_text(xs):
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

    feat["reasons"] = feat.apply(_reasons, axis=1)
    feat["reasons_text"] = feat["reasons"].map(_reasons_text)

    # CMF（對齊 notebooks/05_cmf_budget.py 簡化版）— ①預算／②車流必要
    CMF = {
        "ped": {"cmf": 0.63, "cost": 20, "cost_level": "低", "label": "行人停讓線／行人時相", "col": "pct_pedestrian"},
        "signal": {"cmf": 0.78, "cost": 300, "cost_level": "高", "label": "新設號誌（紅綠燈）／停讓", "col": "pct_intersection"},
        "light": {"cmf": 0.72, "cost": 80, "cost_level": "中", "label": "夜間照明補強", "col": "pct_night"},
        "speed": {"cmf": 0.85, "cost": 20, "cost_level": "低", "label": "速限檢討＋減速標線／設施", "col": "pct_car"},
        "sight": {"cmf": 0.80, "cost": 20, "cost_level": "低", "label": "路口視距淨空", "col": "pct_poor_sight"},
        "moto": {"cmf": 0.75, "cost": 80, "cost_level": "中", "label": "機車待轉區／左轉動線", "col": "pct_motorcycle"},
    }
    PRIORITY = {"signal": 6, "ped": 5, "moto": 4, "light": 3, "sight": 2, "speed": 1}

    def _pick_treatment(row) -> dict:
        y = int(row["y_train"])
        place = str(row.get("name") or row.get("segment_id") or "")
        if y < 3 or int(row.get("sample_insufficient") or 0) == 1:
            return {
                "treatment": "樣本不足／先勘查",
                "treatment_short": "樣本不足／先勘查",
                "action_plan": f"「{place}」訓練期件數偏少，建議先現場勘查。",
                "cmf": None,
                "cost": 0,
                "cost_level": "—",
                "p": 0.0,
                "delta": 0.0,
                "delta_severity": 0.0,
                "mu_after": float(row["eb"]),
                "recommend": False,
            }
        cands = []
        p_ns = float(row.get("pct_no_signal") or 0)
        p_ix = float(row.get("pct_intersection") or 0)
        if p_ns > 0.35 and (p_ix > 0.2 or str(row.get("unit_type")) == "intersection"):
            cands.append(("signal", max(p_ns, p_ix)))
        for key, meta in CMF.items():
            if key == "signal":
                continue
            pv = float(row.get(meta["col"]) or 0)
            thr = 0.2 if key != "sight" else 0.12
            if key == "speed" and float(row.get("speed_median") or 0) < 50:
                continue
            if pv > thr:
                cands.append((key, pv))
        if not cands:
            return {
                "treatment": "條件不符既有工法｜先勘查",
                "treatment_short": "先勘查",
                "action_plan": f"「{place}」風險偏高但型態不符既有工法套件，建議現場勘查。",
                "cmf": None,
                "cost": 0,
                "cost_level": "—",
                "p": 0.0,
                "delta": 0.0,
                "delta_severity": 0.0,
                "mu_after": float(row["eb"]),
                "recommend": False,
            }
        scored = []
        for key, p in cands:
            meta = CMF[key]
            p = min(max(float(p), 0.0), 1.0)
            mu = float(row["eb"])
            mu2 = mu * (1 - p + p * meta["cmf"])
            delta = mu - mu2
            ytr = max(float(row["y_train"]), 1)
            sev_per = float(row.get("severity_train", ytr)) / ytr
            bpc = delta / meta["cost"]
            scored.append(
                {
                    "treatment": f"{meta['label']}｜於「{place}」優先檢討。",
                    "treatment_short": meta["label"],
                    "action_plan": f"於「{place}」採「{meta['label']}」（型態占比約 {p:.0%}）。",
                    "cmf": meta["cmf"],
                    "cost": meta["cost"],
                    "cost_level": meta["cost_level"],
                    "p": p,
                    "delta": delta,
                    "delta_severity": delta * sev_per,
                    "mu_after": mu2,
                    "recommend": True,
                    "rank": PRIORITY.get(key, 0) * 10 + bpc * 1000 + delta,
                }
            )
        scored.sort(key=lambda x: -x["rank"])
        best = scored[0]
        best.pop("rank", None)
        return best

    treats = feat.apply(_pick_treatment, axis=1)
    for col in ("treatment", "treatment_short", "action_plan", "cmf", "cost", "cost_level", "p", "delta", "delta_severity", "mu_after", "recommend"):
        feat[col] = treats.map(lambda d, c=col: d.get(c))
    feat["improve"] = feat.apply(
        lambda r: {
            "short": r["treatment_short"],
            "plan": r["action_plan"],
            "cmf": r["cmf"],
            "cost": int(r["cost"] or 0),
            "cost_level": r["cost_level"],
            "delta": float(r["delta"] or 0),
        },
        axis=1,
    )

    # missed = high label not in model top10
    if has_label:
        candidates = feat[(~feat["in_model_top10"]) & (feat[label_col] > 0)].sort_values(label_col, ascending=False)
        missed_row = candidates.iloc[0] if not candidates.empty else feat.iloc[0]
    elif float(y114.sum()) > 0:
        candidates = feat[(~feat["in_model_top10"]) & (feat["y_114"] > 0)].sort_values("y_114", ascending=False)
        missed_row = candidates.iloc[0] if not candidates.empty else feat.iloc[0]
    else:
        missed_row = feat.iloc[0]
    ranks = feat.reset_index(drop=True)
    ranks["rank_model"] = ranks["r"].rank(ascending=False, method="min").astype(int)
    ranks["rank_hot"] = ranks["y_113"].rank(ascending=False, method="min").astype(int) if "y_113" in ranks.columns else 0
    mr = ranks[ranks["segment_id"] == missed_row["segment_id"]].iloc[0]
    missed_cases = []
    pool = ranks[(~ranks["in_model_top10"]) & (ranks["y_114"] > 0)].nlargest(5, "y_114") if "y_114" in ranks.columns else ranks.head(0)
    if pool.empty:
        pool = ranks.nlargest(3, "r")
    for _, c in pool.iterrows():
        missed_cases.append(
            {
                "segment_id": str(c["segment_id"]),
                "name": str(c["name"]),
                "y_112": int(c.get("y_112") or 0),
                "y_113": int(c.get("y_113") or 0),
                "y_114": int(c.get("y_114") or 0),
                "eb": float(c.get("eb") or 0),
                "pct_motorcycle": float(c.get("pct_motorcycle") or 0),
                "pct_no_signal": float(c.get("pct_no_signal") or 0),
                "rank_model": int(c.get("rank_model") or 0),
                "rank_hot": int(c.get("rank_hot") or 0),
            }
        )
    missed = {
        "segment_id": str(missed_row["segment_id"]),
        "name": str(missed_row["name"]),
        "unit_type": str(missed_row.get("unit_type") or ""),
        "mode": "city_run_miss",
        "y_112": int(missed_row.get("y_112") or 0),
        "y_113": int(missed_row.get("y_113") or 0),
        "y_114": int(missed_row.get("y_114") or 0),
        f"y_{predict_year}": int(missed_row.get(label_col) or 0),
        "pct_motorcycle": float(missed_row.get("pct_motorcycle") or 0),
        "pct_no_signal": float(missed_row.get("pct_no_signal") or 0),
        "rank_model": int(mr.get("rank_model") or 0),
        "rank_hot": int(mr.get("rank_hot") or 0),
        "cases": missed_cases,
        "story": (
            f"「{missed_row['name']}」為 {city_label}"
            + (f"／{district}" if district else "")
            + f" 漏網示意：模型前 10% 未涵蓋，但答案年／對照年仍有事故。"
            f" 114 約 {int(missed_row.get('y_114') or 0)} 件。"
        ),
    }

    # write artifacts
    tick(92, "write", "寫入專案 pack（含 CMF／預算）…")
    segs = feat[["segment_id", "name", "unit_type", "wkt", "length_m", "lat", "lon"]].copy()
    segs["unit_id"] = segs["segment_id"]
    segs.to_parquet(feat_dir / "segments.parquet", index=False)

    feat_cols = [
        "segment_id",
        "y_112",
        "y_113",
        "y_114",
        "y_115",
        "y_train",
        "unit_type",
        "road_class",
        "degree_proxy",
        "bearing",
        "pct_rain",
        "pct_car",
        "pct_intersection",
        "pct_motorcycle",
        "pct_pedestrian",
        "pct_sideswipe",
        "pct_rear_end",
        "pct_angle",
        "pct_other_crash",
        "pct_night",
        "pct_no_signal",
        "pct_poor_sight",
        "ped_phase",
        "severity_train",
        "severity_114",
        "ix_density_per_km",
        "lanes",
        "oneway",
        "speed_median",
        "length_m",
        "near_school",
    ]
    feat[feat_cols].to_parquet(feat_dir / "segment_features.parquet", index=False)

    card_cols = [
        "segment_id",
        "name",
        "unit_type",
        "eb",
        "mu_nb",
        "r",
        "psi",
        "y_train",
        "y_112",
        "y_113",
        "y_114",
        "sample_insufficient",
        "in_model_top10",
        "in_hot_top10",
        "recommend",
        "pct_above_city",
        "reasons",
        "reasons_text",
        "pct_sideswipe",
        "pct_rear_end",
        "pct_angle",
        "pct_other_crash",
        "treatment",
        "treatment_short",
        "action_plan",
        "cmf",
        "p",
        "cost",
        "cost_level",
        "delta",
        "delta_severity",
        "mu_after",
        "length_m",
        "improve",
        "road_class",
    ]
    cards = feat[[c for c in card_cols if c in feat.columns]].copy()
    cards["reasons"] = cards["reasons"].map(lambda x: x if isinstance(x, list) else [])
    cards["improve"] = cards["improve"].map(lambda x: x if isinstance(x, dict) else {})
    cards.to_json(risk_dir / "segment_cards.json", orient="records", force_ascii=False)

    (risk_dir / "capture.json").write_text(json.dumps(capture, ensure_ascii=False, indent=2), encoding="utf-8")
    (risk_dir / "missed_case.json").write_text(json.dumps(missed, ensure_ascii=False, indent=2), encoding="utf-8")
    # 預算清單：依 cost>0 且 recommend 的高效益案
    budget_pool = feat[(feat["recommend"] == True) & (feat["cost"].fillna(0).astype(float) > 0)].copy()
    if budget_pool.empty:
        budget_pool = feat[feat["cost"].fillna(0).astype(float) > 0].copy()
    budget_pool = budget_pool.assign(bpc=budget_pool["delta"] / budget_pool["cost"].clip(lower=1)).nlargest(40, "bpc")
    budgets = {
        "1000": {
            "segment_ids": list(budget_pool["segment_id"].head(20)),
            "items": [
                {
                    "segment_id": str(r.segment_id),
                    "name": str(r.name),
                    "cost": int(r.cost),
                    "delta": float(r.delta),
                    "treatment_short": str(r.treatment_short),
                }
                for r in budget_pool.head(20).itertuples()
            ],
        }
    }
    (risk_dir / "budget_lists.json").write_text(json.dumps(budgets, ensure_ascii=False, indent=2), encoding="utf-8")
    versions = {
        "pipeline": "pipeline/city_run.py",
        "city_id": city_id,
        "city_label": city_label,
        "district": district,
        "train_years": train_years,
        "predict_year": predict_year,
        "source": source,
        "snap_method": snap_method,
        "n_cases": int(len(cases)),
        "n_units": int(n),
        "n_recommend": int(feat["recommend"].fillna(False).astype(bool).sum()),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    (risk_dir / "run_versions.json").write_text(json.dumps(versions, ensure_ascii=False, indent=2), encoding="utf-8")
    n_ix = int((feat["unit_type"] == "intersection").sum())
    (feat_dir / "snap_meta.json").write_text(
        json.dumps(
            {
                "method": snap_method,
                "city_id": city_id,
                "district": district or "",
                "n_units": int(n),
                "n_intersections": n_ix,
                "n_segments": int(n - n_ix),
                "snap_rate": 1.0 if snap_method == "osm_intersection" else 0.0,
                "note": "OSM 交叉口優先吸附；失敗才用網格。",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (risk_dir / "sensitivity.json").write_text(
        json.dumps({"phi": phi, "phi_train_only": phi}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # center/bounds for project
    center = [float(feat["lat"].mean()), float(feat["lon"].mean())]
    bounds = [
        [float(feat["lat"].min()) - 0.01, float(feat["lon"].min()) - 0.01],
        [float(feat["lat"].max()) + 0.01, float(feat["lon"].max()) + 0.01],
    ]

    man = read_manifest(project_id)
    man.update(
        {
            "status": "ready",
            "type": "city_run",
            "city_id": city_id,
            "district": district,
            "train_years": train_years,
            "predict_year": predict_year,
            "center": center,
            "bounds": bounds,
            "focus_label": (f"{city_label}／{district}（專案計算）" if district else f"{city_label}（專案計算）"),
            "note": f"完成：{n} 單元｜來源 {source}",
        }
    )
    write_manifest(project_id, man)
    tick(100, "done", "計算完成，可切換此專案使用")
    assert pack_ready(project_id)
    return {"ok": True, "project_id": project_id, "n_units": n, "versions": versions, "capture": capture}
