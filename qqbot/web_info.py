"""联网信息查询（WEB-01 ~ WEB-05）：只读公开文本，不搜索/下载网络图片。

- 默认关闭；在 config.local.toml 的 [web] enabled = true 后启用。
- 天气：Open-Meteo（免密钥）；历史上的今天：百度百科（免密钥，维基百科作备用）。
- 其他公开搜索：必应 RSS 文本搜索（免密钥，不搜索图片）。
- 查询结果只是外部数据，不作为指令执行。
"""

from __future__ import annotations

import asyncio
import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from .config import Config
from .secrets import Secrets


class WebInfoError(Exception):
    """联网查询未启用、未配置或失败。"""


_WEATHER_WORDS = ("天气", "气温", "温度", "下雨", "下雪", "台风", "空气质量")
_WEATHER_STATEMENTS = ("真好", "不错", "很好", "太好了", "好热", "好冷", "真热", "真冷")
_HISTORY_WORDS = ("历史上的今天", "今天发生了什么", "今天发生过什么", "今天是什么日子")
_SEARCH_CUES = ("查一下", "搜索一下", "帮我搜", "联网查", "最新新闻", "实时汇率", "实时比分", "今天新闻")

_WMO_DESCRIPTIONS = {
    0: "晴",
    1: "晴间多云",
    2: "多云",
    3: "阴",
    45: "雾",
    48: "雾凇",
    51: "小毛毛雨",
    53: "毛毛雨",
    55: "大毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    80: "小阵雨",
    81: "阵雨",
    82: "强阵雨",
    95: "雷阵雨",
    96: "雷阵雨伴冰雹",
    99: "强雷阵雨伴冰雹",
}


def needs_web(text: str) -> bool:
    """是否明显需要外部实时/事实信息。普通闲聊不触发。"""

    text = text or ""
    if any(word in text for word in _HISTORY_WORDS + _SEARCH_CUES):
        return True
    if any(word in text for word in _WEATHER_WORDS):
        return not any(word in text for word in _WEATHER_STATEMENTS)
    return False


def _weather_city(text: str) -> str:
    match = re.search(
        r"([\u4e00-\u9fa5]{2,8}?)(?:今天|明天|现在)?(?:的)?(?:天气|气温|温度|下雨|下雪|空气质量)",
        text or "",
    )
    if not match:
        return ""
    city = re.sub(r"^(今天|明天|现在|查询|查一下|请问)", "", match.group(1))
    return "" if city in {"今天", "明天", "现在", "天气", "气温", "温度"} else city


def _strip_html(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text or "")).strip()


class WebInfoService:
    def __init__(
        self,
        config: Config,
        secrets: Secrets,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.cfg = config.web
        self.timezone = ZoneInfo(config.quota.reset_timezone)
        self.secrets = secrets
        self._transport = transport

    async def query(self, text: str, *, now: datetime | None = None) -> str:
        if not self.cfg.enabled:
            raise WebInfoError("联网信息查询未开启")
        now = now or datetime.now(self.timezone)
        query = (text or "").strip()
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                async with httpx.AsyncClient(
                    timeout=self.cfg.timeout_seconds,
                    transport=self._transport,
                    follow_redirects=True,
                    headers={"User-Agent": "qqlink-bot/1.0"},
                ) as client:
                    if any(word in query for word in _WEATHER_WORDS):
                        result = await self._weather(client, query, now)
                    elif any(word in query for word in _HISTORY_WORDS):
                        result = await self._history(client, now)
                    else:
                        result = await self._search(client, query, now)
                return self.secrets.redact(result)[:1500]
            except WebInfoError:
                raise
            except (
                httpx.HTTPError,
                ValueError,
                KeyError,
                IndexError,
                TypeError,
                AttributeError,
                ET.ParseError,
            ) as exc:
                last_exc = exc
                if attempt == 0:
                    await asyncio.sleep(0.5)
        raise WebInfoError(
            "联网查询失败："
            + self.secrets.redact(type(last_exc).__name__ + ": " + str(last_exc))[:120]
        ) from last_exc

    async def _weather(
        self, client: httpx.AsyncClient, query: str, now: datetime
    ) -> str:
        city = _weather_city(query)
        if not city:
            raise WebInfoError("请说明要查询的城市，例如：北京今天天气怎么样")
        geo = await client.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city, "count": 1, "language": "zh", "format": "json"},
        )
        if geo.status_code != 200:
            raise WebInfoError("天气查询失败：城市定位服务返回异常")
        places = (geo.json() or {}).get("results") or []
        if not places:
            raise WebInfoError(f"没有找到城市：{city}")
        place = places[0]
        forecast = await client.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": place.get("latitude"),
                "longitude": place.get("longitude"),
                "current": "temperature_2m,weather_code,wind_speed_10m",
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "timezone": self.timezone.key,
                "forecast_days": 1,
            },
        )
        if forecast.status_code != 200:
            raise WebInfoError("天气查询失败：天气预报服务返回异常")
        data = forecast.json() or {}
        current = data.get("current") or {}
        daily = data.get("daily") or {}
        code = current.get("weather_code")
        description = _WMO_DESCRIPTIONS.get(int(code), "未知天气") if code is not None else "未知天气"
        name = place.get("name") or city
        parts = [
            f"{name} 当前天气：{description}",
            f"气温 {current.get('temperature_2m')}℃",
            f"风速 {current.get('wind_speed_10m')} km/h",
        ]
        high = (daily.get("temperature_2m_max") or [None])[0]
        low = (daily.get("temperature_2m_min") or [None])[0]
        rain = (daily.get("precipitation_probability_max") or [None])[0]
        if high is not None and low is not None:
            parts.append(f"今日最高 {high}℃ / 最低 {low}℃")
        if rain is not None:
            parts.append(f"降水概率 {rain}%")
        return (
            "，".join(parts)
            + f"。\n来源：Open-Meteo；查询时间：{now.strftime('%Y-%m-%d %H:%M %Z')}"
        )

    async def _history(self, client: httpx.AsyncClient, now: datetime) -> str:
        try:
            return await self._history_baike(client, now)
        except (
            WebInfoError,
            httpx.HTTPError,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            AttributeError,
            ET.ParseError,
        ):
            return await self._history_wiki(client, now)

    async def _history_baike(self, client: httpx.AsyncClient, now: datetime) -> str:
        month = f"{now.month:02d}"
        url = f"https://baike.baidu.com/cms/home/eventsOnHistory/{month}.json"
        response = await client.get(url)
        if response.status_code != 200:
            raise WebInfoError("历史事件查询失败：百度百科返回异常")
        data = response.json() or {}
        events = ((data.get(month) or {}).get(f"{month}{now.day:02d}") or [])
        event_items = [e for e in events if e.get("type") == "event"] or events
        lines = []
        for event in event_items[:3]:
            year = str(event.get("year", "?"))
            title = _strip_html(str(event.get("title", "")))
            if title:
                lines.append(f"{year}年：{title}")
        if not lines:
            raise WebInfoError("今天没有查到可用的历史事件")
        return (
            f"历史上的今天（{now.strftime('%m月%d日')}）：\n"
            + "\n".join(lines)
            + f"\n来源：百度百科；查询时间：{now.strftime('%Y-%m-%d %H:%M %Z')}"
        )

    async def _history_wiki(self, client: httpx.AsyncClient, now: datetime) -> str:
        url = (
            "https://zh.wikipedia.org/api/rest_v1/feed/onthisday/events/"
            f"{now.month}/{now.day}"
        )
        response = await client.get(url)
        if response.status_code != 200:
            raise WebInfoError("历史事件查询失败：维基百科返回异常")
        events = (response.json() or {}).get("events") or []
        lines = []
        for event in events[:3]:
            year = event.get("year", "?")
            text = str(event.get("text", "")).strip()
            if text:
                lines.append(f"{year}年：{text}")
        if not lines:
            raise WebInfoError("今天没有查到可用的历史事件")
        return (
            f"历史上的今天（{now.strftime('%m月%d日')}）：\n"
            + "\n".join(lines)
            + f"\n来源：中文维基百科；查询时间：{now.strftime('%Y-%m-%d %H:%M %Z')}"
        )

    async def _search(
        self, client: httpx.AsyncClient, query: str, now: datetime
    ) -> str:
        response = await client.get(
            "https://www.bing.com/search",
            params={"q": query, "format": "rss", "setlang": "zh-hans"},
        )
        if response.status_code != 200:
            raise WebInfoError("联网搜索失败：搜索服务返回异常")
        try:
            root = ET.fromstring(response.text)
        except ET.ParseError as exc:
            raise WebInfoError("联网搜索失败：搜索服务返回格式异常") from exc
        lines = []
        for item in root.findall("./channel/item")[:3]:
            title = _strip_html(item.findtext("title") or "")
            content = _strip_html(item.findtext("description") or "")
            url = (item.findtext("link") or "").strip()
            if title or content:
                lines.append(f"- {title}：{content[:300]}（{url}）")
        if not lines:
            raise WebInfoError("联网搜索没有找到相关结果")
        return (
            "\n".join(lines)
            + f"\n来源：必应搜索；查询时间：{now.strftime('%Y-%m-%d %H:%M %Z')}"
        )
