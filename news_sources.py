#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""News source collection, classification, deduplication, and ranking."""

from __future__ import annotations

import hashlib
import json
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import quote, urlparse

from content_schema import CATEGORY_BY_ID, category_priority_bonus


FEED_DEFINITIONS = (
    # 官方一手政策源（中国政府网 JSON + 美联储官方 RSS）
    ("中国政府网-最新政策", "https://www.gov.cn/zhengce/zuixin/ZUIXINZHENGCE.json", "politics_policy"),
    ("美联储-官方发布", "https://www.federalreserve.gov/feeds/press_all.xml", "finance"),
    # 国内主流时政财经与即时宏观解读
    ("中国新闻网-时政", "https://www.chinanews.com.cn/rss/china.xml", "politics_policy"),
    ("中国新闻网-财经", "https://www.chinanews.com.cn/rss/finance.xml", "finance"),
    ("中国新闻网-国际", "https://www.chinanews.com.cn/rss/world.xml", "world"),
    ("华尔街见闻-要闻", "https://api-one-wscn.awtmt.com/apiv1/content/information-flow?channel=global&limit=10&accept=article", "macro"),
    ("华尔街见闻-宏观", "https://api-one-wscn.awtmt.com/apiv1/content/information-flow?channel=macro&limit=8&accept=article", "macro"),
    # 国际顶级通讯社、深度媒体与政策智库
    ("路透社-全球", "https://news.google.com/rss/search?q=site:reuters.com+when:2d&hl=en-US&gl=US&ceid=US:en", "world"),
    ("路透社-政策与经济", "https://news.google.com/rss/search?q=site:reuters.com+(policy+OR+economy+OR+AI+OR+China+OR+Fed+OR+tariff)+when:2d&hl=en-US&gl=US&ceid=US:en", "macro"),
    ("纽约时报中文", "https://cn.nytimes.com/rss/", "world"),
    ("布鲁金斯学会", "https://www.brookings.edu/feed/", "politics_policy"),
    ("CSIS战略研究", "https://www.csis.org/analysis/feed", "politics_policy"),
    ("联合早报-中国", "https://plink.anyfeeder.com/zaobao/realtime/china", "politics_policy"),
    ("联合早报-国际", "https://plink.anyfeeder.com/zaobao/realtime/world", "world"),
    ("CNBC", "https://www.cnbc.com/id/100727362/device/rss/rss.html", "finance"),
    ("CNBC-Tech", "https://www.cnbc.com/id/19854910/device/rss/rss.html", "tech_ai"),
    ("CNBC-Economy", "https://www.cnbc.com/id/20910258/device/rss/rss.html", "macro"),
    ("BBC中文", "https://feeds.bbci.co.uk/zhongwen/simp/rss.xml", "world"),
    ("德国之声中文", "https://rss.dw.com/xml/rss-chi-all", "world"),
    # 科技与产业垂直源
    ("量子位", "https://www.qbitai.com/feed", "tech_ai"),
    ("爱范儿", "https://www.ifanr.com/feed", "business_industry"),
    ("IT之家", "https://www.ithome.com/rss/", "tech_ai"),
    ("TechCrunch", "https://techcrunch.com/feed/", "tech_ai"),
    ("Wired-AI", "https://www.wired.com/feed/tag/ai/latest/rss", "tech_ai"),
    ("Hacker News", "https://hnrss.org/frontpage?count=15", "tech_ai"),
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
    "federalreserve.gov",
    "sec.gov",
    "whitehouse.gov",
    "europa.eu",
)
MAINSTREAM_DOMAINS = (
    "reuters.com",
    "news.google.com",
    "nytimes.com",
    "brookings.edu",
    "csis.org",
    "wallstreetcn.com",
    "chinanews.com.cn",
    "zaobao.com",
    "caixin.com",
    "yicai.com",
    "stcn.com",
    "bbc.com",
    "bbc.co.uk",
    "cnbc.com",
    "dw.com",
    "techcrunch.com",
    "wired.com",
)
VERTICAL_DOMAINS = (
    "qbitai.com",
    "ifanr.com",
    "sspai.com",
    "36kr.com",
    "ithome.com",
    "jiqizhixin.com",
    "huxiu.com",
)

ROUTINE_NOISE_PATTERNS = (
    re.compile(r"(?:开展|进行)\s*\d+(?:\.\d+)?\s*亿元.*逆回购"),
    re.compile(r"人民币对美元中间价报\s*\d"),
    re.compile(r"一图读懂|图解|圖解|图集|圖集|图赏|微视频|新思想引领新征程|两岸新发现"),
    re.compile(r"(?:发布会|發布會|新品|新机).*定档|定档\s*\d+\s*月\s*\d+\s*日|又有新机|真机曝光|跑分曝光|开启预售"),
    re.compile(r"塔罗牌|塔羅牌|星座|运势|運勢|寻宝活动|为回忆买单|冷资源.*热动能|冬季花展|doomscrolling|Widget Guy", re.IGNORECASE),
    re.compile(r"见闻早餐|华尔街见闻早餐|盘前必读|收评[:：]|早盘[:：]|午评[:：]|龙虎榜|涨停复盘"),
)
NOISE_OVERRIDE_MARKERS = ("降息", "降准", "历史新高", "历史新低", "暴跌", "暴涨", "崩盘", "突破")
EVENT_STOP_WORDS = {
    "中国", "美国", "全球", "最新", "报道", "表示", "宣布", "发布",
    "消息", "称将", "今年", "近日", "日前", "今天", "昨日", "回应",
}
# Cross-language entity canonicalization for Chinese <-> English cross-source corroboration
CROSS_LANG_ENTITY_GROUPS = (
    ("trump", ("trump", "特朗普", "川普")),
    ("iran", ("iran", "iranian", "伊朗")),
    ("israel", ("israel", "israeli", "以色列")),
    ("china", ("china", "chinese", "beijing", "中国", "中方", "北京")),
    ("usa", ("united states", "u.s.", "us ", "washington", "美国", "美军", "美方", "白宫")),
    ("fed", ("federal reserve", "powell", "美联储", "鲍威尔")),
    ("tariff", ("tariff", "tariffs", "关税")),
    ("airstrike", ("airstrike", "airstrikes", "strike", "strikes", "空袭", "打击")),
    ("oil", ("oil", "crude", "energy", "opec", "油价", "石油", "原油", "能源")),
    ("nvidia", ("nvidia", "英伟达", "黄仁勋")),
    ("openai", ("openai", "chatgpt", "codex")),
    ("anthropic", ("anthropic", "claude")),
    ("musk", ("musk", "xai", "grok", "spacex", "马斯克", "擎天柱", "optimus")),
    ("tesla", ("tesla", "特斯拉")),
    ("apple", ("apple", "iphone", "苹果")),
    ("google", ("google", "alphabet", "gemini", "谷歌")),
    ("microsoft", ("microsoft", "微软")),
    ("meta", ("meta", "facebook")),
    ("huawei", ("huawei", "华为")),
    ("tsmc", ("tsmc", "台积电")),
    ("evergrande", ("evergrande", "恒大")),
    ("country_garden", ("country garden", "碧桂园")),
    ("bankruptcy", ("bankrupt", "bankruptcy", "insolvency", "破产", "清算")),
    ("ai", ("artificial intelligence", "ai ", " ai", "人工智能", "大模型")),
    ("chip", ("chip", "chips", "semiconductor", "gpu", "芯片", "半导体", "算力")),
    ("auto", ("auto", "autos", "car", "cars", "vehicle", "vehicles", "ev ", "汽车", "网联汽车", "联网汽车", "电动车")),
    ("ban", ("ban", "bans", "prohibit", "sanction", "sanctions", "禁令", "禁止", "制裁", "封杀")),
    ("law", ("bill", "act", "legislation", "law", "draft", "regulation", "法案", "立法", "草案", "条例", "安全法")),
    ("congress", ("congress", "senate", "house", "democrat", "democrats", "国会", "众议院", "参议院", "民主党")),
    ("russia", ("russia", "russian", "putin", "俄罗斯", "俄方", "普京")),
    ("ukraine", ("ukraine", "ukrainian", "乌克兰")),
    ("canada", ("canada", "canadian", "加拿大")),
    ("eu", ("european union", "brussels", "欧盟", "欧洲")),
    ("japan", ("japan", "japanese", "boj", "日本", "日央行")),
    ("new_york", ("new york", "raise act", "纽约", "纽约州")),
    ("cuba", ("cuba", "havana", "古巴")),
    ("taiwan", ("taiwan", "台湾", "台海")),
    ("rate", ("interest rate", "rate cut", "rate hike", "利率", "降息", "加息")),
    ("debt", ("debt", "bond", "treasury", "deficit", "债务", "外债", "美债", "国债", "赤字")),
    ("robot", ("robot", "robots", "humanoid", "机器人", "人形机器人")),
)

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
        "vertical": 64,
        "unknown": 40,
    }[source_tier(url)]


def is_noise_news(title: str, summary: str = "") -> bool:
    text = f"{title or ''} {summary or ''}"
    if any(marker in text for marker in NOISE_OVERRIDE_MARKERS):
        return False
    return any(pattern.search(text) for pattern in ROUTINE_NOISE_PATTERNS)


def filter_noise_news(items: list[RawNews]) -> list[RawNews]:
    return [
        item for item in items
        if not is_noise_news(item.title, item.summary)
    ]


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


def _keyword_matches(keyword: str, haystack: str) -> bool:
    kw = keyword.lower()
    if kw.isascii():
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", haystack))
    return kw in haystack


def classify_news(title: str, summary: str, category_hint: str) -> str:
    haystack = f"{title} {summary}".lower()
    scores = {}
    for category_id, keywords in CATEGORY_KEYWORDS.items():
        scores[category_id] = sum(
            1 for keyword in keywords if _keyword_matches(keyword, haystack)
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


def parse_gov_cn_policies(
    json_text: str | bytes,
    source_name: str,
    category_id: str,
    limit: int = 8,
    feed_url: str = "",
) -> list[RawNews]:
    if isinstance(json_text, bytes):
        text = json_text.decode("utf-8-sig", errors="ignore")
    else:
        text = str(json_text).lstrip("\ufeff")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, list):
        return []
    items: list[RawNews] = []
    for entry in payload[:limit]:
        if not isinstance(entry, dict):
            continue
        title = strip_html(str(entry.get("TITLE") or ""))
        link = str(entry.get("URL") or "").strip()
        if not title or not link.startswith(("http://", "https://")):
            continue
        sub = strip_html(str(entry.get("SUB_TITLE") or ""))
        summary = sub or title
        raw_date = str(entry.get("DOCRELPUBTIME") or entry.get("PUBTIME") or "").strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date):
            published_at = f"{raw_date}T08:00:00+08:00"
        else:
            published_at = _parse_datetime_text(raw_date)
        tier = source_tier(link)
        report_type = "official_announcement"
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


def parse_wallstreetcn_items(
    json_text: str | bytes,
    source_name: str,
    category_id: str,
    limit: int = 8,
    feed_url: str = "",
) -> list[RawNews]:
    if isinstance(json_text, bytes):
        text = json_text.decode("utf-8", errors="ignore")
    else:
        text = str(json_text)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return []
    raw_items = (payload.get("data") or {}).get("items", []) if isinstance(payload, dict) else []
    items: list[RawNews] = []
    for entry in raw_items[:limit]:
        if not isinstance(entry, dict):
            continue
        res = entry.get("resource") if isinstance(entry.get("resource"), dict) else entry
        title = strip_html(str(res.get("title") or ""))
        link = str(res.get("uri") or res.get("url") or "").strip()
        if not title or not link.startswith(("http://", "https://")):
            continue
        summary = strip_html(str(res.get("content_short") or res.get("content_text") or ""))
        ts = res.get("display_time")
        if isinstance(ts, (int, float)) and ts > 0:
            published_at = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
        else:
            published_at = "发布时间未知"
        tier = source_tier(link)
        report_type = classify_report_type(title, summary, link)
        items.append(
            RawNews(
                title=title,
                summary=(summary or title)[:500],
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


def enrich_news_items(
    items: list[RawNews],
    *,
    max_workers: int = 8,
) -> list[RawNews]:
    """Concurrently fetch article excerpts for selected candidates only."""
    if not items:
        return []

    def _enrich_one(entry: RawNews) -> RawNews:
        if entry.content_text:
            return entry
        excerpt = fetch_article_excerpt(entry.source_url)
        if not excerpt:
            return entry
        return replace(entry, content_text=excerpt)

    with ThreadPoolExecutor(max_workers=min(max_workers, len(items))) as executor:
        return list(executor.map(_enrich_one, items))


def collect_news(
    enrich: bool = False,
    limit_per_feed: int = 8,
    *,
    max_workers: int = 8,
) -> CollectionResult:
    collected: list[RawNews] = []
    failures: list[str] = []
    attempts = len(FEED_DEFINITIONS)

    def _fetch_feed(feed_spec: tuple[str, str, str]) -> tuple[list[RawNews], str | None]:
        source_name, url, category_hint = feed_spec
        try:
            request = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"},
            )
            with urllib.request.urlopen(request, timeout=12) as response:
                raw_payload = response.read()
            if "gov.cn" in url and url.endswith(".json"):
                entries = parse_gov_cn_policies(
                    raw_payload,
                    source_name,
                    category_hint,
                    limit=limit_per_feed,
                    feed_url=url,
                )
            elif "api-one-wscn.awtmt.com" in url:
                entries = parse_wallstreetcn_items(
                    raw_payload,
                    source_name,
                    category_hint,
                    limit=limit_per_feed,
                    feed_url=url,
                )
            else:
                entries = parse_feed_items(
                    raw_payload,
                    source_name,
                    category_hint,
                    limit=limit_per_feed,
                    feed_url=url,
                )
            return entries, None
        except Exception as exc:
            return [], f"{source_name}: {exc}"

    with ThreadPoolExecutor(max_workers=min(max_workers, max(1, attempts))) as executor:
        for entries, err in executor.map(_fetch_feed, FEED_DEFINITIONS):
            if err:
                failures.append(err)
            else:
                collected.extend(entries)

    if enrich and collected:
        collected = enrich_news_items(collected, max_workers=max_workers)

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


def _event_tokens(value: str) -> set[str]:
    text = strip_html(value or "").lower()
    latin = {
        tok for tok in re.findall(r"[a-z0-9]{3,}", text)
        if tok not in {"the", "and", "for", "with", "from", "that", "this", "says", "will"}
    }
    cjk_only = "".join(re.findall(r"[\u4e00-\u9fff]+", text))
    cjk_grams = {
        cjk_only[i : i + 2]
        for i in range(max(0, len(cjk_only) - 1))
        if cjk_only[i : i + 2] not in EVENT_STOP_WORDS
    }
    return latin | cjk_grams


def canonical_event_entities(value: str) -> set[str]:
    text = f" {strip_html(value or '').lower()} "
    found: set[str] = set()
    for canonical, aliases in CROSS_LANG_ENTITY_GROUPS:
        for alias in aliases:
            if alias.isascii():
                if alias.startswith(" ") or alias.endswith(" "):
                    if alias in text:
                        found.add(canonical)
                        break
                elif re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", text):
                    found.add(canonical)
                    break
            elif alias in text:
                found.add(canonical)
                break
    return found


def is_same_event(first: RawNews, second: RawNews) -> bool:
    if first.source_url == second.source_url:
        return True
    first_title = normalize_title(first.title)
    second_title = normalize_title(second.title)
    if first_title == second_title:
        return True
    similarity = SequenceMatcher(None, first_title, second_title).ratio()
    if similarity >= 0.82:
        return True
    first_tokens = _event_tokens(first.title)
    second_tokens = _event_tokens(second.title)
    if first_tokens and second_tokens:
        shared = len(first_tokens & second_tokens)
        overlap = shared / min(len(first_tokens), len(second_tokens))
        if shared >= 4 and overlap >= 0.48:
            return True
    # Cross-language entity match (e.g. CNBC English + Zaobao/WSCN Chinese covering same event)
    e1 = canonical_event_entities(f"{first.title} {first.summary[:120]}")
    e2 = canonical_event_entities(f"{second.title} {second.summary[:120]}")
    shared_entities = e1 & e2
    broad_only = {"china", "usa", "ai", "law", "rate"}
    specific_shared = shared_entities - broad_only
    if len(shared_entities) >= 3 and len(specific_shared) >= 1:
        # Ensure strong topical overlap, not just two generic China/US articles
        if len(shared_entities) >= 4 or (len(shared_entities) / max(1, min(len(e1), len(e2))) >= 0.6):
            return True
    return False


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
    official_cutoff = current - timedelta(hours=max(hours, 96))
    recent = []
    for item in items:
        published = parse_published_at(item.published_at)
        item_cutoff = official_cutoff if item.source_tier == "official" else cutoff
        if published is not None and item_cutoff <= published <= current + timedelta(hours=2):
            recent.append(item)
    return recent


def _corroboration_family_count(item: RawNews) -> int:
    refs = _item_evidence(item)
    return len({source_family(ref.source_name) for ref in refs})


def _rank_score(item: RawNews) -> int:
    score = item.source_score + category_priority_bonus(item.category_id)
    if item.source_tier == "official":
        score += 10
    families = _corroboration_family_count(item)
    if families >= 2:
        score += min(24, 12 + (families - 2) * 6)
    return score


def rank_news(
    items: list[RawNews],
    limit: int = 25,
    *,
    now: datetime | None = None,
    max_per_source: int = 4,
) -> list[RawNews]:
    recent = filter_recent_news(items, now=now)
    cleaned = filter_noise_news(recent)
    pool = cleaned if cleaned else recent
    unique = deduplicate_news(pool)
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
    category_cap = max(4, limit // 3) if len({i.category_id for i in ordered}) > 2 else limit
    selected: list[RawNews] = []
    seen_urls: set[str] = set()
    source_counts: dict[str, int] = {}
    category_counts: dict[str, int] = {}

    def can_add(candidate: RawNews, *, family_cap: int = effective_cap, enforce_cat: bool = True) -> bool:
        if candidate.source_url in seen_urls:
            return False
        fam = source_family(candidate.source_name)
        if source_counts.get(fam, 0) >= family_cap:
            return False
        if enforce_cat and category_counts.get(candidate.category_id, 0) >= category_cap:
            return False
        return True

    def add_item(candidate: RawNews) -> None:
        fam = source_family(candidate.source_name)
        selected.append(candidate)
        seen_urls.add(candidate.source_url)
        source_counts[fam] = source_counts.get(fam, 0) + 1
        category_counts[candidate.category_id] = category_counts.get(candidate.category_id, 0) + 1

    # Reserve diverse tech & business floor (at most 2 per source family in this pass)
    tech_biz_target = min(max(2, limit // 4), len(ordered))
    tech_biz_items = [
        item for item in ordered
        if item.category_id in {"tech_ai", "business_industry", "energy"}
    ]
    for item in tech_biz_items:
        if len(selected) >= tech_biz_target or len(selected) >= limit:
            break
        if can_add(item, family_cap=min(2, effective_cap)):
            add_item(item)

    # Round-robin across all source families respecting category balance
    for enforce_cat in (True, False):
        while len(selected) < limit:
            added = False
            for family in family_order:
                if len(selected) >= limit:
                    break
                next_item = next(
                    (item for item in grouped[family] if can_add(item, enforce_cat=enforce_cat)),
                    None,
                )
                if next_item is None:
                    continue
                add_item(next_item)
                added = True
            if not added:
                break

    selected.sort(
        key=lambda item: (
            _rank_score(item),
            item.source_score,
            parse_published_at(item.published_at) or datetime.min.replace(tzinfo=timezone.utc),
        ),
        reverse=True,
    )
    return selected[:limit]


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
