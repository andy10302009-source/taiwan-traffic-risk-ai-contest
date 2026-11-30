"""γ1 階段 B 骨架：斑馬線／號誌／燈自標後微調目錄與資料卡。

正式標註 100–300 張後，把影像放入 raw/labels_stage_b/images，
YOLO 標註放 raw/labels_stage_b/labels，再執行 ultralytics 微調。
本腳本只建立資料夾與 data.yaml 範本，不宣稱已完成微調。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "raw" / "labels_stage_b"
DOCS = ROOT / "docs" / "yolo_stage_b.md"

YAML = """# 階段 B 自標類別（範本）
path: {base}
train: images
val: images
names:
  0: crosswalk
  1: traffic_signal
  2: street_light
"""


def main():
    (BASE / "images").mkdir(parents=True, exist_ok=True)
    (BASE / "labels").mkdir(parents=True, exist_ok=True)
    yml = BASE / "data.yaml"
    yml.write_text(YAML.format(base=str(BASE).replace("\\", "/")), encoding="utf-8")
    DOCS.write_text(
        """# YOLO 階段 B（斑馬線／號誌／燈）

1. 收集示範路口自拍／街景 100–300 張放入 `raw/labels_stage_b/images`
2. 用 Label Studio / Roboflow / YOLO 標註工具標三類：`crosswalk`、`traffic_signal`、`street_light`
3. 標註 txt 放入 `raw/labels_stage_b/labels`（YOLO 格式）
4. 微調指令示例：

```bash
yolo detect train data=raw/labels_stage_b/data.yaml model=models/yolov8n.pt epochs=50 imgsz=640
```

5. 授權與來源寫入 `docs/來源表.md`

**現況：** 僅完成目錄與 `data.yaml` 骨架；階段 A 預訓練人／車／機已可 Demo。
""",
        encoding="utf-8",
    )
    print("scaffold ready", BASE)


if __name__ == "__main__":
    main()
