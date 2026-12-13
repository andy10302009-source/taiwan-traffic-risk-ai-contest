"""把要上線的檔案打成一個壓縮檔，附每個檔案的 SHA1，讓伺服器確認沒有缺檔或混版。

用法：python tools/pack_release.py <輸出.tar.gz>
不含：raw（影片與原始資料）、使用者上傳影像、縣市選擇、任何密碼檔。
"""

from __future__ import annotations

import hashlib
import io
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIRS = ["web", "static", "pipeline", "cities", "risk", "features", "clean"]
TOOLS = ["preflight_site.sh", "ensure-traffic-risk.sh"]


def _skip(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return "__pycache__" in rel or name.endswith(".pyc") or rel.startswith("features/yolo_annotated/upload_")


def main() -> None:
    out = Path(sys.argv[1])
    files: list[tuple[str, bytes]] = []
    for d in DIRS:
        for p in sorted((ROOT / d).rglob("*")):
            rel = p.relative_to(ROOT).as_posix()
            if p.is_file() and not _skip(rel):
                files.append((rel, p.read_bytes()))
    # 網站執行中會自己改寫的檔案不列入比對
    sums = "".join(
        f"{hashlib.sha1(b).hexdigest()}  {rel}\n"
        for rel, b in files
        if rel != "risk/formula_audit.json" and not rel.startswith("features/yolo_annotated/")
    )
    files.append(("SHA1", sums.encode("utf-8")))
    for p in sorted((ROOT / "user_projects").glob("p_*/**/*")):
        rel = p.relative_to(ROOT).as_posix()
        if p.is_file() and not _skip(rel) and (ROOT / "user_projects" / rel.split("/")[1] / "pack/risk/segment_cards.json").exists():
            files.append((rel, p.read_bytes()))
    for t in TOOLS:
        files.append((f"tools/{t}", (ROOT / "tools" / t).read_bytes().replace(b"\r\n", b"\n")))
    with tarfile.open(out, "w:gz", compresslevel=6) as tar:
        for rel, data in files:
            info = tarfile.TarInfo(rel)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    print(hashlib.sha256(out.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
