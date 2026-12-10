"""Data format shared by natural-language commands and the rule runner."""

import re
from datetime import datetime, time, timedelta, tzinfo
from html import unescape
from typing import Annotated, Literal
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


class ToolError(ValueError):
    """A user-actionable error rather than an internal exception."""


class StrictData(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


ShortText = Annotated[str, Field(min_length=1, max_length=160)]


class ArticleTrigger(StrictData):
    kind: Literal["article"]
    source: Annotated[str, Field(min_length=1, max_length=1200)]
    publisher: ShortText
    keyword: ShortText | None = None


class WeeklyTrigger(StrictData):
    kind: Literal["weekly"]
    weekday: int = Field(ge=1, le=7, strict=True)
    at: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


class Save(StrictData):
    kind: Literal["save"]
    bucket: ShortText = "收藏"


class Summarize(StrictData):
    kind: Literal["summarize"]
    bucket: ShortText = "收藏"


class Send(StrictData):
    kind: Literal["send"]
    target: Annotated[str, Field(min_length=1, max_length=1200)]
    label: ShortText | None = None


class Rule(StrictData):
    title: ShortText
    trigger: Annotated[ArticleTrigger | WeeklyTrigger, Field(discriminator="kind")]
    actions: tuple[Annotated[Save | Summarize | Send, Field(discriminator="kind")], ...] = Field(
        min_length=1, max_length=2
    )

    @model_validator(mode="after")
    def supported_steps(self):
        steps = tuple(action.kind for action in self.actions)
        if isinstance(self.trigger, ArticleTrigger):
            valid = {("save",), ("send",), ("save", "send")}
        else:
            valid = {("summarize", "send")}
        if steps not in valid:
            raise ValueError("此触发方式不能使用这组动作")
        return self

    @classmethod
    def parse(cls, value):
        try:
            return cls.model_validate(value)
        except ValidationError as error:
            raise ToolError("委托缺少必要的信息，或时间、动作格式不正确。") from error


def next_weekly(trigger: WeeklyTrigger, now_ms: int, zone: tzinfo) -> int:
    now = datetime.fromtimestamp(now_ms / 1000, zone)
    day = now.date() + timedelta(days=(trigger.weekday - now.isoweekday()) % 7)
    due = datetime.combine(day, time.fromisoformat(trigger.at), zone)
    if due <= now:
        due += timedelta(days=7)
    return int(due.timestamp() * 1000)


def week_start(due_ms: int, zone: tzinfo) -> int:
    due = datetime.fromtimestamp(due_ms / 1000, zone)
    day = due.date() - timedelta(days=due.weekday())
    return int(datetime.combine(day, time(), zone).timestamp() * 1000)


ARTICLE_LINK = re.compile(r"https://mp\.weixin\.qq\.com/(?:s(?:/|\?)?)[^\s<>\"“”'）)】]*")


def article_from_card(url: str, *, title: str = "", publisher: str = "", summary: str = "") -> dict | None:
    """Normalize a WeChat article from an inbound card or a pasted URL."""
    if not isinstance(url, str) or len(url) > 2048:
        return None
    url = unescape(url.strip()).rstrip("。，；")
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc != "mp.weixin.qq.com":
        return None
    query = parse_qs(parts.query)
    biz = query.get("__biz", [""])[0]
    mid = query.get("mid", [""])[0]
    index = query.get("idx", ["1"])[0]
    if parts.path == "/s" and biz and mid and index.isdigit():
        content_id = f"wechat:{biz}:{mid}:{index}"
    elif re.fullmatch(r"/s/[A-Za-z0-9_-]+", parts.path):
        content_id = "wechat:" + parts.path[3:]
    else:
        return None
    return {
        "id": content_id,
        "url": url,
        "title": title.strip()[:256],
        "publisher": publisher.strip()[:160],
        "publisher_id": biz[:160],
        "summary": summary.strip()[:500],
        "coverage": "标题和简介" if title.strip() and summary.strip() else "标题" if title.strip() else "链接",
    }


def article_matches(trigger: ArticleTrigger, item: dict) -> bool:
    publisher = trigger.publisher.casefold()
    identities = (item["publisher"].casefold(), item["publisher_id"].casefold())
    return publisher in identities and (
        not trigger.keyword or trigger.keyword.casefold() in item["title"].casefold()
    )
