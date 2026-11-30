"""Tick72：訓練年 holdout 114，避免 y_train 洩漏。"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_holdout_fit_years():
    train_years = ["112", "113", "114"]
    predict_year = "115"
    label_years_for_holdout = {"114"}
    train_years_fit = [y for y in train_years if y not in label_years_for_holdout or predict_year == y]
    train_leak_holdout = [y for y in train_years if y in label_years_for_holdout and y != predict_year]
    assert train_years_fit == ["112", "113"]
    assert train_leak_holdout == ["114"]
    yc = {"112": 10, "113": 8, "114": 5, "115": 0}
    y_train = sum(yc.get(y, 0) for y in train_years_fit)
    y_leaked = sum(yc.get(y, 0) for y in train_years)
    assert y_train == 18
    assert y_leaked == 23


def test_defaults_exclude_114():
    src = (ROOT / "pipeline" / "city_run.py").read_text(encoding="utf-8")
    assert 'train_years or ["112", "113"]' in src
    js = (ROOT / "static" / "js" / "agent.js").read_text(encoding="utf-8")
    assert 'id="ty114"' in js
    assert 'id="ty114" checked' not in js
    server = (ROOT / "web" / "server.py").read_text(encoding="utf-8")
    # API 預設也不該再塞 114 進訓練
    assert 'default_factory=lambda: ["112", "113"]' in server
    projects = (ROOT / "web" / "projects.py").read_text(encoding="utf-8")
    assert 'train_years or ["112", "113"]' in projects
    assert 'train_years or ["112", "113", "114"]' not in projects


if __name__ == "__main__":
    test_holdout_fit_years()
    test_defaults_exclude_114()
    print("PASS test_train_holdout114")
