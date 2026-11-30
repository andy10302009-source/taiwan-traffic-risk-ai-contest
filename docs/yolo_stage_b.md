# YOLO 階段 B（斑馬線／號誌／燈）

1. 收集示範路口自拍／街景 100–300 張放入 `raw/labels_stage_b/images`
2. 用 Label Studio / Roboflow / YOLO 標註工具標三類：`crosswalk`、`traffic_signal`、`street_light`
3. 標註 txt 放入 `raw/labels_stage_b/labels`（YOLO 格式）
4. 微調指令示例：

```bash
yolo detect train data=raw/labels_stage_b/data.yaml model=models/yolov8n.pt epochs=50 imgsz=640
```

5. 授權與來源寫入 `docs/來源表.md`

**現況：** 僅完成目錄與 `data.yaml` 骨架；階段 A 預訓練人／車／機已可 Demo。
