"""公開路口監視直播入口（YouTube 等公開來源，示意／非官方 API）。"""

from __future__ import annotations

# 來源為公開 YouTube 24H 路口拼貼直播（影像多來自各縣市交通局公開畫面之再播）
# video_id 若失效，頁面仍可手動貼連結；長時監看會寫模擬通報。
PUBLIC_LIVES: list[dict] = [
    {
        "id": "taipei_main",
        "title": "台北市重要路口即時影像（24H）",
        "city": "台北市",
        "districts": "全市拼貼",
        "platform": "youtube",
        "video_id": "oxM2E0SBITA",
        "url": "https://www.youtube.com/watch?v=oxM2E0SBITA",
        "note": "公開直播｜每隔約 1–2 分鐘切換路口｜來源標示為各縣市交通局公開影像",
        "watchable": True,
    },
    {
        "id": "taipei_songshan",
        "title": "台北市松山／大同／南港重要路口",
        "city": "台北市",
        "districts": "松山、大同、南港",
        "platform": "youtube",
        "video_id": "lGwSl6BjLUc",
        "url": "https://www.youtube.com/watch?v=lGwSl6BjLUc",
        "note": "公開直播｜拼貼輪播",
        "watchable": True,
    },
    {
        "id": "taipei_zhongzheng",
        "title": "台北市中正／中山重要路口",
        "city": "台北市",
        "districts": "中正、中山",
        "platform": "youtube",
        "video_id": "NsmN4Y6k8jA",
        "url": "https://www.youtube.com/watch?v=NsmN4Y6k8jA",
        "note": "公開直播｜約每分鐘切換路口",
        "watchable": True,
    },
    {
        "id": "taipei_live_alt",
        "title": "Taipei 路口即時（備援入口）",
        "city": "台北市",
        "districts": "全市",
        "platform": "youtube",
        "video_id": "GFcw2olI8Sg",
        "url": "https://www.youtube.com/live/GFcw2olI8Sg",
        "note": "公開直播入口（若離線請改選上方其他片）",
        "watchable": True,
    },
]


def list_public_lives() -> list[dict]:
    return [dict(x) for x in PUBLIC_LIVES]


def get_public_live(live_id: str) -> dict | None:
    for item in PUBLIC_LIVES:
        if item["id"] == live_id:
            return dict(item)
    return None
