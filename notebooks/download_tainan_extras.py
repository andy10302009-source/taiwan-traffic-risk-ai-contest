"""下載臺南行人時相與 112–114 事故對照 CSV。"""

from __future__ import annotations

import re
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "raw"
TAINAN_DIR = RAW / "tainan"
TAINAN_DIR.mkdir(parents=True, exist_ok=True)

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Mozilla/5.0"})

PED_URL = (
    "https://data.tainan.gov.tw/File/DirectDownload/"
    "fce53714-0761-41e5-9c84-7e86b1250713"
    "?fileName=%E8%87%BA%E5%8D%97%E5%B8%82%E8%A1%8C%E4%BA%BA%E5%B0%88%E7%94%A8"
    "%E6%99%82%E7%9B%B8%E4%BD%8D%E7%BD%AE%E8%88%87%E5%AF%A6%E6%96%BD%E6%99%82"
    "%E9%96%93%E4%B8%80%E8%A6%BD%E8%A1%A8"
)
ACCIDENT_PAGE = (
    "https://data.tainan.gov.tw/DataSet/Detail/"
    "f559b136-c456-445a-97fa-8c8abae255f2"
)


def download(url: str, dest: Path) -> None:
    r = SESSION.get(url, timeout=180)
    r.raise_for_status()
    dest.write_bytes(r.content)
    print(f"ok {dest.name} ({dest.stat().st_size:,} bytes)")


def main() -> None:
    ped = RAW / "tainan_ped_phase.csv"
    download(PED_URL, ped)
    preview = ped.read_text(encoding="utf-8-sig", errors="replace").splitlines()[:2]
    print("ped preview:", " | ".join(preview)[:160])

    html = SESSION.get(ACCIDENT_PAGE, timeout=60).text
    ids = sorted(set(re.findall(r"/Resource/([0-9a-fA-F-]{36})", html)))
    print(f"resource ids: {len(ids)}")

    ok = 0
    for rid in ids:
        rh = SESSION.get(f"https://data.tainan.gov.tw/Resource/{rid}", timeout=60).text
        m = re.search(
            r'href="(/File/DirectDownload/[^"]+)"[^>]*>\s*CSV',
            rh,
            flags=re.I,
        )
        if not m:
            m = re.search(r'(/File/DirectDownload/[^"\s]+)', rh)
        title_m = re.search(r"<h2[^>]*>(.*?)</h2>", rh, flags=re.S)
        title = re.sub("<[^>]+>", "", title_m.group(1)).strip() if title_m else rid
        title = re.sub(r"\s+", "", title)
        if not any(y in title for y in ("112", "113", "114", "115")):
            print(f"skip {title}")
            continue
        if not m:
            print(f"no csv {rid} {title}")
            continue
        url = "https://data.tainan.gov.tw" + m.group(1).replace("&amp;", "&")
        safe = re.sub(r'[\\/:*?"<>|]+', "_", title) + ".csv"
        dest = TAINAN_DIR / safe
        download(url, dest)
        ok += 1
    print(f"tainan csv downloaded: {ok}")

    notes = RAW / "download_notes.txt"
    notes.write_text(
        "\n".join(
            [
                f"ped_phase: ok → {ped}",
                f"tainan: auto downloaded {ok} CSV files → {TAINAN_DIR}",
            ]
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
