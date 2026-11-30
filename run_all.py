"""一鍵重跑永康管線（可跳過已存在且 --skip-existing）。"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PY = sys.executable

STEPS = [
    ("01", "notebooks/01_dedup_tainan.py", "clean/cases_tainan.parquet"),
    ("02", "notebooks/02_osm_snap.py", "clean/cases_snapped.parquet"),
    ("03", "notebooks/03_features.py", "features/segment_features.parquet"),
    ("04", "notebooks/04_models_capture.py", "risk/risk_table.parquet"),
    ("05", "notebooks/05_cmf_budget.py", "risk/segment_cards.json"),
    ("06", "notebooks/06_yolo_infer.py", "features/video_features.csv"),
    ("06b", "notebooks/06b_yolo_stage_b_scaffold.py", "raw/labels_stage_b/data.yaml"),
    ("07", "notebooks/07_sklearn_align.py", "risk/sklearn_align.json"),
    ("08", "notebooks/08_field_survey.py", "risk/field_survey.csv"),
    ("09", "notebooks/09_export_geojson_schools.py", "features/segments.geojson"),
    ("10", "notebooks/10_shap_importance.py", "risk/feature_importance.json"),
    ("11", "notebooks/11_export_static_map.py", "submit/demo_map.html"),
    ("12", "notebooks/12_fake_traffic_demo.py", "risk/fake_traffic_demo.json"),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", default="01", help="起始步驟 id，如 04")
    ap.add_argument("--only", default="", help="只跑某步驟，如 06")
    ap.add_argument("--skip-existing", action="store_true")
    args = ap.parse_args()

    for sid, script, artifact in STEPS:
        if args.only and sid != args.only:
            continue
        if not args.only and sid < args.start:
            continue
        art = ROOT / artifact
        if args.skip_existing and art.exists():
            print(f"[skip] {sid} {artifact} exists")
            continue
        print(f"[run] {sid} {script}")
        r = subprocess.run([PY, str(ROOT / script)], cwd=str(ROOT))
        if r.returncode != 0:
            print(f"[fail] {sid} exit={r.returncode}")
            sys.exit(r.returncode)
    print("done. UI: uvicorn web.server:app --host 0.0.0.0 --port 8000")


if __name__ == "__main__":
    main()
