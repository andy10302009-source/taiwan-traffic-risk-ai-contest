"""背景縣市計算工作。"""

from __future__ import annotations

import threading
import traceback
import uuid
from typing import Any

from web.projects import create_project, read_progress, write_manifest, write_progress

_JOBS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()


def get_job(job_id: str) -> dict | None:
    with _LOCK:
        j = _JOBS.get(job_id)
        if not j:
            return None
        out = dict(j)
    pid = out.get("project_id")
    if pid:
        out["progress"] = read_progress(pid)
    return out


def start_city_run(
    *,
    city_id: str,
    train_years: list[str] | None = None,
    predict_year: str = "115",
    project_id: str | None = None,
    name: str | None = None,
    district: str | None = None,
) -> dict:
    from web.cities import get_city_by_id

    city = get_city_by_id(city_id)
    if not city:
        raise ValueError(f"未知縣市：{city_id}")
    if not (district or "").strip():
        from web.projects import list_rows

        if not (project_id and any(r.get("enabled") for r in list_rows(project_id, "accidents"))):
            raise ValueError("請先選一個行政區再計算。整個縣市的路網太大，會等很久。")
    train_years = [str(y) for y in (train_years or ["112", "113"])]
    predict_year = str(predict_year or "115")

    if project_id:
        from web.projects import pack_ready, read_manifest

        with _LOCK:
            busy = any(j["project_id"] == project_id and j["status"] == "running" for j in _JOBS.values())
        if busy:
            raise ValueError("此專案正在計算中，請等完成後再試")
        man = read_manifest(project_id)
        # 已算好的專案若屬於別的縣市／行政區，另開新專案，避免覆寫原成果
        if pack_ready(project_id) and (
            str(man.get("city_id") or "") != city_id or str(man.get("district") or "") != (district or "")
        ):
            project_id = None

    if project_id:
        man["type"] = "city_run"
        man["city_id"] = city_id
        man["train_years"] = train_years
        man["predict_year"] = predict_year
        man["district"] = district or ""
        man["status"] = "running"
        write_manifest(project_id, man)
        pid = project_id
    else:
        man = create_project(
            name or f"{city.get('label')}{district or ''}_計算",
            type_="city_run",
            city_id=city_id,
            train_years=train_years,
            predict_year=predict_year,
            district=district,
        )
        man["status"] = "running"
        write_manifest(man["id"], man)
        pid = man["id"]

    job_id = f"job_{uuid.uuid4().hex[:10]}"
    with _LOCK:
        _JOBS[job_id] = {
            "job_id": job_id,
            "project_id": pid,
            "city_id": city_id,
            "status": "running",
            "district": district or "",
            "error": None,
        }
    write_progress(pid, 1, "queued", "工作已排入…")

    def _run() -> None:
        try:
            from pipeline.city_run import run_city_pipeline

            run_city_pipeline(
                pid,
                city_id=city_id,
                train_years=train_years,
                predict_year=predict_year,
                district=district,
            )
            with _LOCK:
                _JOBS[job_id]["status"] = "done"
        except Exception as e:
            err = f"{e}"
            write_progress(pid, read_progress(pid).get("percent", 0), "error", err)
            try:
                from web.projects import read_manifest

                m = read_manifest(pid)
                m["status"] = "error"
                m["note"] = err[:300]
                write_manifest(pid, m)
            except Exception:
                pass
            with _LOCK:
                _JOBS[job_id]["status"] = "error"
                _JOBS[job_id]["error"] = err
                _JOBS[job_id]["trace"] = traceback.format_exc()[-800:]

    t = threading.Thread(target=_run, daemon=True, name=f"city-run-{job_id}")
    t.start()
    with _LOCK:
        _JOBS[job_id]["thread"] = True
    return {"job_id": job_id, "project_id": pid, "status": "running"}
