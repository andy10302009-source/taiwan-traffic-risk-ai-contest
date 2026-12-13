"""使用者專案資料夾：匯入事故／施工、切換、刪除（不改原永康檔）。"""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from web import visitor

ROOT = Path(__file__).resolve().parents[1]
PROJECTS = ROOT / "user_projects"
ACTIVE_FILE = PROJECTS / "_active.json"

ACCIDENT_FIELDS = ["row_id", "date", "lat", "lon", "type", "note", "year", "city", "district", "enabled"]
CONSTRUCTION_FIELDS = ["row_id", "lat", "lon", "road", "treatment", "cost", "note", "enabled"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_root() -> None:
    PROJECTS.mkdir(parents=True, exist_ok=True)
    if not (PROJECTS / ".gitkeep").exists():
        (PROJECTS / ".gitkeep").write_text("", encoding="utf-8")


class ProjectIdError(ValueError):
    """專案 id 格式不合法（API 回 400）。"""


def _proj_dir(project_id: str) -> Path:
    ensure_root()
    pid = re.sub(r"[^a-zA-Z0-9_\-]", "", project_id or "")
    if not pid:
        raise ProjectIdError("無效專案 id")
    return PROJECTS / pid


def _require_project(project_id: str) -> None:
    """寫入前先確認專案存在，避免替不存在的 id 建出空資料夾。"""
    if not _manifest_path(project_id).exists():
        raise FileNotFoundError(f"專案不存在：{project_id}")


def _manifest_path(project_id: str) -> Path:
    return _proj_dir(project_id) / "manifest.json"


def read_manifest(project_id: str) -> dict:
    path = _manifest_path(project_id)
    if not path.exists():
        raise FileNotFoundError(f"專案不存在：{project_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def write_manifest(project_id: str, data: dict) -> dict:
    data = {**data, "updated_at": _now()}
    path = _manifest_path(project_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def pack_ready(project_id: str) -> bool:
    base = _proj_dir(project_id) / "pack"
    return (base / "risk" / "segment_cards.json").exists() and (base / "features" / "segments.parquet").exists()


def create_project(
    name: str,
    *,
    type_: str = "import_overlay",
    city_id: str | None = None,
    train_years: list[str] | None = None,
    predict_year: str = "115",
    district: str | None = None,
) -> dict:
    ensure_root()
    pid = f"p_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    d = _proj_dir(pid)
    (d / "imports").mkdir(parents=True, exist_ok=True)
    (d / "pack" / "risk").mkdir(parents=True, exist_ok=True)
    (d / "pack" / "features").mkdir(parents=True, exist_ok=True)
    # empty import templates
    _write_csv(d / "imports" / "accidents.csv", ACCIDENT_FIELDS, [])
    _write_csv(d / "imports" / "construction.csv", CONSTRUCTION_FIELDS, [])
    man = {
        "id": pid,
        "name": (name or "未命名專案").strip() or "未命名專案",
        "type": type_ if type_ in {"import_overlay", "city_run"} else "import_overlay",
        "status": "draft",
        "city_id": city_id,
        "train_years": train_years or ["112", "113"],
        "predict_year": predict_year or "115",
        "district": district or "",
        "created_at": _now(),
        "updated_at": _now(),
        "note": "",
    }
    write_manifest(pid, man)
    write_progress(pid, 0, "idle", "尚未開始計算")
    return man


def list_projects() -> dict:
    ensure_root()
    items = []
    for p in sorted(PROJECTS.iterdir()):
        if not p.is_dir() or p.name.startswith("_") or p.name.startswith("."):
            continue
        mf = p / "manifest.json"
        if not mf.exists():
            continue
        try:
            m = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            continue
        m["pack_ready"] = pack_ready(m.get("id") or p.name)
        if m["pack_ready"] and m.get("status") != "ready":
            m["status"] = "ready"
        items.append(m)
    active = get_active_project_id()
    return {"projects": items, "active_project_id": active}


def find_ready_project_for_city(
    city_id: str, district: str | None = None, *, exact: bool = False
) -> dict | None:
    """找該縣市已就緒的預測專案（可指定行政區；exact＝行政區不符就不回其他區）。"""
    cid = (city_id or "").strip()
    if not cid:
        return None
    dist = (district or "").strip()
    items = [p for p in list_projects()["projects"] if p.get("pack_ready") and p.get("city_id") == cid]
    if not items:
        return None
    if dist:
        hit = [p for p in items if (p.get("district") or "") == dist]
        if hit:
            return hit[0]
        if exact:
            return None
    # 優先有行政區標記者
    with_dist = [p for p in items if p.get("district")]
    return (with_dist or items)[0]


def delete_project(project_id: str) -> None:
    d = _proj_dir(project_id)
    if not d.exists():
        raise FileNotFoundError(project_id)
    if get_active_project_id() == project_id:
        set_active_project(None)
    shutil.rmtree(d)


def get_active_project_id() -> str | None:
    ensure_root()
    mine = visitor.selection()
    if mine is not None:
        pid = mine.get("project_id")
        try:
            return pid if pid and _manifest_path(pid).exists() else None
        except ProjectIdError:
            return None
    if not ACTIVE_FILE.exists():
        return None
    try:
        data = json.loads(ACTIVE_FILE.read_text(encoding="utf-8"))
        pid = data.get("project_id")
        if pid and _manifest_path(pid).exists():
            return pid
    except Exception:
        pass
    return None


def get_active_project() -> dict | None:
    pid = get_active_project_id()
    if not pid:
        return None
    try:
        m = read_manifest(pid)
        m["pack_ready"] = pack_ready(pid)
        return m
    except Exception:
        return None


def set_active_project(project_id: str | None) -> dict | None:
    ensure_root()
    if project_id is None or project_id == "" or project_id == "none":
        if not visitor.update(project_id=""):
            ACTIVE_FILE.write_text(json.dumps({"project_id": None}, ensure_ascii=False), encoding="utf-8")
        return None
    m = read_manifest(project_id)
    if not visitor.update(project_id=project_id):
        ACTIVE_FILE.write_text(
            json.dumps({"project_id": project_id, "updated_at": _now()}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    m["pack_ready"] = pack_ready(project_id)
    # 專案帶縣市／行政區時同步上方分析縣市（避免與縣市選單衝突時以專案為準）
    if m.get("city_id"):
        try:
            from web.cities import set_active_city

            set_active_city(
                str(m["city_id"]),
                allow_unready=True,
                district=(str(m.get("district") or "").strip() or None),
            )
        except Exception:
            pass
    return m


def write_progress(project_id: str, percent: float, step: str, message: str, **extra: Any) -> dict:
    d = _proj_dir(project_id)
    d.mkdir(parents=True, exist_ok=True)
    payload = {
        "percent": float(max(0, min(100, percent))),
        "step": step,
        "message": message,
        "updated_at": _now(),
        **extra,
    }
    (d / "job_progress.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def read_progress(project_id: str) -> dict:
    path = _proj_dir(project_id) / "job_progress.json"
    if not path.exists():
        return {"percent": 0, "step": "idle", "message": "—"}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_csv(path: Path, fields: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})


def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _import_path(project_id: str, kind: str) -> Path:
    name = "accidents.csv" if kind == "accidents" else "construction.csv"
    return _proj_dir(project_id) / "imports" / name


def _row_issues(kind: str, row: dict, *, dup_keys: set[str] | None = None) -> list[str]:
    """列出資料品質問題（供篩選／刪除；不改地圖）。"""
    issues: list[str] = []
    try:
        lat = float(row.get("lat") or "")
        lon = float(row.get("lon") or "")
        if not (21.5 <= lat <= 26.5 and 118.0 <= lon <= 123.0):
            issues.append("座標超出台灣範圍")
    except Exception:
        issues.append("座標無法解析")
    note = str(row.get("note") or "").strip()
    if kind == "accidents":
        if not str(row.get("type") or "").strip():
            issues.append("缺事故類型")
        if not note:
            issues.append("缺備註／地點")
        if not str(row.get("year") or "").strip():
            issues.append("缺年份")
    else:
        if not str(row.get("road") or "").strip():
            issues.append("缺路名")
        if not str(row.get("treatment") or "").strip():
            issues.append("缺工法")
    blob = " ".join(
        str(row.get(k) or "")
        for k in ("note", "type", "treatment", "road", "city", "district")
    )
    if re.search(r"擬合|fit\b|demo|假資料|測試|示意|placeholder", blob, re.I):
        issues.append("擬合／測試標記")
    if re.search(r"error|錯誤|失敗|invalid", blob, re.I):
        issues.append("錯誤訊息標記")
    key = f"{row.get('lat')}|{row.get('lon')}"
    if dup_keys is not None and key in dup_keys:
        issues.append("重複座標")
    return issues


def list_rows(project_id: str, kind: str) -> list[dict]:
    if kind not in {"accidents", "construction"}:
        raise ValueError("kind 須為 accidents 或 construction")
    _require_project(project_id)
    rows = _read_csv(_import_path(project_id, kind))
    # 重複座標：同一 lat|lon 出現 >1
    counts: dict[str, int] = {}
    for r in rows:
        key = f"{r.get('lat')}|{r.get('lon')}"
        counts[key] = counts.get(key, 0) + 1
    dup_keys = {k for k, n in counts.items() if n > 1}
    for r in rows:
        r["enabled"] = str(r.get("enabled", "1")).strip() not in {"0", "false", "False", ""}
        issues = _row_issues(kind, r, dup_keys=dup_keys)
        r["issues"] = issues
        r["has_issues"] = bool(issues)
        r["is_fit_or_test"] = "擬合／測試標記" in issues
        r["is_error_marked"] = "錯誤訊息標記" in issues
    return rows


def filter_row_ids(
    project_id: str,
    kind: str,
    *,
    enabled: str | None = None,
    has_issues: bool | None = None,
    fit_or_test: bool | None = None,
    error_marked: bool | None = None,
    year: str | None = None,
    type_or_treatment: str | None = None,
    district: str | None = None,
    keyword: str | None = None,
    duplicates_only: bool | None = None,
) -> list[str]:
    """依條件回傳 row_id 清單（供批次啟用／停用／刪除）。"""
    rows = list_rows(project_id, kind)
    out: list[str] = []
    kw = (keyword or "").strip().lower()
    for r in rows:
        if enabled == "1" and not r.get("enabled"):
            continue
        if enabled == "0" and r.get("enabled"):
            continue
        if has_issues is True and not r.get("has_issues"):
            continue
        if has_issues is False and r.get("has_issues"):
            continue
        if fit_or_test is True and not r.get("is_fit_or_test"):
            continue
        if error_marked is True and not r.get("is_error_marked"):
            continue
        if duplicates_only is True and "重複座標" not in (r.get("issues") or []):
            continue
        if year and str(r.get("year") or "") != str(year):
            continue
        if district and district not in str(r.get("district") or ""):
            continue
        if type_or_treatment:
            blob = f"{r.get('type') or ''}{r.get('treatment') or ''}"
            if type_or_treatment not in blob:
                continue
        if kw:
            blob = " ".join(
                str(r.get(k) or "")
                for k in ("row_id", "note", "type", "treatment", "road", "city", "district", "date", "year")
            ).lower()
            if kw not in blob:
                continue
        out.append(str(r.get("row_id")))
    return out


def read_import_errors(project_id: str) -> dict:
    _require_project(project_id)
    path = _proj_dir(project_id) / "imports" / "last_import_errors.json"
    if not path.exists():
        return {"errors": [], "kind": None, "filename": None, "updated_at": None}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"errors": [], "kind": None, "filename": None, "updated_at": None}


def clear_import_errors(project_id: str) -> dict:
    path = _proj_dir(project_id) / "imports" / "last_import_errors.json"
    if path.exists():
        path.unlink()
    return {"ok": True}


def _norm_header(h: str) -> str:
    return re.sub(r"\s+", "", (h or "").strip().lower())


def _map_accident_row(raw: dict, idx: int) -> dict | None:
    keymap = {_norm_header(k): v for k, v in raw.items()}
    aliases = {
        "lat": ["lat", "latitude", "緯度", "y"],
        "lon": ["lon", "lng", "longitude", "經度", "x"],
        "date": ["date", "日期", "發生日期", "dt", "datetime"],
        "type": ["type", "事故類別", "事故類別名稱", "kind", "類型"],
        "note": ["note", "備註", "發生地點", "地點", "address", "road"],
        "year": ["year", "年份", "roc_year", "發生年度"],
        "city": ["city", "縣市", "city_name", "county", "縣市名稱"],
        "district": ["district", "行政區", "區", "town", "district_name"],
    }
    out: dict[str, Any] = {}
    for field, keys in aliases.items():
        for k in keys:
            if k in keymap and str(keymap[k]).strip() != "":
                out[field] = str(keymap[k]).strip()
                break
    try:
        lat = float(out.get("lat") or "")
        lon = float(out.get("lon") or "")
    except Exception:
        return None
    if not (21.5 <= lat <= 26.5 and 118.0 <= lon <= 123.0):
        return None
    year = out.get("year") or ""
    note = out.get("note") or ""
    city = out.get("city") or ""
    district = out.get("district") or ""
    if (not city or not district) and note:
        mloc = re.search(r"(基隆市|臺北市|台北市|新北市|桃園市|新竹市|新竹縣|苗栗縣|臺中市|台中市|彰化縣|南投縣|雲林縣|嘉義市|嘉義縣|臺南市|台南市|高雄市|屏東縣|宜蘭縣|花蓮縣|臺東縣|台東縣|澎湖縣|金門縣|連江縣)([^\s、,，/]+?[區鄉鎮市])", note)
        if mloc:
            city = city or mloc.group(1).replace("台", "臺")
            district = district or mloc.group(2)
    if not year and out.get("date"):
        m = re.search(r"(11[2-5]|202[3-6])", out["date"])
        if m:
            y = m.group(1)
            year = y if y.startswith("11") else str(int(y) - 1911)
    return {
        "row_id": f"a{idx}",
        "date": out.get("date") or "",
        "lat": f"{lat:.6f}",
        "lon": f"{lon:.6f}",
        "type": out.get("type") or "",
        "note": out.get("note") or "",
        "year": year,
        "city": city.replace("台", "臺"),
        "district": district,
        "enabled": "1",
    }


def _map_construction_row(raw: dict, idx: int) -> dict | None:
    keymap = {_norm_header(k): v for k, v in raw.items()}
    aliases = {
        "lat": ["lat", "latitude", "緯度", "y"],
        "lon": ["lon", "lng", "longitude", "經度", "x"],
        "road": ["road", "路名", "name", "地點", "發生地點"],
        "treatment": ["treatment", "工法", "建設", "改善", "type"],
        "cost": ["cost", "成本", "預算"],
        "note": ["note", "備註"],
    }
    out: dict[str, Any] = {}
    for field, keys in aliases.items():
        for k in keys:
            if k in keymap and str(keymap[k]).strip() != "":
                out[field] = str(keymap[k]).strip()
                break
    try:
        lat = float(out.get("lat") or "")
        lon = float(out.get("lon") or "")
    except Exception:
        return None
    if not (21.5 <= lat <= 26.5 and 118.0 <= lon <= 123.0):
        return None
    return {
        "row_id": f"c{idx}",
        "lat": f"{lat:.6f}",
        "lon": f"{lon:.6f}",
        "road": out.get("road") or "",
        "treatment": out.get("treatment") or "",
        "cost": out.get("cost") or "",
        "note": out.get("note") or "",
        "enabled": "1",
    }


def _parse_upload_bytes(data: bytes, filename: str) -> list[dict]:
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xls")):
        import pandas as pd

        try:
            df = pd.read_excel(io.BytesIO(data))
        except ImportError as e:
            raise ValueError("此環境無法讀取舊版 .xls，請另存為 .xlsx 或 CSV 再匯入") from e
        except Exception as e:
            raise ValueError("無法讀取 Excel 檔，請確認檔案未損毀，或另存為 .xlsx／CSV") from e
        return df.astype(object).where(df.notna(), "").astype(str).to_dict(orient="records")
    # 臺灣 Excel「CSV（逗號分隔）」預設存成 Big5（cp950），不能只當 UTF-8 讀
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp950", errors="replace")
    return list(csv.DictReader(io.StringIO(text)))


def _skip_reason(raw: dict, kind: str) -> str:
    keymap = {_norm_header(k): v for k, v in raw.items()}
    lat_keys = ["lat", "latitude", "緯度", "y"]
    lon_keys = ["lon", "lng", "longitude", "經度", "x"]
    lat_s = next((str(keymap[k]).strip() for k in lat_keys if k in keymap and str(keymap[k]).strip()), "")
    lon_s = next((str(keymap[k]).strip() for k in lon_keys if k in keymap and str(keymap[k]).strip()), "")
    if not lat_s or not lon_s:
        return "缺少 lat/lon（或緯度／經度）欄位"
    try:
        lat = float(lat_s)
        lon = float(lon_s)
    except Exception:
        return f"座標無法解析：lat={lat_s!r} lon={lon_s!r}"
    if not (21.5 <= lat <= 26.5 and 118.0 <= lon <= 123.0):
        return f"座標超出台灣範圍：({lat}, {lon})"
    return f"無法對應為{'事故' if kind == 'accidents' else '施工'}列"


def _next_row_number(rows: list[dict]) -> int:
    """接續現有最大編號；刪過列後不可用筆數推算，否則 row_id 會重複。"""
    nums = [int(m.group(1)) for r in rows if (m := re.search(r"(\d+)$", str(r.get("row_id") or "")))]
    return max(nums, default=0) + 1


def import_file(project_id: str, kind: str, data: bytes, filename: str, *, replace: bool = False) -> dict:
    if kind not in {"accidents", "construction"}:
        raise ValueError("kind 須為 accidents 或 construction")
    _require_project(project_id)
    raw_rows = _parse_upload_bytes(data, filename)
    if not raw_rows:
        raise ValueError("檔案沒有任何資料列，請確認第一列是欄名且下方有資料")
    mapped = []
    errors: list[dict] = []
    for i, raw in enumerate(raw_rows, start=1):
        row = _map_accident_row(raw, i) if kind == "accidents" else _map_construction_row(raw, i)
        if row:
            mapped.append(row)
        else:
            errors.append(
                {
                    "row_index": i,
                    "reason": _skip_reason(raw, kind),
                    "sample": {
                        str(k): str(v)[:80]
                        for k, v in list(raw.items())[:8]
                    },
                }
            )
    path = _import_path(project_id, kind)
    existing = [] if replace else _read_csv(path)
    # reindex
    start = _next_row_number(existing)
    for j, row in enumerate(mapped):
        prefix = "a" if kind == "accidents" else "c"
        row["row_id"] = f"{prefix}{start + j}"
    combined = existing + mapped
    fields = ACCIDENT_FIELDS if kind == "accidents" else CONSTRUCTION_FIELDS
    err_path = _proj_dir(project_id) / "imports" / "last_import_errors.json"
    err_path.parent.mkdir(parents=True, exist_ok=True)
    err_payload = {
        "kind": kind,
        "filename": filename,
        "updated_at": _now(),
        "added": len(mapped),
        "skipped": len(errors),
        "errors": errors[:200],
    }
    err_path.write_text(json.dumps(err_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if not mapped:
        # 一筆都沒讀到：保留原有資料（尤其是「覆蓋」模式），並說明原因
        raise ValueError(f"沒有可匯入的資料列（略過 {len(errors)} 筆）：{errors[0]['reason']}。原有資料未變更。")
    _write_csv(path, fields, combined)
    man = read_manifest(project_id)
    man["note"] = (
        f"已匯入 {kind} +{len(mapped)} 筆（合計 {len(combined)}；略過 {len(errors)}）"
    )
    if man.get("status") == "draft":
        man["status"] = "imported"
    write_manifest(project_id, man)
    return {
        "ok": True,
        "added": len(mapped),
        "total": len(combined),
        "skipped": len(errors),
        "errors": errors[:50],
        "error_file": "imports/last_import_errors.json",
    }


def patch_rows(project_id: str, kind: str, updates: list[dict], *, delete_ids: list[str] | None = None) -> dict:
    if kind not in {"accidents", "construction"}:
        raise ValueError("kind 須為 accidents 或 construction")
    _require_project(project_id)
    rows = _read_csv(_import_path(project_id, kind))
    # 舊檔可能已有重複 row_id：逐列處理，不可用 dict 收斂，否則會靜默丟列
    by_id: dict[str, list[dict]] = {}
    for r in rows:
        by_id.setdefault(str(r.get("row_id")), []).append(r)
    for u in updates or []:
        for r in by_id.get(str(u.get("row_id") or ""), []):
            if "enabled" in u:
                r["enabled"] = "1" if u["enabled"] in (True, 1, "1", "true", "True") else "0"
            for k in ("note", "type", "treatment", "road", "cost", "date", "year", "city", "district"):
                if k in u and u[k] is not None:
                    r[k] = str(u[k])
    delete_set = {str(x) for x in (delete_ids or [])}
    kept = [r for r in rows if str(r.get("row_id")) not in delete_set]
    fields = ACCIDENT_FIELDS if kind == "accidents" else CONSTRUCTION_FIELDS
    _write_csv(_import_path(project_id, kind), fields, kept)
    return {"ok": True, "total": len(kept)}


def enabled_overlay_points(project_id: str | None = None) -> dict:
    """回傳作用中（或指定）專案的啟用匯入點。"""
    pid = project_id or get_active_project_id()
    if not pid:
        return {"accidents": [], "construction": []}
    try:
        acc = []
        for r in list_rows(pid, "accidents"):
            if not r.get("enabled"):
                continue
            acc.append(
                {
                    "row_id": r["row_id"],
                    "lat": float(r["lat"]),
                    "lon": float(r["lon"]),
                    "date": r.get("date") or "",
                    "type": r.get("type") or "",
                    "note": r.get("note") or "",
                    "year": r.get("year") or "",
                    "city": r.get("city") or "",
                    "district": r.get("district") or "",
                }
            )
        cons = []
        for r in list_rows(pid, "construction"):
            if not r.get("enabled"):
                continue
            cons.append(
                {
                    "row_id": r["row_id"],
                    "lat": float(r["lat"]),
                    "lon": float(r["lon"]),
                    "road": r.get("road") or "",
                    "treatment": r.get("treatment") or "",
                    "cost": r.get("cost") or "",
                    "note": r.get("note") or "",
                }
            )
        return {"accidents": acc, "construction": cons, "project_id": pid}
    except Exception:
        return {"accidents": [], "construction": []}


def project_pack_base(project_id: str) -> Path | None:
    if not pack_ready(project_id):
        return None
    return _proj_dir(project_id) / "pack"
