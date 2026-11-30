"""補輸出 segments.geojson（計畫 gpkg 備案）＋永康學校 150m 旗標離線更新。"""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import pandas as pd
from shapely import wkt
from shapely.geometry import Point

ROOT = Path(__file__).resolve().parents[1]
FEAT = ROOT / "features"
CRS_TM2 = "EPSG:3826"

# 永康主要學校（公開座標，粗精度足夠 150m 旗標）
YONGKANG_SCHOOLS = [
    ("國立成功大學附設高工", 23.0215, 120.2595),
    ("臺南市立永康國民中學", 23.0268, 120.2570),
    ("臺南市永康區大橋國民小學", 23.0298, 120.2355),
    ("臺南市永康區永康國民小學", 23.0275, 120.2548),
    ("臺南市永康區龍潭國民小學", 23.0390, 120.2540),
    ("臺南市永康區崑山國民小學", 23.0055, 120.2490),
    ("崑山科技大學", 23.0008, 120.2495),
    ("南臺科技大學", 23.0210, 120.2245),
    ("臺南市立大橋國民中學", 23.0335, 120.2320),
    ("臺南市永康區五王國民小學", 23.0165, 120.2460),
]


def main():
    segs = pd.read_parquet(FEAT / "segments.parquet")
    gdf = gpd.GeoDataFrame(segs.drop(columns=["wkt"]), geometry=segs["wkt"].map(wkt.loads), crs="EPSG:4326")
    geojson_path = FEAT / "segments.geojson"
    gdf.to_file(geojson_path, driver="GeoJSON")
    print("wrote", geojson_path, "features", len(gdf))

    # 學校 150m
    schools = gpd.GeoDataFrame(
        {"name": [n for n, _, _ in YONGKANG_SCHOOLS]},
        geometry=[Point(lon, lat) for _, lat, lon in YONGKANG_SCHOOLS],
        crs="EPSG:4326",
    ).to_crs(CRS_TM2)
    segs_tm = gdf.to_crs(CRS_TM2)
    buffered = schools.geometry.buffer(150)
    try:
        buf = buffered.union_all()
    except AttributeError:
        buf = buffered.unary_union
    near = segs_tm.geometry.intersects(buf).astype(int)

    feat_path = FEAT / "segment_features.parquet"
    if feat_path.exists():
        feat = pd.read_parquet(feat_path)
        feat = feat.drop(columns=["near_school"], errors="ignore")
        feat = feat.merge(
            pd.DataFrame({"segment_id": segs_tm["segment_id"].values, "near_school": near.values}),
            on="segment_id",
            how="left",
        )
        feat["near_school"] = feat["near_school"].fillna(0).astype(int)
        feat.to_parquet(feat_path, index=False)
        print("updated near_school =", int(feat["near_school"].sum()), "/", len(feat))

    meta = {
        "segments_geojson": str(geojson_path.relative_to(ROOT)),
        "n_schools": len(YONGKANG_SCHOOLS),
        "buffer_m": 150,
        "near_school_positive": int(near.sum()) if len(near) else 0,
    }
    (FEAT / "school_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
