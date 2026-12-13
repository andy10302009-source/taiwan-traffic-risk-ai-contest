"""α1：讀警政 110–114 資料（110、111 直接讀 ZIP），篩臺南、去重、座標 QC、鎖定行政區（可重跑）。"""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "raw"
YEARS = ("110", "111", "112", "113", "114")
CLEAN = ROOT / "clean"
DOCS = ROOT / "docs"
CLEAN.mkdir(exist_ok=True)
DOCS.mkdir(exist_ok=True)

DISTRICTS = [
    "中西區", "東區", "南區", "北區", "安平區", "安南區", "永康區", "歸仁區",
    "新化區", "左鎮區", "玉井區", "楠西區", "南化區", "仁德區", "關廟區", "龍崎區",
    "官田區", "麻豆區", "佳里區", "西港區", "七股區", "將軍區", "學甲區", "北門區",
    "新營區", "後壁區", "白河區", "東山區", "六甲區", "下營區", "柳營區", "鹽水區",
    "善化區", "大內區", "山上區", "新市區", "安定區",
]

# 臺南市大致陸域 bbox（粗檢；海上／縣外會被標記）
TAINAN_LON = (120.02, 120.55)
TAINAN_LAT = (22.88, 23.45)


def read_csv(path: Path) -> pd.DataFrame:
    for enc in ("utf-8-sig", "utf-8", "cp950", "big5"):
        try:
            return pd.read_csv(path, encoding=enc, low_memory=False)
        except Exception:
            continue
    raise RuntimeError(path)


def parse_casualties(s: object) -> tuple[int, int]:
    text = str(s) if pd.notna(s) else ""
    d = re.search(r"死亡\s*(\d+)", text)
    i = re.search(r"受傷\s*(\d+)", text)
    return int(d.group(1) if d else 0), int(i.group(1) if i else 0)


def district_from_place(place: object) -> str:
    s = str(place)
    for d in DISTRICTS:
        if d in s:
            return d
    m = re.search(r"臺南市([\u4e00-\u9fff]{1,3}區)", s)
    return m.group(1) if m else "其他"


def load_year(year: str) -> pd.DataFrame:
    folder = RAW / f"npa_{year}"
    frames = []
    if not folder.exists():
        with zipfile.ZipFile(RAW / f"npa_{year}_casualty.zip") as z:
            for name in sorted(n for n in z.namelist() if "交通事故資料" in n):
                df = pd.read_csv(z.open(name), encoding="utf-8-sig", low_memory=False)
                df = df[df["發生地點"].astype(str).str.contains("臺南|台南", na=False)].copy()
                df["發生地點"] = df["發生地點"].str.replace("台南", "臺南", regex=False)
                df["source_file"], df["a_class"] = name, "A1" if "A1" in name else "A2"
                frames.append(df)
        return pd.concat(frames, ignore_index=True).assign(roc_year=year)
    for csv in sorted(folder.glob("*.csv")):
        if csv.name in {"file.csv", "manifest.csv", "schema-file.csv"}:
            continue
        if "A1" not in csv.name and "A2" not in csv.name:
            continue
        df = read_csv(csv)
        df["source_file"] = csv.name
        df["a_class"] = "A1" if "A1" in csv.name else "A2"
        frames.append(df)
    out = pd.concat(frames, ignore_index=True)
    out["roc_year"] = year
    return out


def flag_coords(df: pd.DataFrame) -> pd.DataFrame:
    lon = df["lon"]
    lat = df["lat"]
    df["flag_missing_coord"] = lon.isna() | lat.isna()
    df["flag_lat_zero"] = (lat == 0) | (lon == 0)
    df["flag_outside_tainan"] = ~(
        lon.between(*TAINAN_LON) & lat.between(*TAINAN_LAT)
    ) & ~df["flag_missing_coord"]
    # 粗略：明顯海上（安平西側過遠且緯度近海岸但經度過小）已含 outside
    df["flag_ocean_suspect"] = df["flag_outside_tainan"] & lon.between(119.5, 120.05)
    df["coord_ok"] = ~(
        df["flag_missing_coord"] | df["flag_lat_zero"] | df["flag_outside_tainan"]
    )
    return df


def main() -> None:
    parts = []
    for y in YEARS:
        print(f"loading {y}...")
        parts.append(load_year(y))
    raw = pd.concat(parts, ignore_index=True)
    n_raw_all = len(raw)
    print(f"raw rows (all files): {n_raw_all:,}")

    place = "發生地點"
    raw = raw[raw[place].astype(str).str.contains("臺南", na=False)].copy()
    n_tainan_raw = len(raw)
    print(f"tainan raw rows: {n_tainan_raw:,}")

    raw["death"], raw["injure"] = zip(*raw["死亡受傷人數"].map(parse_casualties))
    raw["lon"] = pd.to_numeric(raw["經度"], errors="coerce")
    raw["lat"] = pd.to_numeric(raw["緯度"], errors="coerce")
    raw["district"] = raw[place].map(district_from_place)
    raw = flag_coords(raw)

    # 去重鍵（可重現）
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

    def agg_case(g: pd.DataFrame) -> pd.Series:
        n = len(g)
        veh = g["當事者區分-類別-大類別名稱-車種"].astype(str)
        cause = g["肇因研判子類別名稱-主要"].astype(str)
        typ = g["事故類型及型態子類別名稱"].astype(str)
        a1 = int((g["a_class"] == "A1").any())
        return pd.Series(
            {
                "roc_year": g["roc_year"].iloc[0],
                "發生日期": g["發生日期"].iloc[0],
                "發生時間": g["發生時間"].iloc[0],
                "事故類別名稱": g["事故類別名稱"].iloc[0],
                "is_a1": a1,
                "發生地點": g[place].iloc[0],
                "district": g["district"].iloc[0],
                "lon": g["lon"].iloc[0],
                "lat": g["lat"].iloc[0],
                "death": int(g["death"].max()),
                "injure": int(g["injure"].max()),
                # 嚴重度加權（附錄用）：受傷 + 10*死亡（若有 24h/30日欄位可再細分）
                "severity_S": float(g["injure"].max() + 10 * g["death"].max()),
                "n_parties": n,
                "天候名稱": g["天候名稱"].iloc[0],
                "光線名稱": g["光線名稱"].iloc[0],
                "速限": pd.to_numeric(g["速限-第1當事者"], errors="coerce").median(),
                "道路型態大類別名稱": g["道路型態大類別名稱"].iloc[0],
                "事故位置大類別名稱": g["事故位置大類別名稱"].iloc[0],
                "號誌種類": g["號誌-號誌種類名稱"].iloc[0],
                "視距": g["道路障礙-視距名稱"].iloc[0],
                "事故型態": g["事故類型及型態大類別名稱"].mode(dropna=True).iloc[0]
                if g["事故類型及型態大類別名稱"].notna().any()
                else "",
                "事故型態子類": typ.mode(dropna=True).iloc[0] if typ.notna().any() else "",
                "肇因主要": cause.mode(dropna=True).iloc[0] if cause.notna().any() else "",
                "pct_motorcycle": float((veh.str.contains("機車", na=False)).mean()),
                # 行人：車種「行人」少見；改以事故大類「人與*」＋肇因含行人／穿越道路
                "pct_pedestrian": float(
                    (
                        veh.str.contains("行人", na=False)
                        | g["事故類型及型態大類別名稱"].astype(str).str.contains("人與", na=False)
                        | cause.str.contains("行人", na=False)
                        | typ.str.contains("穿越道路", na=False)
                    ).mean()
                ),
                "pct_car": float(
                    (veh.str.contains("小客車|大客車|貨車|汽車", na=False, regex=True)).mean()
                ),
                "no_signal": int(str(g["號誌-號誌種類名稱"].iloc[0]).find("無號誌") >= 0),
                "is_intersection": int(
                    "交叉" in str(g["道路型態大類別名稱"].iloc[0])
                    or "交叉" in str(g["事故位置大類別名稱"].iloc[0])
                    or "路口" in str(g["事故位置大類別名稱"].iloc[0])
                ),
                "is_night": int("夜" in str(g["光線名稱"].iloc[0]) or "昏暗" in str(g["光線名稱"].iloc[0])),
                "is_rain": int("雨" in str(g["天候名稱"].iloc[0])),
                # 視距欄位實值多為「良好／建築物／路上停放車輛／彎道…」，少見「不良」字樣
                "poor_sight": int(
                    (
                        lambda v: bool(v)
                        and v not in {"良好", "nan", "None", ""}
                        and ("不良" in v or "障礙" in v or v in {
                            "建築物", "路上停放車輛", "彎道", "坡道", "樹木、農作物", "其他",
                        })
                    )(str(g["道路障礙-視距名稱"].iloc[0]).strip())
                ),
                "flag_missing_coord": bool(g["flag_missing_coord"].iloc[0]),
                "flag_lat_zero": bool(g["flag_lat_zero"].iloc[0]),
                "flag_outside_tainan": bool(g["flag_outside_tainan"].iloc[0]),
                "flag_ocean_suspect": bool(g["flag_ocean_suspect"].iloc[0]),
                "coord_ok": bool(g["coord_ok"].iloc[0]),
            }
        )

    print("deduplicating (reproducible groupby dt_key)...")
    cases = raw.groupby("dt_key", sort=False).apply(agg_case, include_groups=False).reset_index()
    n_dedup = len(cases)
    cases["has_coord"] = cases["lon"].notna() & cases["lat"].notna()
    cases["usable_coord"] = cases["coord_ok"]

    # 去重後仍重複的座標群（小數五位）：同一點多案
    coord_key = cases["lon"].round(5).astype(str) + "_" + cases["lat"].round(5).astype(str)
    cases["coord5"] = coord_key
    cluster_sizes = cases.loc[cases["usable_coord"]].groupby("coord5").size()
    multi = cluster_sizes[cluster_sizes >= 2]
    cluster_report = {
        "n_coord_clusters": int(cluster_sizes.shape[0]),
        "n_multi_case_clusters": int(len(multi)),
        "max_cases_same_coord5": int(multi.max()) if len(multi) else 1,
        "pct_cases_in_multi_clusters": float(
            cases.loc[cases["usable_coord"], "coord5"].isin(multi.index).mean()
        )
        if cases["usable_coord"].any()
        else 0.0,
    }

    out_path = CLEAN / "cases_tainan.parquet"
    cases.to_parquet(out_path, index=False)
    print(f"wrote {out_path} rows={n_dedup:,}")

    miss = 1 - cases["usable_coord"].mean()
    by_year = cases.groupby("roc_year").size().to_dict()
    a1_n = int(cases["is_a1"].sum())
    a2_n = int((cases["is_a1"] == 0).sum())
    train = cases[cases["roc_year"].isin(["110", "111", "112", "113"])]
    dist_counts = train.groupby("district").size().sort_values(ascending=False)
    locked = dist_counts.index[0]
    if locked == "其他" and len(dist_counts) > 1:
        locked = dist_counts.index[1]

    qc_counts = {
        "flag_missing_coord": int(cases["flag_missing_coord"].sum()),
        "flag_lat_zero": int(cases["flag_lat_zero"].sum()),
        "flag_outside_tainan": int(cases["flag_outside_tainan"].sum()),
        "flag_ocean_suspect": int(cases["flag_ocean_suspect"].sum()),
    }

    meta = {
        "n_raw_all_files": n_raw_all,
        "n_tainan_raw_rows": n_tainan_raw,
        "n_dedup_cases": n_dedup,
        "dedup_rule": "發生日期+發生時間+事故類別+lon5+lat5",
        "qc": qc_counts,
        "coord_clusters": cluster_report,
        "a1_cases": a1_n,
        "a2_cases": a2_n,
        "locked_district": locked,
        "script": "notebooks/01_dedup_tainan.py",
    }
    (CLEAN / "dedup_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    quality = [
        "# 資料品質報告（去重後）",
        "",
        "## 去重前後件數（評審品質證據）",
        "",
        f"- 原始檔列數（A1/A2 合併；110、111 年只計臺南列）：**{n_raw_all:,}**",
        f"- 篩「發生地點含臺南」後：**{n_tainan_raw:,}** 列",
        f"- 去重後案件數：**{n_dedup:,}** 案",
        f"- 去重規則（可重跑腳本 `notebooks/01_dedup_tainan.py`）：日期＋時間＋事故類別＋經緯度小數五位",
        "",
        f"- 缺／異常座標比例：{miss:.1%}",
        f"- 可用座標案件：{int(cases['usable_coord'].sum()):,}",
        f"- A1（含死亡檔）案：{a1_n:,}｜A2 案：{a2_n:,}（主指標用傷亡件數；A1 嚴重度另見附錄）",
        "",
        "## 座標品質標記",
        "",
        "| 標記 | 件數 |",
        "| --- | ---: |",
    ]
    for k, v in qc_counts.items():
        quality.append(f"| {k} | {v:,} |")

    quality += [
        "",
        "## 去重後仍重複的座標群（lon5/lat5）",
        "",
        f"- 座標群數：{cluster_report['n_coord_clusters']:,}",
        f"- ≥2 案同座標群：{cluster_report['n_multi_case_clusters']:,}",
        f"- 同群最多案件：{cluster_report['max_cases_same_coord5']}",
        f"- 落在多案群的案件占比：{cluster_report['pct_cases_in_multi_clusters']:.1%}",
        "",
        "說明：同一路口若座標微差超過小數五位，仍可能被切成不同鍵；後續以「路口單元」吸附降低拆段風險。",
        "",
        "## 各年案件數",
        "",
        "| 年度 | 案件數 |",
        "| --- | ---: |",
    ]
    for y in YEARS:
        quality.append(f"| {y} | {by_year.get(y, 0):,} |")

    quality += [
        "",
        "## 110–113 去重後行政區排名（前 10）",
        "",
        "| 排名 | 行政區 | 案件數 |",
        "| ---: | --- | ---: |",
    ]
    for i, (d, n) in enumerate(dist_counts.head(10).items(), 1):
        quality.append(f"| {i} | {d} | {n:,} |")

    quality += [
        "",
        f"## 鎖定行政區：**{locked}**",
        "",
        "依 110–113 去重後案件數最高者鎖定。",
        "",
    ]
    (DOCS / "quality_report.md").write_text("\n".join(quality), encoding="utf-8")
    (DOCS / "locked_district.md").write_text(
        f"# 鎖定行政區\n\n**{locked}**\n\n去重後 110–113 案件數：{int(dist_counts.loc[locked]):,}\n",
        encoding="utf-8",
    )
    print(f"locked district: {locked}")
    print("done α1")


if __name__ == "__main__":
    main()
