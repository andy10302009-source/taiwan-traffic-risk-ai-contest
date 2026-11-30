"""用警政 ZIP 粗算臺南各行政區件數預覽（未去重；正式鎖定在清洗後）。"""

from __future__ import annotations

import html as html_lib
import re
from collections import Counter
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "raw"
DOCS = ROOT / "docs"
DOCS.mkdir(exist_ok=True)

DISTRICTS = [
    "中西區",
    "東區",
    "南區",
    "北區",
    "安平區",
    "安南區",
    "永康區",
    "歸仁區",
    "新化區",
    "左鎮區",
    "玉井區",
    "楠西區",
    "南化區",
    "仁德區",
    "關廟區",
    "龍崎區",
    "官田區",
    "麻豆區",
    "佳里區",
    "西港區",
    "七股區",
    "將軍區",
    "學甲區",
    "北門區",
    "新營區",
    "後壁區",
    "白河區",
    "東山區",
    "六甲區",
    "下營區",
    "柳營區",
    "鹽水區",
    "善化區",
    "大內區",
    "山上區",
    "新市區",
    "安定區",
]


def rename_tainan_files() -> None:
    tainan = RAW / "tainan"
    if not tainan.exists():
        return
    for p in tainan.glob("*.csv"):
        new_name = html_lib.unescape(p.name)
        new_name = re.sub(r'[\\/:*?"<>|]+', "_", new_name)
        dest = p.with_name(new_name)
        if dest != p:
            if dest.exists():
                p.unlink()
            else:
                p.rename(dest)
            print(f"rename → {dest.name}")


def read_csv_any(path: Path, usecols=None) -> pd.DataFrame:
    last = None
    for enc in ("utf-8-sig", "utf-8", "cp950", "big5"):
        try:
            return pd.read_csv(
                path,
                encoding=enc,
                low_memory=False,
                usecols=usecols,
            )
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise RuntimeError(f"cannot read {path}: {last}")


def locate_col(cols: list[str], key: str) -> str | None:
    for c in cols:
        if key in str(c):
            return c
    return None


def district_from_place(place: str) -> str:
    s = str(place)
    for d in DISTRICTS:
        if d in s:
            return d
    m = re.search(r"臺南市([\u4e00-\u9fff]{1,3}區)", s)
    return m.group(1) if m else "其他／無法解析"


def count_year(extract_dir: Path) -> tuple[Counter, int, int]:
    """回傳 (分區計數, 臺南列數, 無法解析數)。列數為當事人列，非去重案件。"""
    counter: Counter = Counter()
    tainan_rows = 0
    unknown = 0
    for csv in sorted(extract_dir.rglob("*.csv")):
        # 先讀表頭找欄位
        head = read_csv_any(csv, usecols=None).head(0)
        place_col = locate_col(list(head.columns), "發生地點")
        if not place_col:
            continue
        df = read_csv_any(csv, usecols=[place_col])
        mask = df[place_col].astype(str).str.contains("臺南", na=False)
        sub = df.loc[mask, place_col]
        tainan_rows += len(sub)
        for v in sub:
            d = district_from_place(v)
            if d.startswith("其他"):
                unknown += 1
            counter[d] += 1
    return counter, tainan_rows, unknown


def main() -> None:
    rename_tainan_files()

    years = {
        "112": RAW / "npa_112",
        "113": RAW / "npa_113",
        "114": RAW / "npa_114",
    }
    all_counts: dict[str, Counter] = {}
    meta = []
    for y, path in years.items():
        c, n, unk = count_year(path)
        all_counts[y] = c
        meta.append((y, n, unk, sum(c.values())))
        print(f"{y}: tainan_rows={n}, unknown={unk}, districts={len(c)}")

    # 112+113 合計（訓練期）排序
    train = Counter()
    for y in ("112", "113"):
        train.update(all_counts[y])
    top = train.most_common(15)

    lines = [
        "# 臺南行政區事故列數預覽（粗算）",
        "",
        "說明：",
        "- 資料來源：警政署 112–114 傷亡 ZIP（`raw/npa_*`）",
        "- 計數單位：**當事人列**（尚未去重成一案一列），僅供選定行政區參考",
        "- 篩選：`發生地點` 含「臺南」後，用區名字串匹配",
        "- **正式鎖定行政區請在去重後重算**",
        "",
        "## 各年臺南列數",
        "",
        "| 年度 | 含臺南列數 | 無法解析區 |",
        "| --- | ---: | ---: |",
    ]
    for y, n, unk, _ in meta:
        lines.append(f"| {y} | {n:,} | {unk:,} |")

    lines += [
        "",
        "## 112＋113 合計（建議鎖定依據）前 15 名",
        "",
        "| 排名 | 行政區 | 112 | 113 | 112+113 | 114 |",
        "| ---: | --- | ---: | ---: | ---: | ---: |",
    ]
    for i, (dist, total) in enumerate(top, 1):
        c112 = all_counts["112"].get(dist, 0)
        c113 = all_counts["113"].get(dist, 0)
        c114 = all_counts["114"].get(dist, 0)
        lines.append(
            f"| {i} | {dist} | {c112:,} | {c113:,} | {total:,} | {c114:,} |"
        )

    best = top[0][0] if top else "（無）"
    lines += [
        "",
        f"## 建議鎖定行政區：**{best}**",
        "",
        f"依 112–113 當事人列合計最高者為 **{best}**。",
        "下一步：去重後再確認同排名，再下載該區 OSM 路網。",
        "",
    ]
    out = DOCS / "district_preview.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {out}")
    print(f"suggested district: {best}")


if __name__ == "__main__":
    main()
