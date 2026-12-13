"""α2：過濾可通行 highway、切段、路口單元（25m）、事故 30m 吸附與分布報告。"""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.geometry import LineString, Point
from shapely.ops import substring

ROOT = Path(__file__).resolve().parents[1]
CLEAN = ROOT / "clean"
FEAT = ROOT / "features"
DOCS = ROOT / "docs"
FEAT.mkdir(exist_ok=True)

DISTRICT = "永康區"
MAX_SEG_M = 100.0
SNAP_M = 30.0
IX_RADIUS_M = 25.0
CRS_TM2 = "EPSG:3826"

KEEP_HIGHWAY = {
    "motorway",
    "trunk",
    "primary",
    "secondary",
    "tertiary",
    "unclassified",
    "residential",
    "living_street",
    "primary_link",
    "secondary_link",
    "tertiary_link",
    "trunk_link",
    "motorway_link",
}


def norm_highway(val) -> str:
    if isinstance(val, list):
        val = val[0] if val else ""
    return str(val) if pd.notna(val) else ""


def road_class(hw: str) -> str:
    if hw in {"motorway", "motorway_link", "trunk", "trunk_link"}:
        return "快速／聯外"
    if hw in {"primary", "primary_link", "secondary", "secondary_link"}:
        return "主要幹道"
    if hw in {"tertiary", "tertiary_link", "unclassified"}:
        return "次要道路"
    if hw in {"residential", "living_street"}:
        return "巷道／住區"
    return "其他"


def split_line(line: LineString, max_len: float) -> list[LineString]:
    length = line.length
    if length <= max_len * 1.5:
        return [line]
    n = int(np.ceil(length / max_len))
    segs = []
    for i in range(n):
        a = i / n * length
        b = (i + 1) / n * length
        part = substring(line, a, b)
        if part is not None and not part.is_empty and part.length > 1:
            segs.append(part)
    return segs or [line]


def drop_reverse_twins(edges):
    """雙向道路在 OSM 圖裡兩個方向各一條線；幾何相同（方向相反）者只留第一條。"""
    def key(g):
        pts = tuple((round(x, 2), round(y, 2)) for x, y in g.coords)
        return min(pts, pts[::-1])

    return edges[~edges.geometry.map(key).duplicated()]


def build_network():
    import osmnx as ox

    ox.settings.use_cache = True
    ox.settings.log_console = False
    place = f"{DISTRICT}, 臺南市, Taiwan"
    print(f"downloading OSM for {place}...")
    try:
        G = ox.graph_from_place(place, network_type="drive", simplify=True)
    except Exception as exc:
        print(f"place query failed ({exc}), fallback bbox...")
        north, south, east, west = 23.08, 22.98, 120.30, 120.20
        G = ox.graph_from_bbox(bbox=(west, south, east, north), network_type="drive", simplify=True)

    nodes, edges = ox.graph_to_gdfs(G, nodes=True, edges=True)
    edges = edges.to_crs(CRS_TM2)
    nodes = nodes.to_crs(CRS_TM2)
    edges = edges[~edges.geometry.is_empty & edges.geometry.notna()].copy()
    edges = edges[edges.geometry.type.isin(["LineString", "MultiLineString"])].copy()
    edges["highway_norm"] = edges["highway"].map(norm_highway)
    before = len(edges)
    edges = edges[edges["highway_norm"].isin(KEEP_HIGHWAY)].copy()
    print(f"edges highway filter: {before:,} → {len(edges):,}")

    # 交叉口節點：degree >= 3
    if "street_count" in nodes.columns:
        ix_nodes = nodes[nodes["street_count"] >= 3].copy()
    else:
        # 後備：用圖度數
        deg = dict(G.degree())
        ix_nodes = nodes.loc[[i for i, d in deg.items() if d >= 3]].copy()
    ix_nodes = ix_nodes.reset_index(drop=False)
    ix_nodes["ix_id"] = [f"IX{i:05d}" for i in range(len(ix_nodes))]
    print(f"intersection nodes: {len(ix_nodes):,}")

    rows = []
    sid = 0
    for _, row in edges.iterrows():
        geom = row.geometry
        lines = [geom] if geom.geom_type == "LineString" else list(geom.geoms)
        hw = row["highway_norm"]
        name = row.get("name")
        if isinstance(name, list):
            name = name[0] if name else ""
        oneway = row.get("oneway", False)
        if isinstance(oneway, list):
            oneway = oneway[0] if oneway else False
        lanes = row.get("lanes")
        if isinstance(lanes, list):
            lanes = lanes[0] if lanes else None
        try:
            lanes_n = float(str(lanes).split(";")[0]) if pd.notna(lanes) and str(lanes) not in {"", "nan"} else np.nan
        except Exception:
            lanes_n = np.nan
        for line in lines:
            if line.length < 5:
                continue
            for part in split_line(line, MAX_SEG_M):
                rows.append(
                    {
                        "unit_id": f"S{sid:06d}",
                        "segment_id": f"S{sid:06d}",
                        "unit_type": "segment",
                        "name": name if pd.notna(name) else "",
                        "highway": hw,
                        "road_class": road_class(hw),
                        "oneway": int(bool(oneway)),
                        "lanes": lanes_n,
                        "length_m": float(part.length),
                        "geometry": part,
                    }
                )
                sid += 1

    segs = gpd.GeoDataFrame(rows, geometry="geometry", crs=CRS_TM2)
    before = len(segs)
    segs = drop_reverse_twins(segs).reset_index(drop=True)  # 編號沿用，保留的路段 ID 不變
    print(f"雙向道路去重: {before:,} → {len(segs):,}")

    # 路口單元：節點緩衝區（以點代表，吸附用）
    ix_rows = []
    for _, n in ix_nodes.iterrows():
        ix_rows.append(
            {
                "unit_id": n["ix_id"],
                "segment_id": n["ix_id"],  # 兼容舊欄位名
                "unit_type": "intersection",
                "name": f"路口_{n['ix_id']}",
                "highway": "intersection",
                "road_class": "交叉口",
                "oneway": 0,
                "lanes": np.nan,
                "length_m": float(IX_RADIUS_M * 2),  # exposure 代理：直徑
                "geometry": n.geometry.buffer(IX_RADIUS_M),
            }
        )
    ixs = gpd.GeoDataFrame(ix_rows, geometry="geometry", crs=CRS_TM2)

    # 路段路口密度：每公里附近交叉口數
    ix_pts = ix_nodes.copy()
    ix_pts["geometry"] = ix_pts.geometry
    dens = []
    sindex = ix_pts.sindex
    for geom in segs.geometry:
        # 線緩衝 30m 內交叉口
        cand = list(sindex.intersection(geom.buffer(30).bounds))
        n_ix = 0
        if cand:
            near = ix_pts.iloc[cand]
            n_ix = int(near.intersects(geom.buffer(30)).sum())
        dens.append(n_ix / max(geom.length / 1000.0, 1e-6))
    segs["ix_density_per_km"] = dens
    ixs["ix_density_per_km"] = np.nan

    units = pd.concat([ixs, segs], ignore_index=True)
    units = gpd.GeoDataFrame(units, geometry="geometry", crs=CRS_TM2)
    print(f"units: intersections={len(ixs):,} segments={len(segs):,} total={len(units):,}")
    return units, segs, ixs


def snap_cases(cases: pd.DataFrame, ixs: gpd.GeoDataFrame, segs: gpd.GeoDataFrame) -> pd.DataFrame:
    """先歸路口 25m，其餘再吸附路段 30m。"""
    sub = cases[cases["district"] == DISTRICT].copy()
    sub = sub[sub["usable_coord"]].copy()
    print(f"Yongkang cases with coords: {len(sub):,}")
    g_cases = gpd.GeoDataFrame(
        sub,
        geometry=gpd.points_from_xy(sub["lon"], sub["lat"]),
        crs="EPSG:4326",
    ).to_crs(CRS_TM2)

    # 路口：點對點距離（用 centroid）
    ix_cent = ixs.copy()
    ix_cent["geometry"] = ixs.geometry.centroid
    j_ix = gpd.sjoin_nearest(
        g_cases,
        ix_cent[["unit_id", "segment_id", "unit_type", "name", "geometry"]],
        how="left",
        max_distance=IX_RADIUS_M,
        distance_col="ix_dist_m",
    )
    j_ix = j_ix.sort_values("ix_dist_m").drop_duplicates(subset=["dt_key"], keep="first")

    assigned_ix = j_ix[j_ix["unit_id"].notna()].copy()
    assigned_ix["snapped"] = True
    assigned_ix["snap_dist_m"] = assigned_ix["ix_dist_m"]
    assigned_ix["snap_target"] = "intersection"

    remain_keys = set(g_cases["dt_key"]) - set(assigned_ix["dt_key"])
    remain = g_cases[g_cases["dt_key"].isin(remain_keys)].copy()

    j_seg = gpd.sjoin_nearest(
        remain,
        segs[["unit_id", "segment_id", "unit_type", "name", "geometry"]],
        how="left",
        max_distance=SNAP_M,
        distance_col="snap_dist_m",
    )
    j_seg = j_seg.sort_values("snap_dist_m").drop_duplicates(subset=["dt_key"], keep="first")
    j_seg["snapped"] = j_seg["unit_id"].notna()
    j_seg["snap_target"] = np.where(j_seg["snapped"], "segment", "none")

    # 合併
    cols_extra = ["unit_id", "segment_id", "unit_type", "name", "snapped", "snap_dist_m", "snap_target"]
    # name 可能衝突
    for frame in (assigned_ix, j_seg):
        if "name_right" in frame.columns:
            frame["name"] = frame["name_right"]
        elif "name" not in frame.columns and "name_left" in frame.columns:
            pass

    out = pd.concat([assigned_ix, j_seg], ignore_index=True)
    # 未出現在 remain 也未 ix 的？理論上應覆蓋全部
    rate = float(out["snapped"].mean())
    print(f"snap rate (ix+seg): {rate:.1%}  ix={int((out.snap_target=='intersection').sum()):,} seg={int((out.snap_target=='segment').sum()):,}")
    return pd.DataFrame(out.drop(columns="geometry", errors="ignore"))


def main() -> None:
    print((DOCS / "locked_district.md").read_text(encoding="utf-8"))
    cases = pd.read_parquet(CLEAN / "cases_tainan.parquet")
    units, segs, ixs = build_network()

    units_wgs = units.to_crs("EPSG:4326")
    save = units_wgs.copy()
    save["wkt"] = save.geometry.to_wkt()
    # 多邊形路口也存 wkt；舊下游用 segment_id
    save.drop(columns="geometry").to_parquet(FEAT / "segments.parquet", index=False)
    try:
        units_wgs.to_file(FEAT / "segments.geojson", driver="GeoJSON")
    except Exception:
        (FEAT / "segments.geojson").write_text(units_wgs.to_json(), encoding="utf-8")
    print(f"wrote {FEAT / 'segments.parquet'}")

    snapped = snap_cases(cases, ixs, segs)
    snapped.to_parquet(CLEAN / "cases_snapped.parquet", index=False)

    # 吸附分布報告
    n = len(snapped)
    n_snap = int(snapped["snapped"].sum())
    n_uns = n - n_snap
    # 同一單元被吸附件數分布
    dist = (
        snapped.loc[snapped["snapped"]]
        .groupby("unit_id")
        .size()
        .describe()
        .to_dict()
        if n_snap
        else {}
    )
    top_units = (
        snapped.loc[snapped["snapped"]]
        .groupby(["unit_id", "unit_type", "snap_target"])
        .size()
        .sort_values(ascending=False)
        .head(15)
    )
    top_list = [
        {"unit_id": i[0], "unit_type": i[1], "snap_target": i[2], "n": int(v)}
        for i, v in top_units.items()
    ]

    meta = {
        "district": DISTRICT,
        "n_units": int(len(units)),
        "n_intersections": int(len(ixs)),
        "n_segments": int(len(segs)),
        "n_cases": n,
        "n_snapped": n_snap,
        "n_unsnapped_within_or_beyond_30m": n_uns,
        "snap_rate": float(n_snap / n) if n else 0.0,
        "snap_m_segment": SNAP_M,
        "ix_radius_m": IX_RADIUS_M,
        "keep_highway": sorted(KEEP_HIGHWAY),
        "per_unit_case_count_describe": {k: float(v) for k, v in dist.items()},
        "top_units_by_cases": top_list,
        "note": "先路口25m，其餘路段30m；未吸附件數含超出距離者。",
    }
    (FEAT / "snap_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    report = [
        "# 吸附與路網品質報告",
        "",
        f"- 行政區：{DISTRICT}",
        f"- highway 過濾後單元：路口 {len(ixs):,}＋路段 {len(segs):,}",
        f"- 定位成功率：{meta['snap_rate']:.1%}（{n_snap:,}/{n:,}）",
        f"- **30m／路口半徑內未吸附件數：{n_uns:,}**",
        f"- 歸路口：{int((snapped.snap_target=='intersection').sum()):,}｜歸路段：{int((snapped.snap_target=='segment').sum()):,}",
        "",
        "## 同一單元被吸附件數分布",
        "",
        "```json",
        json.dumps(meta["per_unit_case_count_describe"], ensure_ascii=False, indent=2),
        "```",
        "",
        "## 件數最多的單元（前 15）",
        "",
        "| unit_id | 類型 | 件數 |",
        "| --- | --- | ---: |",
    ]
    for t in top_list:
        report.append(f"| {t['unit_id']} | {t['unit_type']} | {t['n']} |")
    (DOCS / "snap_report.md").write_text("\n".join(report), encoding="utf-8")
    print(meta)
    print("done α2")


if __name__ == "__main__":
    main()
