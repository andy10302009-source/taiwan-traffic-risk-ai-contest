"""下載警政 112–114 傷亡 ZIP、解壓，並盡力抓臺南對照／行人時相。"""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "raw"
RAW.mkdir(parents=True, exist_ok=True)

NPA = {
    "112": {
        "url": (
            "https://opdadm.moi.gov.tw/api/v1/no-auth/resource/api/dataset/"
            "E68DFD97-92B3-4A78-A447-87F1390B54B0/resource/"
            "AD4D5B48-4954-403A-827F-B363DBD98C91/download"
        ),
        "zip_name": "npa_112_casualty.zip",
        "extract_dir": "npa_112",
        "page": "https://data.gov.tw/dataset/167905",
    },
    "113": {
        "url": (
            "https://opdadm.moi.gov.tw/api/v1/no-auth/resource/api/dataset/"
            "CCAD7AA8-5139-4066-8BE3-D6CC3154C137/resource/"
            "0A260239-9958-4046-8834-E68E5EC38406/download"
        ),
        "zip_name": "npa_113_casualty.zip",
        "extract_dir": "npa_113",
        "page": "https://data.gov.tw/dataset/172969",
    },
    "114": {
        "url": (
            "https://opdadm.moi.gov.tw/api/v1/no-auth/resource/api/dataset/"
            "FCD9C2D4-CB71-4EAA-AA4C-B088E5FE3157/resource/"
            "EF9B9192-7E4D-4E48-BF8A-AA3D4B298788/download"
        ),
        "zip_name": "npa_114_casualty.zip",
        "extract_dir": "npa_114",
        "page": "https://data.gov.tw/dataset/177136",
    },
}

TAINAN_DATASET = "https://data.tainan.gov.tw/DataSet/Detail/f559b136-c456-445a-97fa-8c8abae255f2"
PED_PHASE_DATASET = "https://data.tainan.gov.tw/DataSet/Detail/910df513-3251-48fd-9e01-dfb50bd59681"

SESSION = requests.Session()
SESSION.headers.update(
    {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        )
    }
)


def is_zip(path: Path) -> bool:
    if not path.exists() or path.stat().st_size < 1000:
        return False
    with path.open("rb") as f:
        return f.read(4) == b"PK\x03\x04"


def download_file(url: str, dest: Path, retries: int = 2) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, retries + 2):
        print(f"下載 [{attempt}/{retries + 1}] → {dest.name}")
        try:
            with SESSION.get(url, stream=True, timeout=180) as r:
                r.raise_for_status()
                total = int(r.headers.get("Content-Length") or 0)
                done = 0
                with dest.open("wb") as f:
                    for chunk in r.iter_content(chunk_size=1024 * 256):
                        if not chunk:
                            continue
                        f.write(chunk)
                        done += len(chunk)
                        if total:
                            pct = 100.0 * done / total
                            print(f"\r  {pct:5.1f}% ({done:,}/{total:,})", end="", flush=True)
                print()
            if dest.stat().st_size < 1000:
                print(f"  檔案過小：{dest.stat().st_size} bytes")
                continue
            return True
        except Exception as exc:  # noqa: BLE001
            print(f"  失敗：{exc}")
    return False


def download_npa() -> list[Path]:
    extracted: list[Path] = []
    for year, meta in NPA.items():
        zip_path = RAW / meta["zip_name"]
        out_dir = RAW / meta["extract_dir"]
        ok = download_file(meta["url"], zip_path)
        if not ok or not is_zip(zip_path):
            raise RuntimeError(f"{year} 下載失敗或不是 ZIP：{zip_path}")
        out_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(out_dir)
        csvs = list(out_dir.rglob("*.csv"))
        print(f"  {year}: {zip_path.stat().st_size:,} bytes, CSV={len(csvs)} → {out_dir}")
        if not csvs:
            raise RuntimeError(f"{year} ZIP 內沒有 CSV")
        extracted.append(out_dir)
    return extracted


def _find_csv_links(html: str) -> list[str]:
    # 常見：href 直連 .csv / Download / Resource
    urls = set(re.findall(r'https?://[^"\'\s<>]+?\.(?:csv|CSV)(?:\?[^"\'\s<>]*)?', html))
    urls |= set(re.findall(r'href=["\']([^"\']*(?:download|Download|resource)[^"\']*)["\']', html))
    cleaned = []
    for u in urls:
        if u.startswith("/"):
            u = "https://data.tainan.gov.tw" + u
        if "tainan" in u.lower() or u.endswith(".csv") or "download" in u.lower():
            cleaned.append(u)
    return sorted(set(cleaned))


def download_tainan_extras() -> dict[str, str]:
    """盡力下載；失敗寫入 notes，不中斷主流程。"""
    notes: dict[str, str] = {}
    tainan_dir = RAW / "tainan"
    tainan_dir.mkdir(parents=True, exist_ok=True)

    # 行人時相
    ped_path = RAW / "tainan_ped_phase.csv"
    try:
        r = SESSION.get(PED_PHASE_DATASET, timeout=60)
        r.raise_for_status()
        links = _find_csv_links(r.text)
        # CKAN 風格常見 API
        api_candidates = [
            "https://data.tainan.gov.tw/api/v2/rest/dataset/910df513-3251-48fd-9e01-dfb50bd59681",
            "https://www.stat.gov.tainan.gov.tw/",
        ]
        downloaded = False
        for link in links:
            if link.lower().endswith(".csv") or "download" in link.lower():
                if download_file(link, ped_path, retries=1) and ped_path.stat().st_size > 100:
                    notes["ped_phase"] = f"ok via {link}"
                    downloaded = True
                    break
        if not downloaded:
            # 嘗試 data.gov 風格轉址頁沒有直連時標記
            notes["ped_phase"] = f"未能自動抓到 CSV；請手動自 {PED_PHASE_DATASET} 下載到 {ped_path}"
    except Exception as exc:  # noqa: BLE001
        notes["ped_phase"] = f"失敗：{exc}"

    # 臺南事故對照（多個半年檔）
    try:
        r = SESSION.get(TAINAN_DATASET, timeout=60)
        r.raise_for_status()
        links = [u for u in _find_csv_links(r.text) if u.lower().endswith(".csv")]
        if not links:
            notes["tainan"] = f"頁面未解析出 CSV 直連；請手動自 {TAINAN_DATASET} 下載半年檔到 {tainan_dir}"
        else:
            ok_n = 0
            for i, link in enumerate(links[:12]):
                name = Path(link.split("?")[0]).name
                if not name.lower().endswith(".csv"):
                    name = f"tainan_resource_{i}.csv"
                dest = tainan_dir / name
                if download_file(link, dest, retries=1) and dest.stat().st_size > 100:
                    ok_n += 1
            notes["tainan"] = f"自動下載 {ok_n} 個 CSV 到 {tainan_dir}"
    except Exception as exc:  # noqa: BLE001
        notes["tainan"] = f"失敗：{exc}"

    notes_path = RAW / "download_notes.txt"
    notes_path.write_text(
        "\n".join(f"{k}: {v}" for k, v in notes.items()),
        encoding="utf-8",
    )
    print("補充檔備註：", notes)
    return notes


def verify_sample(extract_dir: Path) -> None:
    import pandas as pd

    csvs = sorted(extract_dir.rglob("*.csv"))
    sample = csvs[0]
    # 警政檔常為 UTF-8 或 cp950
    for enc in ("utf-8-sig", "utf-8", "cp950", "big5"):
        try:
            df = pd.read_csv(sample, nrows=5, encoding=enc, low_memory=False)
            break
        except Exception:
            df = None
    if df is None:
        raise RuntimeError(f"無法讀取 {sample}")
    cols = list(df.columns)
    print(f"驗證 {extract_dir.name}: {sample.name} cols={len(cols)}")
    need = ["經度", "緯度", "發生地點"]
    for n in need:
        hit = any(n in c for c in cols)
        print(f"  欄位含「{n}」: {hit}")
        if not hit:
            print(f"  實際欄位示例: {cols[:12]}")


if __name__ == "__main__":
    print("=== NPA 112–114 ===")
    dirs = download_npa()
    for d in dirs:
        verify_sample(d)
    print("=== 臺南補充 ===")
    download_tainan_extras()
    print("完成。raw/ =", RAW)
