#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""News source collection, classification, deduplication, and ranking."""

from __future__ import annotations

import hashlib
import re
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urlparse

from content_schema import CATEGORY_BY_ID


FEED_DEFINITIONS = (
    ("中国新闻网-时政", "https://www.chinanews.com.cn/rss/china.xml", "politics_policy"),
    ("中国新闻网-社会", "https://www.chinanews.com.cn/rss/society.xml", "society"),
    ("中国新闻网-国际", "https://www.chinanews.com.cn/rss/world.xml", "world"),
    ("联合早报-国际", "https://plink.anyfeeder.com/zaobao/realtime/world", "world"),
    ("IT之家", "https://www.ithome.com/rss/", "tech_ai"),
    ("36氪", "https://36kr.com/feed", "business_industry"),
    ("机器之心", "https://www.jiqizhixin.com/rss", "tech_ai"),
    ("Hacker News", "https://hnrss.org/frontpage?count=15", "tech_ai"),
    ("中国新闻网-财经", "https://www.chinanews.com.cn/rss/finance.xml", "finance"),
    (
        "财联社/华尔街见闻",
        "https://plink.anyfeeder.com/wallstreetcn/news/global",
        "finance",
    ),
)

OFFICIAL_DOMAINS = (
    "gov.cn",
    "news.cn",
    "xinhuanet.com",
    "people.com.cn",
    "cctv.com",
    "mfa.gov.cn",
    "pbc.gov.cn",
    "stats.gov.cn",
    "ndrc.gov.cn",
    "miit.gov.cn",
)
MAINSTREAM_DOMAINS = (
    "chinanews.com.cn",
    "zaobao.com",
    "caixin.com",
    "yicai.com",
    "stcn.com",
)
VERTICAL_DOMAINS = ("36kr.com", "ithome.com", "jiqizhixin.com", "huxiu.com")

CATEGORY_KEYWORDS = {
    "politics_policy": ("国务院", "政治局", "政策", "部委", "监管", "人大"),
    "world": ("美国", "俄罗斯", "欧盟", "联合国", "外交", "冲突", "国际"),
    "macro": ("GDP", "CPI", "PMI", "就业", "消费", "投资", "经济", "通胀"),
    "finance": ("央行", "银行", "证券", "基金", "债券", "汇率", "金融"),
    "tech_ai": ("AI", "人工智能", "芯片", "大模型", "算力", "机器人", "软件"),
    "business_industry": ("订单", "公司", "产业", "供应链", "汽车", "手机", "制造"),
    "energy": ("能源", "光伏", "风电", "电力", "石油", "天然气", "储能"),
    "space_defense": ("航天", "卫星", "火箭", "国防", "军事", "飞船"),
    "society": ("社会", "教育", "医疗", "交通", "灾害", "人口", "法院"),
    "health_education": ("医院", "药品", "学校", "高考", "高校", "健康"),
    "environment": ("环境", "气候", "生态", "污染", "碳排", "海洋"),
}


@dataclass(frozen=True)
class RawNews:
    title: str
    summary: str
    source_name: str
    source_url: str
    category_id: str
    published_at: str
    source_tier: str
    content_text: str = ""
    source_score: int = 0


@dataclass(frozen=True)
class CollectionResult:
    items: list[RawNews]
    source_attempts: int
    source_failures: list[str]


class ArticleTextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_paragraph = False
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "p":
            self.in_paragraph = True

    def handle_endtag(self, tag):
        if tag == "p":
            self.in_paragraph = False

    def handle_data(self, data):
        if self.in_paragraph:
            self.parts.append(data)


def strip_html(value: str) -> str:
    parser = ArticleTextParser()
    parser.feed(value or "")
    if parser.parts:
        text = " ".join(parser.parts)
    else:
        text = re.sub(r"<[^>]+>", " ", value or "")
    return re.sub(r"\s+", " ", text).strip()


def source_tier(url: str) -> str:
    host = urlparse(url).netloc.lower()
    if any(domain in host for domain in OFFICIAL_DOMAINS):
        return "official"
    if any(domain in host for domain in MAINSTREAM_DOMAINS):
        return "mainstream"
    if any(domain in host for domain in VERTICAL_DOMAINS):
        return "vertical"
    return "unknown"


def source_score(url: str) -> int:
    return {
        "official": 100,
        "mainstream": 75,
        "vertical": 55,
        "unknown": 35,
    }[source_tier(url)]


def classify_news(title: str, summary: str, category_hint: str) -> str:
    haystack = f"{title} {summary}".lower()
    scores = {}
    for category_id, keywords in CATEGORY_KEYWORDS.items():
        scores[category_id] = sum(
            1 for keyword in keywords if keyword.lower() in haystack
        )
    best_id, best_score = max(scores.items(), key=lambda item: item[1])
    if best_score > 0:
        return best_id
    return category_hint if category_hint in CATEGORY_BY_ID else "society"


def _parse_datetime(node) -> str:
    atom = "{http://www.w3.org/2005/Atom}"
    raw = (
        node.findtext("pubDate")
        or node.findtext(f"{atom}published")
        or node.findtext(f"{atom}updated")
        or ""
    )
    if not raw:
        return "发布时间未知"
    try:
        value = parsedate_to_datetime(raw)
    except (TypeError, ValueError, OverflowError):
        try:
            value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return "发布时间未知"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def parse_feed_items(
    xml_text: str,
    source_name: str,
    category_id: str,
    limit: int = 8,
) -> list[RawNews]:
    root = ET.fromstring(xml_text)
    namespace = "{http://www.w3.org/2005/Atom}"
    nodes = root.findall(".//item")
    if not nodes:
        nodes = root.findall(f".//{namespace}entry")

    items: list[RawNews] = []
    for node in nodes[:limit]:
        title = strip_html(
            node.findtext("title") or node.findtext(f"{namespace}title") or ""
        )
        link = node.findtext("link") or ""
        if not link:
            link_node = node.find(f"{namespace}link")
            link = link_node.attrib.get("href", "") if link_node is not None else ""
        summary = strip_html(
            node.findtext("description")
            or node.findtext(f"{namespace}summary")
            or ""
        )
        if not title or not link.startswith(("http://", "https://")):
            continue
        items.append(
            RawNews(
                title=title,
                summary=summary[:500],
                source_name=source_name,
                source_url=link,
                category_id=classify_news(title, summary, category_id),
                published_at=_parse_datetime(node),
                source_tier=source_tier(link),
                source_score=source_score(link),
            )
        )
    return items


def fetch_article_excerpt(url: str, timeout: int = 8) -> str:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; DailyIntelligence/1.0)"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            page = response.read(250_000).decode(charset, errors="ignore")
    except Exception:
        return ""
    parser = ArticleTextParser()
    parser.feed(page)
    text = re.sub(r"\s+", " ", " ".join(parser.parts)).strip()
    return text[:8000]


def collect_news(enrich: bool = False, limit_per_feed: int = 8) -> CollectionResult:
    collected: list[RawNews] = []
    failures: list[str] = []
    attempts = 0
    for source_name, url, category_hint in FEED_DEFINITIONS:
        attempts += 1
        try:
            request = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; DailyIntelligence/1.0)"},
            )
            with urllib.request.urlopen(request, timeout=12) as response:
                xml_text = response.read()
            entries = parse_feed_items(
                xml_text,
                source_name,
                category_hint,
                limit=limit_per_feed,
            )
            if enrich:
                entries = [
                    RawNews(
                        **{
                            **entry.__dict__,
                            "content_text": fetch_article_excerpt(entry.source_url),
                        }
                    )
                    for entry in entries
                ]
            collected.extend(entries)
        except Exception as exc:
            failures.append(f"{source_name}: {exc}")
    return CollectionResult(
        items=collected,
        source_attempts=attempts,
        source_failures=failures,
    )


def normalize_title(value: str) -> str:
    return re.sub(r"[\W_]+", "", strip_html(value)).lower()


def deduplicate_news(items: list[RawNews]) -> list[RawNews]:
    ordered = sorted(
        items,
        key=lambda item: (item.source_score, item.published_at),
        reverse=True,
    )
    kept: list[RawNews] = []
    for candidate in ordered:
        normalized = normalize_title(candidate.title)
        duplicate = False
        for existing in kept:
            existing_normalized = normalize_title(existing.title)
            if candidate.source_url == existing.source_url:
                duplicate = True
            elif normalized == existing_normalized:
                duplicate = True
            elif SequenceMatcher(None, normalized, existing_normalized).ratio() >= 0.86:
                duplicate = True
            if duplicate:
                break
        if not duplicate:
            kept.append(candidate)
    return kept


def rank_news(items: list[RawNews], limit: int = 25) -> list[RawNews]:
    unique = deduplicate_news(items)
    return sorted(
        unique,
        key=lambda item: (
            item.source_score,
            item.published_at != "发布时间未知",
            item.published_at,
        ),
        reverse=True,
    )[:limit]


def stable_news_id(item: RawNews) -> str:
    digest = hashlib.sha1(item.source_url.encode("utf-8")).hexdigest()[:8]
    return f"{item.category_id}-{digest}"


def make_news_for_test(
    title: str,
    url: str,
    source_tier: str = "unknown",
) -> RawNews:
    return RawNews(
        title=title,
        summary="测试摘要",
        source_name="测试来源",
        source_url=url,
        category_id="macro",
        published_at="2026-12-01T08:00:00+08:00",
        source_tier=source_tier,
        source_score={"official": 100, "mainstream": 75}.get(source_tier, 35),
    )
