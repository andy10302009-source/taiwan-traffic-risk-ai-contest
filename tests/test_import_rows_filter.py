"""驗證匯入列篩選／刪除擬合與錯誤訊息（不依賴地圖）。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from web import projects as up  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures"


def _assert(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def main() -> None:
    proj = up.create_project("測試＿匯入篩選刪除", type_="import_overlay")
    pid = proj["id"]
    try:
        acc_bytes = (FIX / "import_filter_accidents.csv").read_bytes()
        cons_bytes = (FIX / "import_filter_construction.csv").read_bytes()

        acc_imp = up.import_file(pid, "accidents", acc_bytes, "import_filter_accidents.csv", replace=True)
        cons_imp = up.import_file(pid, "construction", cons_bytes, "import_filter_construction.csv", replace=True)

        _assert(acc_imp["added"] >= 6, f"事故應成功匯入至少 6 筆，got {acc_imp['added']}")
        _assert(acc_imp["skipped"] >= 2, f"事故應略過無效座標列，got skipped={acc_imp['skipped']}")
        _assert(cons_imp["added"] >= 4, f"施工應成功匯入至少 4 筆，got {cons_imp['added']}")
        _assert(cons_imp["skipped"] >= 1, f"施工應略過無效座標，got skipped={cons_imp['skipped']}")

        errs = up.read_import_errors(pid)
        _assert(len(errs.get("errors") or []) >= 1, "應寫入 last_import_errors.json")
        _assert(errs.get("kind") == "construction", "最後一次匯入錯誤應為施工")

        rows = up.list_rows(pid, "accidents")
        fit_ids = up.filter_row_ids(pid, "accidents", fit_or_test=True)
        err_ids = up.filter_row_ids(pid, "accidents", error_marked=True)
        issue_ids = up.filter_row_ids(pid, "accidents", has_issues=True)
        dup_ids = up.filter_row_ids(pid, "accidents", duplicates_only=True)
        year114 = up.filter_row_ids(pid, "accidents", year="114")
        dist = up.filter_row_ids(pid, "accidents", district="中山區")

        _assert(len(fit_ids) >= 1, f"應偵測擬合／測試列，got {fit_ids}")
        _assert(len(err_ids) >= 1, f"應偵測錯誤訊息標記，got {err_ids}")
        _assert(len(issue_ids) >= len(fit_ids), "有問題列應包含擬合列")
        _assert(len(dup_ids) >= 2, f"重複座標至少 2 筆，got {dup_ids}")
        _assert(len(year114) >= 1, "年份篩選應有效")
        _assert(len(dist) >= 1, "行政區篩選應有效")
        _assert(any(r.get("is_fit_or_test") for r in rows), "list_rows 應標記 is_fit_or_test")

        before = len(up.list_rows(pid, "accidents"))
        up.patch_rows(pid, "accidents", [], delete_ids=fit_ids)
        after_fit = len(up.list_rows(pid, "accidents"))
        _assert(after_fit == before - len(fit_ids), "刪除擬合列後筆數應減少")
        _assert(len(up.filter_row_ids(pid, "accidents", fit_or_test=True)) == 0, "擬合列應已清空")

        err_left = up.filter_row_ids(pid, "accidents", error_marked=True)
        up.patch_rows(pid, "accidents", [], delete_ids=err_left)
        _assert(len(up.filter_row_ids(pid, "accidents", error_marked=True)) == 0, "錯誤標記列應已刪除")

        cons_fit = up.filter_row_ids(pid, "construction", fit_or_test=True)
        _assert(len(cons_fit) >= 1, f"施工應有測試假資料，got {cons_fit}")
        up.patch_rows(pid, "construction", [], delete_ids=cons_fit)
        _assert(len(up.filter_row_ids(pid, "construction", fit_or_test=True)) == 0, "施工擬合列應已刪除")

        cons_issues = up.filter_row_ids(pid, "construction", has_issues=True)
        if cons_issues:
            up.patch_rows(pid, "construction", [], delete_ids=cons_issues)
        _assert(len(up.filter_row_ids(pid, "construction", has_issues=True)) == 0, "施工問題列應可刪除")

        cleared = up.clear_import_errors(pid)
        _assert(cleared.get("ok") is True, "清空錯誤訊息應成功")
        _assert(up.read_import_errors(pid).get("errors") == [], "錯誤訊息應已清空")

        # disable / enable
        remain = up.list_rows(pid, "accidents")
        if remain:
            rid = remain[0]["row_id"]
            up.patch_rows(pid, "accidents", [{"row_id": rid, "enabled": False}])
            off = up.filter_row_ids(pid, "accidents", enabled="0")
            _assert(rid in off, "停用篩選應有效")
            up.patch_rows(pid, "accidents", [{"row_id": rid, "enabled": True}])
            on = up.filter_row_ids(pid, "accidents", enabled="1")
            _assert(rid in on, "啟用篩選應有效")

        print("PASS test_import_rows_filter")
        print(
            f"  accidents added={acc_imp['added']} skipped={acc_imp['skipped']} | "
            f"construction added={cons_imp['added']} skipped={cons_imp['skipped']}"
        )
        print(f"  fit/err/dup filters + delete + clear_import_errors OK (project {pid})")
    finally:
        try:
            up.delete_project(pid)
        except Exception as e:
            print(f"cleanup warn: {e}")


if __name__ == "__main__":
    main()
