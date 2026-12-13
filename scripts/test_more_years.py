"""加入 110、111 年事故是否能提高 Capture：以 113 年挑做法，選定後才用 114 年驗證一次。

單元、行政區邊界與吸附規則都沿用 scripts/backtest_cities.py（雙向道路只算一次、同分取期望值）。
用法：.venv\\Scripts\\python.exe scripts\\test_more_years.py --old-zips 110.zip 111.zip --raw-cache X --counts-cache Y [--final 方案]
"""

from __future__ import annotations

import argparse
import sys
import zipfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backtest_cities as bt  # noqa: E402

YEARS = ("110", "111", "112", "113", "114")
COLS = ["發生日期", "發生時間", "事故類別名稱", "發生地點", "經度", "緯度"]


def read_zip(path: str, year: str) -> pd.DataFrame:
    parts = []
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if "交通事故資料" in n and ("A1" in n or "A2" in n)]
        assert len(names) == 13, f"{path} 應有 13 個檔案，實際 {len(names)}"
        for n in names:
            d = pd.read_csv(z.open(n), encoding="utf-8-sig", usecols=COLS, dtype=str)
            parts.append(d.dropna(subset=["發生地點"]).drop_duplicates(["發生日期", "發生時間", "事故類別名稱", "經度", "緯度"]))
    return pd.concat(parts, ignore_index=True).assign(roc_year=year)


def unit_counts(zips: list[str], raw_cache: str, cache: str) -> pd.DataFrame:
    if Path(cache).exists():
        return pd.read_parquet(cache)
    raw = pd.concat([read_zip(zips[0], "110"), read_zip(zips[1], "111"),
                     pd.read_parquet(raw_cache, columns=[*COLS, "roc_year"])], ignore_index=True)
    raw["lon"], raw["lat"] = (pd.to_numeric(raw[c], errors="coerce") for c in ("經度", "緯度"))
    raw["lon5"], raw["lat5"] = raw.lon.round(5), raw.lat.round(5)
    raw = raw.drop_duplicates(["發生日期", "發生時間", "事故類別名稱", "lon5", "lat5"])
    raw["place"] = raw["發生地點"].str.replace("台", "臺", regex=False)
    out = []
    for city, dist in bt.PLACES:
        units, area = bt.build_units(f"{dist}, {city}, Taiwan")
        g = bt.snap(raw[raw.place.str.contains(city, na=False)], units, area)
        f = pd.DataFrame(units.drop(columns="geometry")).assign(district=city + dist)
        mid = [p if p.geom_type == "Point" else p.interpolate(0.5, normalized=True) for p in units.geometry]
        f["cx"], f["cy"] = [p.x for p in mid], [p.y for p in mid]
        s = g[g.unit.notna()]
        for y in YEARS:
            f[f"y_{y}"] = s[s.roc_year == y].groupby("unit").size().reindex(f.index, fill_value=0).astype(int)
        print(city + dist, len(f), {y: int(f[f"y_{y}"].sum()) for y in YEARS},
              "吸附", {y: round(float(v), 2) for y, v in g.unit.notna().groupby(g.roc_year).mean().items()}, flush=True)
        out.append(f)
    df = pd.concat(out, ignore_index=True)
    df.to_parquet(cache, index=False)
    return df


def smooth(f: pd.DataFrame, h: np.ndarray, r: float = 100.0) -> np.ndarray:
    """半徑 r 內其他單元的歷史平均（距離線性遞減），不含自己。"""
    out = np.zeros(len(f))
    for ix in f.groupby("district").indices.values():
        t = cKDTree(f[["cx", "cy"]].to_numpy()[ix])
        m = t.sparse_distance_matrix(t, r, output_type="coo_matrix")
        k = m.row != m.col
        w = 1 - m.data[k] / r
        num = np.bincount(m.row[k], w * h[ix][m.col[k]], len(ix))
        den = np.bincount(m.row[k], w, len(ix))
        out[ix] = num / np.maximum(den, 1e-9)
    return out


def schemes(f: pd.DataFrame, target: str) -> dict[str, np.ndarray]:
    """只使用 target 之前的年份。hist 依近到遠排列。"""
    past = [f[f"y_{y}"].to_numpy(float) for y in reversed(YEARS) if y < target]
    L = f.length_m.to_numpy()
    out = {}
    for n in range(1, len(past) + 1):
        for dec in ((1.0,) if n == 1 else (1.0, 0.7)):
            h = sum(p * dec ** i for i, p in enumerate(past[:n])) / sum(dec ** i for i in range(n))
            tag = f"{n}年" + ("" if dec == 1 else "近年加權")
            out[tag + "｜每公尺"] = h / L
            out[tag + "｜每處"] = h
            for a in (0.1, 0.3):
                s = h + a * smooth(f, h)
                out[f"{tag}＋鄰近{a}｜每處"] = s
                out[f"{tag}＋鄰近{a}｜每公尺"] = s / L
    return out


def captures(f: pd.DataFrame, s: np.ndarray, target: str, pct: float = 0.1) -> tuple[np.ndarray, np.ndarray]:
    y, L = f[f"y_{target}"].to_numpy(float), f.length_m.to_numpy()
    cap, length = [], []
    for city, dist in bt.PLACES:
        m = (f.district == city + dist).to_numpy()
        w = bt.top_weight(s[m], pct)
        cap.append((w * y[m]).sum() / y[m].sum())
        length.append((w * L[m]).sum() / L[m].sum())
    return np.array(cap), np.array(length)


def table(f: pd.DataFrame, target: str, only: list[str] | None = None) -> pd.DataFrame:
    rows = []
    for n, s in schemes(f, target).items():
        if only and n not in only:
            continue
        c, l = captures(f, s, target)
        rows.append({"方案": n, "永康": c[0], "21區平均": c[1:].mean(), "21區路長占比": l[1:].mean(),
                     "@20%": captures(f, s, target, 0.2)[0][1:].mean()})
    return pd.DataFrame(rows).set_index("方案")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--old-zips", nargs=2, required=True)
    ap.add_argument("--raw-cache", required=True)
    ap.add_argument("--counts-cache", required=True)
    ap.add_argument("--final", nargs="*", help="選定方案後才給，會看 114 年")
    a = ap.parse_args()
    f = unit_counts(a.old_zips, a.raw_cache, a.counts_cache)
    if a.final:
        print(table(f, "114", a.final).round(4).to_string())
    else:
        print(table(f, "113").sort_values("21區平均", ascending=False).round(4).to_string())
