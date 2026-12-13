"""每位訪客各自的縣市／專案選擇（存在瀏覽器 cookie）。

以前選擇寫在伺服器的共用檔，外網任何一個人切換縣市，所有人的地圖和資料都會跟著跳。
網頁請求只讀寫自己的 cookie；沒有網頁請求時（腳本、背景工作）仍用原本的共用檔。
"""

from __future__ import annotations

import base64
import json
from contextvars import ContextVar
from http.cookies import CookieError, SimpleCookie

COOKIE = "traffic_risk_view"
MAX_AGE = 60 * 60 * 24 * 30

_STATE: ContextVar[dict | None] = ContextVar("traffic_risk_visitor", default=None)


def state() -> dict | None:
    """目前請求的訪客狀態；不在網頁請求中則為 None。"""
    return _STATE.get()


def selection() -> dict | None:
    """訪客自己選過的縣市／行政區／專案；沒選過或不在請求中則為 None。"""
    s = _STATE.get()
    return s["sel"] if s else None


def update(**values) -> bool:
    """寫入訪客的選擇。回傳 False 表示不在網頁請求中，呼叫端應改寫共用檔。"""
    s = _STATE.get()
    if s is None:
        return False
    s["sel"] = {**(s["sel"] or {}), **values}
    s["dirty"] = True
    s.pop("pack_key", None)
    return True


def _decode(header: str) -> dict | None:
    try:
        jar = SimpleCookie(header)
        raw = jar[COOKIE].value
        data = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8"))
    except (KeyError, ValueError, CookieError):
        return None
    if not isinstance(data, dict):
        return None
    out = {k: v[:80] for k, v in data.items() if k in {"city_id", "district", "project_id"} and isinstance(v, str)}
    return out or None


def _encode(sel: dict) -> str:
    raw = json.dumps({k: v for k, v in sel.items() if v}, ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


class VisitorMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        s: dict = {"sel": _decode(headers.get(b"cookie", "")), "dirty": False}
        token = _STATE.set(s)

        async def send_with_cookie(message):
            if message["type"] == "http.response.start" and s["dirty"]:
                value = (
                    f"{COOKIE}={_encode(s['sel'] or {})}; Path=/; "
                    f"Max-Age={MAX_AGE}; SameSite=Lax; HttpOnly"
                )
                if headers.get(b"x-forwarded-proto") == "https" or scope.get("scheme") == "https":
                    value += "; Secure"
                message = {
                    **message,
                    "headers": [*message.get("headers", []), (b"set-cookie", value.encode("latin-1"))],
                }
            await send(message)

        try:
            await self.app(scope, receive, send_with_cookie)
        finally:
            _STATE.reset(token)
