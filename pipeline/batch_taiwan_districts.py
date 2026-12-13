"""全台各縣市各選一行政區跑 city_run（預測／模擬 pack）。

跳過：內建永康（tainan 不另建）；已有台北中山專案則跳過 taipei。
--refresh：原地重算既有專案。
"""
from __future__ import annotations

import json
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 每縣市代表行政區（市區／縣治優先）
DISTRICT_PICK: dict[str, str] = {
    "keelung": "仁愛區",
    "taipei": "中山區",
    "newtaipei": "板橋區",
    "taoyuan": "桃園區",
    "hsinchu_city": "東區",
    "hsinchu_county": "竹北市",
    "miaoli": "苗栗市",
    "taichung": "西屯區",
    "changhua": "彰化市",
    "nantou": "南投市",
    "yunlin": "斗六市",
    "chiayi_city": "西區",
    "chiayi_county": "太保市",
    "tainan": "永康區",
    "kaohsiung": "三民區",
    "pingtung": "屏東市",
    "yilan": "宜蘭市",
    "hualien": "花蓮市",
    "taitung": "臺東市",
    "penghu": "馬公市",
    "kinmen": "金城鎮",
    "lienchiang": "南竿鄉",
}

LOG = ROOT / "user_projects" / "_batch_taiwan_log.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_log() -> dict:
    if LOG.exists():
        try:
            return json.loads(LOG.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"started_at": _now(), "runs": []}


def _save_log(data: dict) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = _now()
    LOG.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def existing_ready(city_id: str, district: str) -> str | None:
    from web.projects import list_projects

    for p in list_projects()["projects"]:
        if (
            p.get("city_id") == city_id
            and (p.get("district") or "") == district
            and p.get("pack_ready")
            and p.get("status") == "ready"
        ):
            return p.get("id")
    return None


def run_one(city_id: str, district: str, *, skip_existing: bool = True) -> dict:
    from web.cities import get_city_by_id
    from web.projects import create_project, write_manifest
    from pipeline.city_run import run_city_pipeline

    city = get_city_by_id(city_id) or {}
    label = city.get("label") or city_id
    if skip_existing:
        ex = existing_ready(city_id, district)
        if ex:
            return {
                "ok": True,
                "skipped": True,
                "city_id": city_id,
                "district": district,
                "project_id": ex,
                "message": "已有就緒專案",
            }

    # 內建永康：不另建專案
    if city_id == "tainan" and district == "永康區":
        return {
            "ok": True,
            "skipped": True,
            "city_id": city_id,
            "district": district,
            "project_id": None,
            "message": "使用內建永康示範包",
        }

    name = f"{label}{district}_預測"
    man = create_project(
        name,
        type_="city_run",
        city_id=city_id,
        train_years=["110", "111", "112", "113"],
        predict_year="114",
        district=district,
    )
    pid = man["id"]
    man["status"] = "running"
    write_manifest(pid, man)
    t0 = time.time()
    try:
        out = run_city_pipeline(
            pid,
            city_id=city_id,
            train_years=["110", "111", "112", "113"],
            predict_year="114",
            district=district,
        )
        return {
            "ok": True,
            "skipped": False,
            "city_id": city_id,
            "district": district,
            "project_id": pid,
            "n_units": out.get("n_units"),
            "elapsed_s": round(time.time() - t0, 1),
            "snap": (out.get("versions") or {}).get("snap_method"),
        }
    except Exception as e:
        try:
            m = man
            m["status"] = "error"
            m["note"] = str(e)[:300]
            write_manifest(pid, m)
        except Exception:
            pass
        return {
            "ok": False,
            "city_id": city_id,
            "district": district,
            "project_id": pid,
            "error": str(e)[:400],
            "trace": traceback.format_exc()[-600:],
            "elapsed_s": round(time.time() - t0, 1),
        }


def refresh_all() -> int:
    """原地重算所有已就緒的縣市專案（專案編號不變）。"""
    from pipeline.city_run import run_city_pipeline
    from web.projects import list_projects, read_manifest

    bad = 0
    for p in sorted(list_projects()["projects"], key=lambda x: x["id"]):
        if p.get("type") != "city_run" or not p.get("pack_ready"):
            continue
        m, t0 = read_manifest(p["id"]), time.time()
        try:
            out = run_city_pipeline(p["id"], city_id=m["city_id"], train_years=m.get("train_years"), district=m.get("district"))
            v, c = out["versions"], out["capture"]
            print(f"{m['city_id']} {m.get('district')} {v['model_version']} n={out['n_units']} 件數={v['n_cases']} "
                  f"模型={c['Capture_model_10pct']:.3f} 熱點={c['Capture_hotspot113_10pct']:.3f} "
                  f"{time.time() - t0:.0f}s {v['fallback_reason']}", flush=True)
            bad += v["model_version"] != "v2"
        except Exception:
            bad += 1
            traceback.print_exc()
    return bad


def main(argv: list[str] | None = None) -> int:
    argv = argv or sys.argv[1:]
    if "--refresh" in argv:
        return refresh_all()
    only = None
    if argv and argv[0] not in {"--force"}:
        only = argv[0]
    force = "--force" in argv

    log = _load_log()
    log["started_at"] = log.get("started_at") or _now()
    picks = list(DISTRICT_PICK.items())
    if only:
        picks = [(c, d) for c, d in picks if c == only]
        if not picks:
            print(f"unknown city_id: {only}")
            return 2

    print(f"batch {len(picks)} cities…")
    for i, (cid, dist) in enumerate(picks, 1):
        print(f"[{i}/{len(picks)}] {cid} / {dist} …", flush=True)
        row = run_one(cid, dist, skip_existing=not force)
        log.setdefault("runs", []).append({**row, "at": _now()})
        _save_log(log)
        status = "SKIP" if row.get("skipped") else ("OK" if row.get("ok") else "ERR")
        print(
            f"  → {status} project={row.get('project_id')} "
            f"n={row.get('n_units')} err={row.get('error') or row.get('message') or ''}",
            flush=True,
        )

    ok_n = sum(1 for r in log["runs"] if r.get("ok"))
    bad = [r for r in log["runs"] if not r.get("ok")]
    print(f"done ok-ish={ok_n} errors={len(bad)}")
    _save_log(log)
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
