#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""News source collection, classification, deduplication, and ranking."""

from __future__ import annotations

import hashlib
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import quote, urlparse

from content_schema import CATEGORY_BY_ID, category_priority_bonus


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
        "BBC中文",
        "https://feeds.bbci.co.uk/zhongwen/simp/rss.xml",
        "world",
    ),
    (
        "CNBC",
        "https://www.cnbc.com/id/100727362/device/rss/rss.html",
        "finance",
    ),
    (
        "德国之声中文",
        "https://rss.dw.com/xml/rss-chi-all",
        "world",
    ),
    (
        "联合早报-中国",
        "https://plink.anyfeeder.com/zaobao/realtime/china",
        "politics_policy",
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
    "bbc.com",
    "bbc.co.uk",
    "cnbc.com",
    "dw.com",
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
class CollectionResult:
    items: list[RawNews]
    source_attempts: int
    source_failures: list[str]


@dataclass(frozen=True)
class SourceEvidence:
    source_name: str
    source_url: str
    published_at: str
    source_tier: str
    report_type: str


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
    feed_url: str = ""
    report_type: str = "unknown"
    source_evidence: tuple[SourceEvidence, ...] = ()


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


def classify_report_type(title: str, summary: str, url: str) -> str:
    text = f"{title} {summary}"
    tier = source_tier(url)
    announcement_markers = (
        "公告",
        "通知",
        "意见",
        "决定",
        "批复",
        "通报",
        "受权发布",
        "规划",
        "办法",
        "条例",
    )
    repost_markers = ("转载", "转自", "据路透社报道", "据新华社报道", "援引")
    if any(marker in text for marker in repost_markers):
        return "repost"
    if "受权发布" in text:
        return "official_announcement"
    if tier == "official":
        if any(marker in text for marker in announcement_markers):
            return "official_announcement"
        return "official_media"
    return "original_report"


def source_family(source_name: str) -> str:
    return (source_name or "未知来源").split("-", 1)[0].strip()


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


def _parse_datetime_text(raw: str) -> str:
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


def _parse_datetime(node) -> str:
    atom = "{http://www.w3.org/2005/Atom}"
    return _parse_datetime_text(
        node.findtext("pubDate")
        or node.findtext(f"{atom}published")
        or node.findtext(f"{atom}updated")
        or ""
    )


def sanitize_feed_xml(xml_text: str | bytes) -> str:
    if isinstance(xml_text, bytes):
        text = xml_text.decode("utf-8", errors="ignore")
    else:
        text = str(xml_text)
    text = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", "", text)
    return re.sub(
        r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9A-Fa-f]+);)",
        "&amp;",
        text,
    )


def _fallback_tag_text(block: str, names: tuple[str, ...]) -> str:
    for name in names:
        match = re.search(
            rf"<{name}\b[^>]*>(.*?)</{name}>",
            block,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if match:
            value = re.sub(
                r"^\s*<!\[CDATA\[(.*?)\]\]>\s*$",
                r"\1",
                match.group(1).strip(),
                flags=re.DOTALL,
            )
            return unescape(value).strip()
    return ""


def parse_feed_items_fallback(
    xml_text: str,
    source_name: str,
    category_id: str,
    limit: int = 8,
    feed_url: str = "",
) -> list[RawNews]:
    blocks = re.findall(
        r"<item\b[^>]*>(.*?)</item>",
        xml_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not blocks:
        blocks = re.findall(
            r"<entry\b[^>]*>(.*?)</entry>",
            xml_text,
            flags=re.IGNORECASE | re.DOTALL,
        )
    items: list[RawNews] = []
    for block in blocks[:limit]:
        title = strip_html(_fallback_tag_text(block, ("title",)))
        link = _fallback_tag_text(block, ("link",))
        if not link:
            link_match = re.search(
                r'<link\b[^>]*href=["\']([^"\']+)["\']',
                block,
                flags=re.IGNORECASE,
            )
            link = unescape(link_match.group(1)) if link_match else ""
        summary = strip_html(
            _fallback_tag_text(block, ("description", "summary", "content"))
        )
        published_at = _parse_datetime_text(
            _fallback_tag_text(block, ("pubDate", "published", "updated"))
        )
        if not title or not link.startswith(("http://", "https://")):
            continue
        tier = source_tier(link)
        report_type = classify_report_type(title, summary, link)
        items.append(
            RawNews(
                title=title,
                summary=summary[:500],
                source_name=source_name,
                source_url=link,
                category_id=classify_news(title, summary, category_id),
                published_at=published_at,
                source_tier=tier,
                source_score=source_score(link),
                feed_url=feed_url,
                report_type=report_type,
                source_evidence=(
                    SourceEvidence(
                        source_name=source_name,
                        source_url=link,
                        published_at=published_at,
                        source_tier=tier,
                        report_type=report_type,
                    ),
                ),
            )
        )
    return items


def parse_feed_items(
    xml_text: str,
    source_name: str,
    category_id: str,
    limit: int = 8,
    feed_url: str = "",
) -> list[RawNews]:
    sanitized = sanitize_feed_xml(xml_text)
    try:
        root = ET.fromstring(sanitized)
    except ET.ParseError:
        return parse_feed_items_fallback(
            sanitized,
            source_name,
            category_id,
            limit=limit,
            feed_url=feed_url,
        )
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
        published_at = _parse_datetime(node)
        tier = source_tier(link)
        report_type = classify_report_type(title, summary, link)
        items.append(
            RawNews(
                title=title,
                summary=summary[:500],
                source_name=source_name,
                source_url=link,
                category_id=classify_news(title, summary, category_id),
                published_at=published_at,
                source_tier=tier,
                source_score=source_score(link),
                feed_url=feed_url,
                report_type=report_type,
                source_evidence=(
                    SourceEvidence(
                        source_name=source_name,
                        source_url=link,
                        published_at=published_at,
                        source_tier=tier,
                        report_type=report_type,
                    ),
                ),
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


def probe_link(url: str, timeout: int = 6) -> dict:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 Chrome/124 Safari/537.36"
        )
    }
    request_url = quote(url, safe=":/?&=%#")
    last_code = None
    for method in ("HEAD", "GET"):
        request = urllib.request.Request(
            request_url,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status_code = int(getattr(response, "status", 200))
                return {
                    "status": "ok" if status_code < 400 else "broken",
                    "status_code": status_code,
                    "final_url": response.geturl(),
                    "method": method,
                }
        except urllib.error.HTTPError as exc:
            last_code = int(exc.code)
            if exc.code in {403, 405, 429}:
                if method == "HEAD":
                    continue
                return {
                    "status": "restricted",
                    "status_code": last_code,
                    "final_url": url,
                    "method": method,
                }
            return {
                "status": "broken",
                "status_code": last_code,
                "final_url": url,
                "method": method,
            }
        except Exception:
            continue
    return {
        "status": "unknown",
        "status_code": last_code,
        "final_url": url,
        "method": "",
    }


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
                feed_url=url,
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


def _bigrams(value: str) -> set[str]:
    if len(value) < 2:
        return {value} if value else set()
    return {value[index:index + 2] for index in range(len(value) - 1)}


def is_same_event(first: RawNews, second: RawNews) -> bool:
    if first.source_url == second.source_url:
        return True
    first_title = normalize_title(first.title)
    second_title = normalize_title(second.title)
    if first_title == second_title:
        return True
    similarity = SequenceMatcher(None, first_title, second_title).ratio()
    return similarity >= 0.86


def _item_evidence(item: RawNews) -> tuple[SourceEvidence, ...]:
    if item.source_evidence:
        return item.source_evidence
    return (
        SourceEvidence(
            source_name=item.source_name,
            source_url=item.source_url,
            published_at=item.published_at,
            source_tier=item.source_tier,
            report_type=item.report_type,
        ),
    )


def _merge_evidence(
    first: RawNews,
    second: RawNews,
) -> tuple[SourceEvidence, ...]:
    evidence = list(_item_evidence(first))
    seen = {ref.source_url for ref in evidence}
    for ref in _item_evidence(second):
        if ref.source_url not in seen:
            evidence.append(ref)
            seen.add(ref.source_url)
    return tuple(evidence)


def deduplicate_news(items: list[RawNews]) -> list[RawNews]:
    ordered = sorted(
        items,
        key=lambda item: (item.source_score, item.published_at),
        reverse=True,
    )
    kept: list[RawNews] = []
    for candidate in ordered:
        duplicate_index = next(
            (
                index
                for index, existing in enumerate(kept)
                if is_same_event(existing, candidate)
            ),
            None,
        )
        if duplicate_index is None:
            kept.append(candidate)
        else:
            existing = kept[duplicate_index]
            kept[duplicate_index] = replace(
                existing,
                source_evidence=_merge_evidence(existing, candidate),
            )
    return kept


def parse_published_at(value: str) -> datetime | None:
    if not value or value == "发布时间未知":
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def filter_recent_news(
    items: list[RawNews],
    *,
    now: datetime | None = None,
    hours: int = 48,
) -> list[RawNews]:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    cutoff = current - timedelta(hours=hours)
    recent = []
    for item in items:
        published = parse_published_at(item.published_at)
        if published is not None and cutoff <= published <= current + timedelta(hours=2):
            recent.append(item)
    return recent


def _rank_score(item: RawNews) -> int:
    return item.source_score + category_priority_bonus(item.category_id)


def rank_news(
    items: list[RawNews],
    limit: int = 25,
    *,
    now: datetime | None = None,
    max_per_source: int = 8,
) -> list[RawNews]:
    unique = deduplicate_news(filter_recent_news(items, now=now))
    ordered = sorted(
        unique,
        key=lambda item: (
            _rank_score(item),
            item.source_score,
            parse_published_at(item.published_at) or datetime.min.replace(tzinfo=timezone.utc),
        ),
        reverse=True,
    )
    grouped: dict[str, list[RawNews]] = {}
    for item in ordered:
        grouped.setdefault(source_family(item.source_name), []).append(item)
    family_order = sorted(
        grouped,
        key=lambda family: (
            _rank_score(grouped[family][0]),
            grouped[family][0].source_score,
            parse_published_at(grouped[family][0].published_at)
            or datetime.min.replace(tzinfo=timezone.utc),
        ),
        reverse=True,
    )
    effective_cap = max_per_source if len(family_order) > 1 else limit
    selected: list[RawNews] = []
    source_counts: dict[str, int] = {}
    for family in family_order:
        if len(selected) >= limit:
            break
        selected.append(grouped[family][0])
        source_counts[family] = 1
    while len(selected) < limit:
        added = False
        for family in family_order:
            if len(selected) >= limit:
                break
            if source_counts.get(family, 0) >= effective_cap:
                continue
            index = source_counts.get(family, 0)
            if index >= len(grouped[family]):
                continue
            selected.append(grouped[family][index])
            source_counts[family] = index + 1
            added = True
        if not added:
            break
    return selected


def stable_news_id(item: RawNews) -> str:
    digest = hashlib.sha1(item.source_url.encode("utf-8")).hexdigest()[:8]
    return f"{item.category_id}-{digest}"


def make_news_for_test(
    title: str,
    url: str,
    source_tier: str = "unknown",
    source_name: str = "测试来源",
    published_at: str = "2026-12-01T08:00:00+08:00",
) -> RawNews:
    tier = source_tier
    report_type = classify_report_type(title, "测试摘要", url)
    return RawNews(
        title=title,
        summary="测试摘要",
        source_name=source_name,
        source_url=url,
        category_id="macro",
        published_at=published_at,
        source_tier=tier,
        source_score={"official": 100, "mainstream": 75}.get(tier, 35),
        report_type=report_type,
        source_evidence=(
            SourceEvidence(
                source_name=source_name,
                source_url=url,
                published_at=published_at,
                source_tier=tier,
                report_type=report_type,
            ),
        ),
    )
