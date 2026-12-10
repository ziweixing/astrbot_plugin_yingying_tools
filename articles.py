"""Extract public WeChat article metadata from inbound messages and URLs."""

import json
import re
from html import unescape
from html.parser import HTMLParser

import httpx

from .rules import ARTICLE_LINK, article_from_card


def candidates(text, parts):
    items = {}
    for match in ARTICLE_LINK.finditer(text):
        item = article_from_card(match.group().rstrip("。，；"))
        if item:
            items[item["id"]] = item
    for part in parts:
        if type(part).__name__ != "Json":
            continue
        obj = getattr(part, "data", None)
        if isinstance(obj, str) and len(obj) < 65536:
            try:
                obj = json.loads(obj)
            except ValueError:
                continue
        if not isinstance(obj, dict) or not isinstance(obj.get("meta"), dict):
            continue
        for detail in obj["meta"].values():
            if not isinstance(detail, dict):
                continue
            title = detail.get("desc") or detail.get("title") or ""
            url = detail.get("qqdocurl") or detail.get("url") or detail.get("jumpUrl")
            item = article_from_card(url, title=title if isinstance(title, str) else "")
            if item:
                items[item["id"]] = item
    return tuple(items.values())


class _PageMetadata(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = {}

    def handle_starttag(self, tag, attrs):
        if tag == "meta":
            fields = dict(attrs)
            key = fields.get("property") or fields.get("name")
            content = fields.get("content")
            if key and content:
                self.values.setdefault(key, content)


def page_item(url, html):
    parser = _PageMetadata()
    parser.feed(html)
    match = re.search(r'''\b(?:var|let|const)\s+nickname\s*=\s*(["'])(.{1,160}?)\1''', html)
    publisher = unescape(match[2]) if match else parser.values.get("og:article:author", "")
    item = article_from_card(url, publisher=publisher, title=parser.values.get("og:title", ""),
                             summary=parser.values.get("og:description") or parser.values.get("description", ""))
    canonical = article_from_card(parser.values.get("og:url", ""))
    if item and canonical and canonical["publisher_id"]:
        item["id"] = canonical["id"]
        item["publisher_id"] = canonical["publisher_id"]
    if item and not item["publisher_id"]:
        match = re.search(r'''\b(?:var|let|const)\s+biz\s*=\s*(["'])([A-Za-z0-9=_-]{1,160})\1''', html)
        if match:
            item["publisher_id"] = match[2]
    if item and item["publisher"] and item["title"]:
        author = parser.values.get("author") or parser.values.get("article:author")
        if author:
            item["author"] = author[:160]
        return item
    return None


async def read_metadata(url):
    # Parse only the public WeChat article URL. Redirects and signed-in sessions are unnecessary.
    if article_from_card(url) is None:
        return None
    try:
        async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
            async with client.stream("GET", url) as response:
                if response.status_code != 200:
                    return None
                chunks = bytearray()
                async for chunk in response.aiter_bytes():
                    chunks.extend(chunk[:524288 - len(chunks)])
                    if len(chunks) == 524288:
                        break
        return page_item(url, chunks.decode("utf-8", errors="replace"))
    except httpx.HTTPError:
        return None
