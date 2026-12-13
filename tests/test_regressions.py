"""回歸測試：匯入編號、Big5、覆蓋保護、縣市解析、樣本不足門檻。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from web import agent, jobs, projects as up  # noqa: E402

CSV = "緯度,經度,日期,事故類別,發生地點\n" + "".join(
    f"23.0{i},120.2{i},2024/0{i}/01,A2,臺南市永康區中正路{i}號\n" for i in range(1, 5)
)


def _raises(exc, fn, *a, **k) -> None:
    try:
        fn(*a, **k)
    except exc:
        return
    raise AssertionError(f"{fn.__name__} 應拋出 {exc}")


def test_import_rows():
    pid = up.create_project("測試＿回歸")["id"]
    try:
        up.import_file(pid, "accidents", CSV.encode("utf-8"), "a.csv")
        up.patch_rows(pid, "accidents", [], delete_ids=["a1"])
        up.import_file(pid, "accidents", CSV.encode("utf-8"), "a.csv")
        ids = [r["row_id"] for r in up.list_rows(pid, "accidents")]
        assert len(ids) == len(set(ids)) == 7, ids
        # 只改一列，不得少列
        assert up.patch_rows(pid, "accidents", [{"row_id": "a2", "enabled": False}])["total"] == 7

        # 覆蓋模式讀不到資料時，原資料要留著
        _raises(ValueError, up.import_file, pid, "accidents", b"x,y2\n1,2\n", "bad.csv", replace=True)
        assert len(up.list_rows(pid, "accidents")) == 7

        up.import_file(pid, "accidents", CSV.encode("cp950"), "big5.csv", replace=True)
        rows = up.list_rows(pid, "accidents")
        assert len(rows) == 4 and rows[0]["note"] == "臺南市永康區中正路1號" and rows[0]["year"] == "113"
    finally:
        up.delete_project(pid)


def test_missing_project_not_created():
    _raises(FileNotFoundError, up.patch_rows, "no_such_project", "accidents", [])
    _raises(FileNotFoundError, up.import_file, "no_such_project", "accidents", CSV.encode(), "a.csv")
    _raises(up.ProjectIdError, up.read_progress, "@@")
    assert not (up.PROJECTS / "no_such_project").exists()


def test_ready_pack_not_overwritten_by_other_district():
    """已算好的專案改算別區時要另開專案（不真的執行管線）。"""
    pid = up.create_project("測試＿已就緒", city_id="taichung", district="西屯區")["id"]
    made = [pid]
    real_ready, real_thread = up.pack_ready, jobs.threading.Thread

    class _NoThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            pass

    up.pack_ready = lambda p: p == pid
    jobs.threading.Thread = _NoThread
    try:
        other = jobs.start_city_run(city_id="taichung", district="北屯區", project_id=pid)
        made.append(other["project_id"])
        assert other["project_id"] != pid
        assert up.read_manifest(pid)["district"] == "西屯區"
        assert jobs.start_city_run(city_id="taichung", district="西屯區", project_id=pid)["project_id"] == pid
        _raises(ValueError, jobs.start_city_run, city_id="taichung", district="西屯區", project_id=pid)
    finally:
        up.pack_ready, jobs.threading.Thread = real_ready, real_thread
        jobs._JOBS.clear()
        for p in set(made):
            up.delete_project(p)


def test_city_district_parse():
    cases = {
        "切到台中市": ("taichung", None),
        "開始計算嘉義縣太保市": ("chiayi_county", "太保市"),
        "新竹縣竹北市": ("hsinchu_county", "竹北市"),
        "改善嘉義市": ("chiayi_city", None),
        "嘉義太保市": ("chiayi_county", "太保市"),
        "匯入高雄市三民區": ("kaohsiung", "三民區"),
        "新北市汐止區": ("newtaipei", "汐止區"),
    }
    for text, (cid, dist) in cases.items():
        city, got = agent._parse_city_district(text)
        assert city and (city["id"], got) == (cid, dist), (text, city, got)
    assert agent._is_bare_place("新北市汐止區") and agent._is_bare_place("汐止區")
    assert not agent._is_bare_place("改善嘉義市")


def test_calc_phrase_starts_run():
    acts = agent._import_or_run_geo("計算高雄市三民區")["ui_actions"]
    assert any(a["type"] == "start_city_run" and a["district"] == "三民區" for a in acts)
    acts = agent._import_or_run_geo("切到台中市")["ui_actions"]
    assert not any(a["type"] == "start_city_run" for a in acts)


def test_small_sample_never_recommended():
    from web.data_loader import load_bundle

    df = load_bundle()["df"]
    few = df["y_train"].fillna(0) < 5
    assert not df.loc[few, "recommend"].astype(bool).any()


def test_eval_pack_json_safe():
    from web.data_loader import _json_safe

    nan, inf = float("nan"), float("inf")
    assert _json_safe({"a": [nan, 1.5, (inf,)], "b": "x"}) == {"a": [None, 1.5, [None]], "b": "x"}


def test_district_label_matches_data():
    """切縣市不可沿用上一個行政區；未計算的區要明講目前顯示哪一區。"""
    from web import cities, server

    old_city, old_proj = cities._restore_active_payload(), up.get_active_project_id()
    try:
        up.set_active_project(None)
        cities.set_active_city("kaohsiung", allow_unready=True, district="三民區")
        assert cities.set_active_city("taichung", allow_unready=True)["district"] != "三民區"
        cities.set_active_city("tainan", district="測試不存在區")
        server.clear_bundle_cache()
        meta = server.meta()
        assert "尚未計算" in meta["pending_note"]
        assert meta["district"] != "測試不存在區"
    finally:
        up.set_active_project(old_proj)
        cities.set_active_city(
            old_city.get("city_id") or "tainan", allow_unready=True, district=old_city.get("district")
        )
        server.clear_bundle_cache()


def test_city_run_needs_district():
    """沒選行政區又沒匯入事故時，要馬上擋下來，不要開始下載整個縣市路網。"""
    before = {p["id"] for p in up.list_projects()["projects"]}
    _raises(ValueError, jobs.start_city_run, city_id="lienchiang")
    assert before == {p["id"] for p in up.list_projects()["projects"]}


def test_speed_treatment_needs_real_speed():
    """沒有速限資料或速限低於 50，不得建議速限檢討。"""
    import pandas as pd
    from pipeline.cmf_rules import pick_treatment

    row = {"y_train": 20, "eb": 5.0, "pct_pedestrian": 0, "pct_no_signal": 0, "pct_intersection": 0, "pct_night": 0,
           "pct_poor_sight": 0, "pct_motorcycle": 0, "pct_car": 0.9, "name": "測試路"}
    assert not pick_treatment(pd.Series({**row, "speed_median": 0}))["recommend"]
    assert not pick_treatment(pd.Series({**row, "speed_median": 40}))["recommend"]
    assert pick_treatment(pd.Series({**row, "speed_median": 60}))["treatment_short"].startswith("速限")


def test_visitors_do_not_share_city():
    """一位訪客切換縣市，不可改到其他訪客或伺服器的共用設定。"""
    from fastapi.testclient import TestClient
    from web import cities
    from web.server import app

    files = [p.read_bytes() if p.exists() else None for p in (cities.ACTIVE_CITY_FILE, up.ACTIVE_FILE)]
    a, b = TestClient(app), TestClient(app)
    before = b.get("/api/meta").json()
    ready = [p for p in up.list_projects()["projects"] if p.get("pack_ready")]
    if ready:
        p = ready[0]
        assert a.post("/api/projects/active", json={"project_id": p["id"]}).status_code == 200
        assert a.get("/api/meta").json()["n_segments"] != before["n_segments"]
    assert a.post("/api/cities/active", json={"city_id": "kaohsiung", "allow_unready": True}).status_code == 200
    assert a.get("/api/cities").json()["active"]["id"] == "kaohsiung"
    after = b.get("/api/meta").json()
    assert (after["city"], after["n_segments"]) == (before["city"], before["n_segments"])
    assert files == [p.read_bytes() if p.exists() else None for p in (cities.ACTIVE_CITY_FILE, up.ACTIVE_FILE)]
    bad = TestClient(app, cookies={"traffic_risk_view": "%%%"})
    assert bad.get("/api/meta").status_code == 200


def test_mixed_pack_still_serves():
    """risk 與 features 版本不一致時（部署中斷），首頁資料仍要回得來，並明講不一致。"""
    from unittest.mock import patch
    import pandas as pd
    from web import server

    real = pd.read_parquet

    def drop_some(path, *a, **k):
        d = real(path, *a, **k)
        return d.iloc[50:] if str(path).endswith("segments.parquet") else d

    server.clear_bundle_cache()
    try:
        with patch.object(pd, "read_parquet", drop_some):
            assert "版本不一致" in server.meta()["pending_note"]
    finally:
        server.clear_bundle_cache()
    assert "版本不一致" not in server.meta()["pending_note"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
