#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
每日热点简报自动化清洗与静态页生成脚本（零第三方依赖）
支持：链接清洗、重复度质检、配额兜底、Top 3 速览、深色模式、localStorage 已读追踪、一键复制、前端实时热更新
"""

import argparse
import json
import re
import shutil
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta
from html import escape
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from content_schema import CATEGORIES

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "spm", "from", "isappinstalled", "share_token", "vd_source",
}

CANONICAL_SECTIONS = {
    item["id"]: item["name"]
    for item in CATEGORIES
}

PWA_ICON_SIZES = (192, 512)

PWA_MANIFEST = {
    "name": "每日热点简报",
    "short_name": "每日热点",
    "description": "每天自动更新的五类热点简报",
    "lang": "zh-CN",
    "id": "./",
    "start_url": "./",
    "scope": "./",
    "display": "standalone",
    "background_color": "#f8f9fa",
    "theme_color": "#2563eb",
    "icons": [
        {
            "src": f"./icon-{size}.png",
            "sizes": f"{size}x{size}",
            "type": "image/png",
            "purpose": purpose,
        }
        for size in PWA_ICON_SIZES
        for purpose in ("any", "maskable")
    ],
}

SERVICE_WORKER = """const CACHE_NAME = "daily-brief-v13";
const SHELL = ["./", "./index.html", "./manifest.webmanifest", "./icon-192.png", "./icon-512.png"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  if (event.request.method !== "GET") return;
  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin) return;

  event.respondWith(
    fetch(event.request)
      .then((response) => {
        const copy = response.clone();
        caches.open(CACHE_NAME).then((cache) => cache.put(event.request, copy));
        return response;
      })
      .catch(async () => {
        return (await caches.match(event.request)) || (await caches.match("./index.html"));
      })
  );
});
"""


def write_pwa_assets(output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "manifest.webmanifest").write_text(
        json.dumps(PWA_MANIFEST, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (output_dir / "sw.js").write_text(SERVICE_WORKER, encoding="utf-8")

    asset_dir = Path(__file__).resolve().parent / "assets"
    for size in PWA_ICON_SIZES:
        source = asset_dir / f"icon-{size}.png"
        if source.exists():
            shutil.copy2(source, output_dir / source.name)


def clean_url(url: str, verify_https: bool = False) -> str:
    if not url:
        return ""
    url = url.strip()
    url = re.sub(r"^https?://[^/]*?big5[^/]*/gate/big5/", "https://", url, flags=re.IGNORECASE)
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    parsed = urlparse(url)
    clean_query = [
        (k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in TRACKING_PARAMS
    ]
    url = urlunparse(parsed._replace(query=urlencode(clean_query)))

    if url.startswith("http://"):
        https_url = "https://" + url[len("http://"):]
        if not verify_https:
            return https_url
        try:
            req = urllib.request.Request(https_url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=3) as resp:
                if resp.status < 400:
                    return https_url
        except (urllib.error.URLError, TimeoutError, ValueError):
            pass
    return url


def check_title_summary_overlap(title: str, summary: str) -> dict:
    t = re.sub(r"[^\w\u4e00-\u9fff]", "", title)
    s = re.sub(r"[^\w\u4e00-\u9fff]", "", summary)
    prefix_repeat = len(t) >= 6 and s.startswith(t[:6])
    t_chars = set(t)
    overlap_ratio = len(t_chars & set(s)) / max(len(t_chars), 1)
    return {
        "is_redundant": prefix_repeat or overlap_ratio > 0.72,
        "prefix_repeat": prefix_repeat,
        "overlap_ratio": round(overlap_ratio, 2),
    }


def build_focus_items(data: dict, limit: int = 5) -> list[dict]:
    sections = data.get("sections", [])
    all_items = [
        item
        for section in sections
        for item in section.get("items", [])
    ]
    by_id = {item.get("id"): item for item in all_items if item.get("id")}
    selected = []
    selected_ids = set()

    for top_item in data.get("top_3", []):
        item_id = top_item.get("ref_id")
        if item_id in by_id and item_id not in selected_ids:
            selected.append(by_id[item_id])
            selected_ids.add(item_id)

    for item in all_items:
        if len(selected) >= limit:
            break
        if item.get("importance") == "high" and item.get("id") not in selected_ids:
            selected.append(item)
            selected_ids.add(item.get("id"))

    for item in all_items:
        if len(selected) >= limit:
            break
        if item.get("id") not in selected_ids:
            selected.append(item)
            selected_ids.add(item.get("id"))

    return selected[:limit]


def find_chain_trigger_item(chain: dict, focus_items: list[dict], all_items: list[dict]) -> dict | None:
    by_id = {item.get("id"): item for item in all_items if item.get("id")}
    referenced = by_id.get(chain.get("news_ref_id"))
    if referenced:
        return referenced

    chain_name = str(chain.get("chain_name") or chain.get("title") or "").lower()
    terms = set(re.findall(r"[a-z0-9]{2,}", chain_name))
    chinese_text = re.sub(r"(产业链|供应链|产业|链|与|和|及|的)", " ", chain_name)
    chinese_parts = [
        part for part in re.split(r"[\s/、，,。.·-]+", chinese_text)
        if len(part) >= 2
    ]
    terms.update(chinese_parts)
    for part in chinese_parts:
        if re.fullmatch(r"[\u4e00-\u9fff]{2,}", part):
            for size in (2, 3):
                terms.update(
                    part[index:index + size]
                    for index in range(len(part) - size + 1)
                )

    focus_ids = {item.get("id") for item in focus_items}
    candidates = list(focus_items) + [
        item for item in all_items if item.get("id") not in focus_ids
    ]
    best_item = None
    best_score = 0
    for item in candidates:
        haystack = f"{item.get('title', '')} {item.get('summary', '')}".lower()
        score = sum(len(term) for term in terms if term in haystack)
        if score > best_score:
            best_item = item
            best_score = score
    return best_item if best_score >= 2 else None


def scrub_ratio_claims(value: str) -> str:
    text = str(value or "")
    text = re.sub(r"\d+(?:\.\d+)?\s*%", "具体比例未披露", text)
    text = re.sub(r"百分之[0-9一二三四五六七八九十百千]+", "具体比例未披露", text)
    return text


def clean_and_validate(data: dict, verify_https: bool = False) -> tuple[dict, list[str]]:
    warnings = []
    top3_ids = {item.get("ref_id") for item in data.get("top_3", []) if item.get("ref_id")}
    all_items = []

    for sec in data.get("sections", []):
        sec_id = sec.get("id", "").strip()
        if sec_id in CANONICAL_SECTIONS:
            sec["name"] = CANONICAL_SECTIONS[sec_id]

        for idx, item in enumerate(sec.get("items", []), start=1):
            item["id"] = item.get("id") or f"{sec_id}-{idx:02d}"
            item["title"] = item.get("title", "").strip()
            item["summary"] = item.get("summary", "").strip()
            item["impact"] = item.get("impact", "").strip()
            item["source_name"] = item.get("source_name", "原文").strip()
            item["url"] = clean_url(item.get("url", ""), verify_https=verify_https)
            item["importance"] = "high" if item.get("importance") == "high" else "normal"

            qa = check_title_summary_overlap(item["title"], item["summary"])
            if qa["is_redundant"]:
                warnings.append(
                    f"[摘要重复告警] {item['id']}《{item['title']}》"
                    f"(前缀重复={qa['prefix_repeat']}, 重合率={qa['overlap_ratio']})"
                )
            all_items.append(item)

    high_items = [it for it in all_items if it["importance"] == "high"]
    if len(high_items) > 5:
        kept = 0
        for it in sorted(high_items, key=lambda x: x["id"] not in top3_ids):
            if kept < 5:
                kept += 1
            else:
                it["importance"] = "normal"
        warnings.append("[配额修正] high 条目超过 5 条，已自动降级多余条目。")
    elif len(high_items) == 0 and top3_ids:
        for it in all_items:
            if it["id"] in top3_ids:
                it["importance"] = "high"
        warnings.append("[配额修正] 原数据无 high 条目，已自动提权 top_3 对应条目。")

    tz_cn = timezone(timedelta(hours=8))
    now_cn = datetime.now(tz_cn)
    data.setdefault("date", now_cn.strftime("%Y-%m-%d"))
    data["updated_at"] = now_cn.strftime("%H:%M")
    data["version"] = int(time.time())
    data["focus_items"] = build_focus_items(data)

    chain = data.get("industry_chain")
    if isinstance(chain, dict):
        core_nodes = chain.get("core_nodes")
        if isinstance(core_nodes, list):
            chain["core_nodes"] = core_nodes[:3]
            for node in chain["core_nodes"]:
                for field in (
                    "node_title", "summary", "business_model", "moat_and_power",
                    "representative_players", "news_catalyst",
                    "plain_explanation",
                ):
                    if field in node:
                        node[field] = scrub_ratio_claims(node[field])

        macro = chain.get("macro_overview")
        if isinstance(macro, dict):
            for field in (
                "nature",
                "profit_pool",
                "profit_pool_plain",
                "key_kpi",
                "key_kpi_plain",
                "expectation_gap",
            ):
                if field in macro:
                    macro[field] = scrub_ratio_claims(macro[field])

        takeaway = chain.get("cognitive_takeaway")
        if isinstance(takeaway, dict):
            for field in ("tag", "insight"):
                if field in takeaway:
                    takeaway[field] = scrub_ratio_claims(takeaway[field])

        trigger_item = find_chain_trigger_item(chain, data["focus_items"], all_items)
        if trigger_item:
            chain.setdefault("news_title", trigger_item.get("title", ""))
            chain.setdefault("source_name", trigger_item.get("source_name", "原文"))
            chain.setdefault("source_url", trigger_item.get("url", ""))
    return data, warnings


def get_focus_items(data: dict, limit: int = 5) -> list[dict]:
    focus_items = data.get("focus_items")
    if isinstance(focus_items, list) and focus_items:
        return focus_items[:limit]

    all_items = [
        item
        for section in data.get("sections", [])
        for item in section.get("items", [])
    ]
    return all_items[:limit]


def get_all_news_items(data: dict) -> list[dict]:
    items = data.get("news_items")
    if isinstance(items, list) and items:
        return items
    return [
        item
        for section in data.get("sections", [])
        for item in section.get("items", [])
    ]


def render_static_top_events(data: dict) -> str:
    events = data.get("top_events", [])
    if not isinstance(events, list) or not events:
        return ""
    all_items = get_all_news_items(data)
    tag_classes = {
        "实质落地": "is-landed",
        "博弈升温": "is-rising",
        "情绪嘴炮": "is-talk",
    }
    cards = []
    for index, event in enumerate(events[:5], start=1):
        if not isinstance(event, dict):
            continue
        title = event.get("event_title")
        tag = str(event.get("signal_tag", ""))
        if _is_placeholder_content(title) or tag not in tag_classes:
            continue
        source_links = []
        for source_id in event.get("source_ids", []):
            try:
                source_index = int(source_id) - 1
            except (TypeError, ValueError):
                continue
            if not 0 <= source_index < len(all_items):
                continue
            source = all_items[source_index]
            source_url = source.get("source_url") or source.get("url") or ""
            source_name = source.get("source_name", "原文")
            source_links.append(
                f'<a href="{escape(str(source_url), quote=True)}" target="_blank" '
                f'rel="noopener noreferrer">#{source_index + 1} '
                f'{escape(str(source_name), quote=True)}</a>'
                if source_url else
                f'<span>#{source_index + 1} {escape(str(source_name), quote=True)}</span>'
            )
        fields = (
            ("发生了什么", "delta"),
            ("为什么会发生", "why_it_happened"),
            ("和普通人有什么关系", "impact"),
            ("接下来看什么", "watch_next"),
        )
        field_html = "".join(
            f'<div class="signal-field"><span>{label}</span>'
            f'<p>{escape(str(event.get(key, "")), quote=True)}</p></div>'
            for label, key in fields
            if not _is_placeholder_content(event.get(key))
        )
        cards.append(
            f"""
            <article class="signal-card {tag_classes[tag]}">
              <div class="signal-card-head">
                <span class="signal-index">{index:02d}</span>
              </div>
              <h3>{escape(str(title), quote=True)}</h3>
              <div class="signal-fields">{field_html}</div>
              <details class="signal-detail">
                <summary>判断依据与盲区</summary>
                <p><b>信号类型</b>{escape(tag, quote=True)}</p>
                {f'<p><b>报道盲区</b>{escape(str(event.get("blindspot")), quote=True)}</p>' if not _is_placeholder_content(event.get("blindspot")) else ""}
                <div class="signal-sources">{''.join(source_links)}</div>
              </details>
            </article>"""
        )
    if not cards:
        return ""
    folded_count = len(data.get("folded_ids", []))
    folded = (
        f'<span>其余 {folded_count} 条已放在完整列表中</span>'
        if folded_count else ""
    )
    return f"""
      <section class="signal-section" aria-label="今日 Top 5 信号">
        <div class="signal-heading">
          <div><h2>今日 Top 5 信号</h2><p>先看变化，再决定是否深挖</p></div>
          {folded}
        </div>
        <div class="signal-grid">{''.join(cards)}</div>
      </section>"""


def wrap_advanced_section(title: str, body: str) -> str:
    if not body:
        return ""
    return f"""
      <details class="advanced-section">
        <summary>{escape(title, quote=True)}</summary>
        <div class="advanced-body">{body}</div>
      </details>"""


def render_static_focus(focus_items: list[dict]) -> str:
    if not focus_items:
        return ""

    items = "".join(
        f"""
        <article class="focus-item">
          <span class="focus-rank">0{index} · {"重点" if index <= 3 else "跟进"}</span>
          <h3>{escape(str(item.get("title", "")), quote=True)}</h3>
          <p>{escape(str(item.get("summary", "")), quote=True)}</p>
          {f'<p><strong>为什么值得看：</strong>{escape(str(item.get("impact", "")), quote=True)}</p>' if item.get("impact") and not _is_placeholder_content(item.get("impact")) else ""}
          <a class="src-link" href="{escape(str(item.get("url") or item.get("source_url", "")), quote=True)}"
             rel="noopener noreferrer" target="_blank">查看{escape(str(item.get("source_name", "原文")), quote=True)}原文 ↗</a>
        </article>"""
        for index, item in enumerate(focus_items, start=1)
    )
    return f"""
      <section class="focus-card" aria-label="今日优先阅读">
        <div class="focus-label">先看这 {len(focus_items)} 条 · 其余新闻已折叠</div>
        <div class="focus-list">{items}
        </div>
      </section>"""


SCORE_LABELS = {
    "news_importance": "新闻重要性",
    "reliability": "信息可靠性",
    "long_term_impact": "长期影响力",
    "business_value": "商业价值",
    "follow_up_value": "后续关注价值",
}

CONTENT_LABELS = {
    "facts": "事实",
    "inferences": "推断",
    "forecasts": "预测",
    "unverified": "无法核实",
}


def _json_display(value) -> str:
    if isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False, indent=2)
    return escape(text, quote=True).replace("\n", "<br>")


PLACEHOLDER_VALUES = (
    "无法判断",
    "尚未核实",
    "目前无法判断",
    "目前无法核实",
)


def _is_placeholder_content(value) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        text = value.strip()
        normalized = text.rstrip("。.!！？ ")
        if not text or normalized in PLACEHOLDER_VALUES:
            return True
        return text.startswith(
            ("本次素材未提供", "本次素材未说明", "模型未提供")
        )
    if isinstance(value, (list, tuple)):
        return not value or all(_is_placeholder_content(item) for item in value)
    if isinstance(value, dict):
        return not value or all(
            _is_placeholder_content(item) for item in value.values()
        )
    return False


DEEP_VALUE_LABELS = {
    "text": "内容",
    "summary": "概述",
    "description": "说明",
    "role": "作用",
    "judgment": "判断",
    "evidence": "依据",
    "uncertainty": "不确定性",
    "entity": "对象",
    "reason": "原因",
}

DRIVEN_LABELS = {
    "actual_order": "已获实际订单",
    "potential_opportunity": "潜在业务机会",
    "concept_related": "仅概念关联",
    "pressure": "承压",
}

CLAIM_LABELS = {
    "verified_fact": "已证实事实",
    "public_support": "公开资料支持",
    "reasonable_inference": "合理推测",
    "unverified": "尚待验证",
}

RELATIONSHIP_LABELS = {
    "actual_business": "真实业务关系",
    "concept_only": "仅概念关联",
    "unclear": "关系尚不明确",
}


def _render_evidence_links(urls) -> str:
    if not isinstance(urls, list):
        return ""
    links = []
    for index, url in enumerate(urls, start=1):
        safe_url = escape(str(url), quote=True)
        parsed = urlparse(str(url))
        label = f"{parsed.netloc}{parsed.path}"[:78] or f"证据{index}"
        label = escape(label, quote=True)
        links.append(
            f'<a href="{safe_url}" target="_blank" rel="noopener noreferrer">'
            f"{label}</a>"
        )
    return f'<div class="evidence-links">{"".join(links)}</div>' if links else ""


def _render_claim_evidence(value) -> str:
    if not isinstance(value, list):
        return _deep_nested_display(value)
    cards = []
    for item in value:
        if not isinstance(item, dict):
            continue
        classification = str(item.get("classification", "unverified"))
        label = CLAIM_LABELS.get(classification, "尚待验证")
        claim_html = (
            f'<strong>{_deep_nested_display(item.get("claim", ""))}</strong>'
            if not _is_placeholder_content(item.get("claim"))
            else ""
        )
        explanation_html = (
            f'<p>{_deep_nested_display(item.get("explanation", ""))}</p>'
            if not _is_placeholder_content(item.get("explanation"))
            else ""
        )
        links_html = _render_evidence_links(item.get("evidence_urls", []))
        if not claim_html and not explanation_html and not links_html:
            continue
        cards.append(
            '<article class="evidence-card">'
            f'<span class="evidence-badge is-{escape(classification, quote=True)}">'
            f"{escape(label, quote=True)}</span>"
            f"{claim_html}"
            f"{explanation_html}"
            f"{links_html}"
            "</article>"
        )
    return (
        f'<div class="evidence-list">{"".join(cards)}</div>'
        if cards else '<span class="deep-empty">暂无证据记录</span>'
    )


def _render_analysis_sections(value) -> str:
    if not isinstance(value, list):
        return _deep_nested_display(value)
    cards = []
    for item in value:
        if not isinstance(item, dict):
            continue
        content = item.get("content", "尚未核实")
        if _is_placeholder_content(content):
            continue
        cards.append(
            '<article class="analysis-section-card">'
            f'<h5>{_deep_nested_display(item.get("title", "分析"))}</h5>'
            f'<p>{_deep_nested_display(content)}</p>'
            f'{_render_evidence_links(item.get("evidence_urls", []))}'
            "</article>"
        )
    return f'<div class="analysis-section-list">{"".join(cards)}</div>'


def _render_counter_evidence(value) -> str:
    if not isinstance(value, list):
        return _deep_nested_display(value)
    if not value:
        return '<span class="deep-empty">暂未发现相反证据，仍需继续观察。</span>'
    cards = []
    for item in value:
        if not isinstance(item, dict):
            continue
        claim_html = (
            f'<strong>{_deep_nested_display(item.get("claim", ""))}</strong>'
            if not _is_placeholder_content(item.get("claim"))
            else ""
        )
        explanation_html = (
            f'<p>{_deep_nested_display(item.get("explanation", ""))}</p>'
            if not _is_placeholder_content(item.get("explanation"))
            else ""
        )
        links_html = _render_evidence_links(item.get("evidence_urls", []))
        if not claim_html and not explanation_html and not links_html:
            continue
        cards.append(
            '<article class="counter-card">'
            f"{claim_html}"
            f"{explanation_html}"
            f"{links_html}"
            "</article>"
        )
    return f'<div class="counter-list">{"".join(cards)}</div>'


def _render_enterprise_roles(value) -> str:
    if not isinstance(value, list):
        return _deep_nested_display(value)
    if not value:
        return '<span class="deep-empty">本次新闻未识别出可直接核验的企业关系。</span>'
    cards = []
    for item in value:
        if not isinstance(item, dict):
            continue
        relationship = str(item.get("relationship", "unclear"))
        relationship_label = RELATIONSHIP_LABELS.get(
            relationship,
            "关系尚不明确",
        )
        financial_status = item.get("financial_status")
        financial_label = (
            "公开财务数据"
            if financial_status == "supported"
            else "财务数据尚未核实"
        )
        financial_html = ""
        if not _is_placeholder_content(item.get("financial_data")):
            financial_html = (
                f'<p><b>{escape(financial_label, quote=True)}</b>'
                f'{_deep_nested_display(item.get("financial_data", ""))}</p>'
            )
        role_html = (
            f'<p><b>链条位置</b>{_deep_nested_display(item.get("role", ""))}</p>'
            if not _is_placeholder_content(item.get("role"))
            else ""
        )
        evidence_html = (
            f'<p><b>公开依据</b>{_deep_nested_display(item.get("public_evidence", ""))}</p>'
            if not _is_placeholder_content(item.get("public_evidence"))
            else ""
        )
        cards.append(
            '<article class="enterprise-card">'
            '<div class="enterprise-head">'
            f'<strong>{_deep_nested_display(item.get("company", "未命名企业"))}</strong>'
            f'<span class="relationship-badge is-{escape(relationship, quote=True)}">'
            f"{escape(relationship_label, quote=True)}</span>"
            "</div>"
            f"{role_html}"
            f"{evidence_html}"
            f"{financial_html}"
            f'{_render_evidence_links(item.get("evidence_urls", []))}'
            "</article>"
        )
    return f'<div class="enterprise-list">{"".join(cards)}</div>'


def _deep_nested_display(value) -> str:
    if _is_placeholder_content(value):
        return ""
    if isinstance(value, str):
        return escape(value, quote=True).replace("\n", "<br>")
    if isinstance(value, (int, float, bool)):
        return escape(str(value), quote=True)
    if isinstance(value, list):
        return "".join(
            f'<div class="deep-nested-row"><span>{_deep_nested_display(item)}</span></div>'
            for item in value
            if not _is_placeholder_content(item)
        )
    if isinstance(value, dict):
        rows = []
        for key, item in value.items():
            if _is_placeholder_content(item):
                continue
            label = DEEP_VALUE_LABELS.get(str(key), str(key))
            rows.append(
                '<div class="deep-nested-row">'
                f'<b>{escape(label, quote=True)}</b>'
                f'<span>{_deep_nested_display(item)}</span>'
                "</div>"
            )
        return "".join(rows)
    return escape(str(value), quote=True)


def _render_industry_chain(value) -> str:
    if not isinstance(value, dict):
        return _deep_nested_display(value)
    labels = (("上游", "upstream"), ("中游", "midstream"), ("下游", "downstream"))
    rows = []
    for label, key in labels:
        item = value.get(key)
        if _is_placeholder_content(item):
            continue
        rows.append(
            '<div class="deep-chain-row">'
            f'<b>{label}</b><div>{_deep_nested_display(item)}</div>'
            "</div>"
        )
    return (
        f'<div class="deep-chain">{"".join(rows)}</div>'
        if rows else _deep_nested_display(value)
    )


def _render_winners_losers(value) -> str:
    if not isinstance(value, list):
        return _deep_nested_display(value)
    rows = []
    for item in value:
        if isinstance(item, str):
            if _is_placeholder_content(item):
                continue
            rows.append(f'<li>{_deep_nested_display(item)}</li>')
            continue
        if not isinstance(item, dict):
            continue
        entity = item.get("entity") or item.get("name") or "未命名对象"
        if _is_placeholder_content(entity):
            continue
        driven_by = str(item.get("driven_by", ""))
        driven_label = DRIVEN_LABELS.get(driven_by, "影响性质未说明")
        driven_class = driven_by if driven_by in DRIVEN_LABELS else "unknown"
        reason = item.get("reason") or item.get("description") or ""
        reason_html = (
            f"<p>{_deep_nested_display(reason)}</p>"
            if not _is_placeholder_content(reason)
            else ""
        )
        rows.append(
            '<article class="impact-row">'
            '<div class="impact-head">'
            f'<strong>{escape(str(entity), quote=True)}</strong>'
            f'<span class="impact-badge is-{driven_class}">'
            f'{escape(driven_label, quote=True)}</span>'
            "</div>"
            f"{reason_html}"
            "</article>"
        )
    return f'<div class="impact-list">{"".join(rows)}</div>'


def _render_trends(value) -> str:
    if not isinstance(value, dict):
        return _deep_nested_display(value)
    labels = (("短期 · 1至7天", "short_term"), ("中期 · 1至3个月", "medium_term"), ("长期 · 1至3年", "long_term"))
    cards = []
    for label, key in labels:
        item = value.get(key)
        if _is_placeholder_content(item):
            continue
        cards.append(
            '<article class="trend-card">'
            f'<h5>{label}</h5>{_deep_nested_display(item)}'
            "</article>"
        )
    return "".join(cards) or _deep_nested_display(value)


def _render_simple_list(value) -> str:
    if not isinstance(value, list):
        return _deep_nested_display(value)
    items = "".join(
        f'<li>{_deep_nested_display(item)}</li>'
        for item in value
        if not _is_placeholder_content(item)
    )
    return f'<ul class="analysis-list">{items}</ul>' if items else '<span class="deep-empty">暂无信息</span>'


def _render_deep_value(key: str, value) -> str:
    if key == "industry_chain":
        return _render_industry_chain(value)
    if key == "winners_losers":
        return _render_winners_losers(value)
    if key == "trends":
        return _render_trends(value)
    if key in {"risks", "watch_metrics"}:
        return _render_simple_list(value)
    if key == "claim_evidence":
        return _render_claim_evidence(value)
    if key == "analysis_sections":
        return _render_analysis_sections(value)
    if key == "counter_evidence":
        return _render_counter_evidence(value)
    if key == "enterprise_roles":
        return _render_enterprise_roles(value)
    return _deep_nested_display(value)


def render_static_deep_reports(data: dict) -> str:
    reports = data.get("deep_reports", [])
    if not reports:
        return ""
    cards = []
    for index, report in enumerate(reports, start=1):
        title = escape(str(report.get("title", f"重点新闻 {index}")), quote=True)
        source_url = escape(str(report.get("source_url", "")), quote=True)
        source_name = escape(str(report.get("source_name", "原文")), quote=True)
        quick_take = _deep_quick_take(report)
        quick_take_html = (
            f'<span class="deep-quick-take">{escape(quick_take, quote=True)}</span>'
            if quick_take else ""
        )
        if report.get("status") == "failed":
            body = (
                '<p class="deep-failure">本期深度分析生成失败，'
                f'{escape(str(report.get("error", "原因未知")), quote=True)}</p>'
            )
        else:
            fields = (
                ("事件解读", "event_explanation"),
                ("背景分析", "background"),
                ("核心逻辑", "core_logic"),
                ("产业链分析", "industry_chain"),
                ("受益方与受冲击方", "winners_losers"),
                ("商业价值", "business_value"),
                ("市场预期差", "expectation_gap"),
                ("风险分析", "risks"),
                ("未来趋势", "trends"),
                ("后续观察指标", "watch_metrics"),
                ("AI 独立判断", "independent_judgment"),
                ("分类型分析", "analysis_sections"),
                ("可信度与证据", "claim_evidence"),
                ("相反证据", "counter_evidence"),
                ("企业业务核实", "enterprise_roles"),
            )
            body = "".join(
                f'<section><h4>{label}</h4><div>{_render_deep_value(key, report.get(key, ""))}</div></section>'
                for label, key in fields
                if not _is_placeholder_content(report.get(key))
            )
        source_link = (
            f'<a class="src-link" href="{source_url}" target="_blank" '
            f'rel="noopener noreferrer">查看{source_name}原文 ↗</a>'
            if source_url else ""
        )
        cards.append(
            f"""
            <details class="deep-report">
              <summary>
                <span class="deep-summary-main">
                  <span class="deep-summary-title">{index:02d} · {title}</span>
                  {quick_take_html}
                </span>
                <span class="node-chevron">⌄</span>
              </summary>
              <div class="deep-report-body">{body}{source_link}</div>
            </details>"""
        )
    return f"""
      <section class="deep-section" aria-label="重点深度分析">
        <div class="deep-heading"><h2>重点深度分析</h2><span>{len(reports)} 份</span></div>
        {''.join(cards)}
      </section>"""


def render_history_followups(data: dict) -> str:
    followups = data.get("history_followups", [])
    if not followups:
        return ""
    cards = []
    for item in followups:
        result = {
            "hit": "判断命中",
            "miss": "判断偏差",
            "unclear": "证据不足",
        }.get(item.get("result"), "证据不足")
        cards.append(
            f"""
            <article class="history-followup">
              <strong>{result}</strong>
              <p><b>此前判断</b>{_json_display(item.get("prior_claim", ""))}</p>
              <p><b>新增事实</b>{_json_display(item.get("new_fact", ""))}</p>
              <p><b>复盘说明</b>{_json_display(item.get("explanation", ""))}</p>
            </article>"""
        )
    return f"""
      <section class="history-section">
        <h2>今日判断复盘</h2>
        {''.join(cards)}
      </section>"""


def render_history_index(data: dict) -> str:
    dates = data.get("history_index", {}).get("dates", [])
    if not dates:
        return ""
    links = "".join(
        f'<a href="./history/{escape(str(entry.get("date", "")), quote=True)}.html">'
        f'{escape(str(entry.get("date", "")), quote=True)}</a>'
        for entry in dates[:30]
    )
    return f"""
      <section class="history-index">
        <h2>历史简报</h2>
        <div class="history-links">{links}</div>
      </section>"""


def resolve_default_chain_node(chain: dict | None) -> str:
    if not chain:
        return ""
    for stage in chain.get("stages", []):
        nodes = stage.get("nodes", [])
        if nodes:
            return str(nodes[0].get("node_title", ""))
        items = stage.get("items", [])
        if items:
            return str(items[0].get("name", ""))
    return ""


def split_catalyst(text: str) -> tuple[str, str, str]:
    value = str(text or "").strip()
    classifications = (
        ("【业绩/订单驱动】", "is-order", "业绩/订单驱动"),
        ("【技术验证/远期催化】", "is-forward", "技术验证/远期催化"),
    )
    for marker, css_class, label in classifications:
        if marker in value:
            return css_class, label, value.replace(marker, "", 1).strip()
    return "is-neutral", "事件催化", value


def _plain_sentence(value) -> str:
    if _is_placeholder_content(value):
        return ""
    text = re.sub(r"\s+", " ", str(value)).strip()
    text = re.sub(r"^简单说[:：]\s*", "", text)
    if not text:
        return ""
    if text[-1] not in "。！？":
        text += "。"
    return f"简单说：{text}"


def _macro_plain_text(macro: dict, key: str) -> str:
    explicit = macro.get(f"{key}_plain")
    plain = _plain_sentence(explicit)
    if plain:
        return plain
    fallbacks = {
        "profit_pool": "先看哪一环最难替代、最接近关键资源，利润通常会留在那里。",
        "key_kpi": "这些指标像体温计，用来判断行业是在变热，还是只是新闻看起来热闹。",
    }
    if _is_placeholder_content(macro.get(key)):
        return ""
    return _plain_sentence(fallbacks.get(key, ""))


def _node_plain_explanation(node: dict) -> str:
    for key in ("plain_explanation", "plain_language", "simple_explanation"):
        plain = _plain_sentence(node.get(key))
        if plain:
            return plain
    return _plain_sentence(node.get("summary"))


def _deep_quick_take(report: dict) -> str:
    for key in ("independent_judgment", "core_logic", "event_explanation"):
        value = report.get(key)
        if _is_placeholder_content(value):
            continue
        text = re.sub(r"\s+", " ", str(value)).strip()
        sentence = re.split(r"(?<=[。！？])", text, maxsplit=1)[0].strip()
        if len(sentence) > 96:
            sentence = sentence[:95].rstrip("，、；：,;: ") + "…"
        return sentence
    return ""


def _chain_lesson_flow(chain: dict) -> str:
    stages_data = chain.get("stages")
    if not isinstance(stages_data, list) or not stages_data:
        stages_data = [
            {
                "stage_name": node.get("stage", ""),
                "nodes": [node],
            }
            for node in chain.get("core_nodes", [])
        ]
    parts = []
    for stage in stages_data:
        nodes = stage.get("nodes", [])
        if not nodes:
            continue
        node_title = nodes[0].get("node_title") or nodes[0].get("name")
        stage_name = stage.get("stage_name") or stage.get("stage") or "环节"
        if node_title:
            parts.append(f"{stage_name} {node_title}")
    return " → ".join(parts)


def render_chain_lesson(chain: dict | None) -> str:
    if not isinstance(chain, dict) or not chain:
        return ""
    chain_name = chain.get("chain_name") or chain.get("title")
    if _is_placeholder_content(chain_name):
        return ""
    mode = str(chain.get("knowledge_mode", "")).strip()
    mode_label = (
        '<span class="chain-lesson-mode">背景知识课</span>'
        if mode == "background" else ""
    )
    background_note = (
        f'<p class="chain-lesson-note">{escape(str(chain.get("background_note", "")), quote=True)}</p>'
        if mode == "background"
        and not _is_placeholder_content(chain.get("background_note"))
        else ""
    )
    trigger = chain.get("trigger_explanation")
    if _is_placeholder_content(trigger):
        trigger = chain.get("news_title")
    flow = _chain_lesson_flow(chain)
    focus = chain.get("learning_focus")
    if _is_placeholder_content(focus):
        focus = chain.get("cognitive_takeaway", {}).get("insight")
    self_test = chain.get("self_test_question")

    blocks = []
    if not _is_placeholder_content(trigger):
        blocks.append(
            '<div class="chain-lesson-row"><b>今天为什么学这条链</b>'
            f'<p>{escape(str(trigger), quote=True)}</p></div>'
        )
    if flow:
        blocks.append(
            '<div class="chain-lesson-row"><b>一条链条</b>'
            f'<p>{escape(flow, quote=True)}</p></div>'
        )
    if not _is_placeholder_content(focus):
        blocks.append(
            '<div class="chain-lesson-row"><b>今天只学一个关系</b>'
            f'<p>{escape(str(focus), quote=True)}</p></div>'
        )
    if not _is_placeholder_content(self_test):
        blocks.append(
            '<div class="chain-lesson-row is-test"><b>自测</b>'
            f'<p>{escape(str(self_test), quote=True)}</p></div>'
        )
    if not blocks:
        return ""
    return f"""
      <section class="chain-lesson" aria-label="今日产业链小课">
        <div class="chain-lesson-head">
          <span class="chain-lesson-kicker">今日产业链小课</span>
          {mode_label}
        </div>
        <h2>{escape(str(chain_name), quote=True)}</h2>
        {background_note}
        <div class="chain-lesson-body">{''.join(blocks)}</div>
      </section>"""


def render_research_industry(chain: dict) -> str:
    stages_data = chain.get("stages")
    if not isinstance(stages_data, list) or not stages_data:
        stages_data = [
            {"stage_name": node.get("stage", ""), "nodes": [node]}
            for node in chain.get("core_nodes", [])
        ]
    chain_for_nodes = dict(chain)
    chain_for_nodes["stages"] = stages_data
    default_node = resolve_default_chain_node(chain_for_nodes)
    default_opened = False
    stages = []
    for stage_index, stage in enumerate(stages_data, start=1):
        nodes = []
        for node_index, node in enumerate(stage.get("nodes", []), start=1):
            title = str(node.get("node_title", ""))
            is_default = not default_opened and title == default_node
            if is_default:
                default_opened = True
            catalyst_class, catalyst_label, catalyst_text = split_catalyst(
                str(node.get("news_catalyst", ""))
            )
            plain_explanation = _node_plain_explanation(node)
            plain_html = (
                f'<div class="plain-explainer">{escape(plain_explanation, quote=True)}</div>'
                if plain_explanation else ""
            )
            business_evidence_value = node.get("business_evidence", "")
            business_evidence_html = ""
            evidence_links = _render_evidence_links(node.get("evidence_urls", []))
            if not _is_placeholder_content(business_evidence_value):
                business_evidence_html = (
                    '<div class="detail-row"><span class="detail-label">业务依据</span>'
                    f'<span class="detail-text">{escape(str(business_evidence_value), quote=True)}'
                    f"{evidence_links}</span></div>"
                )
            nodes.append(
                f"""
              <details class="industry-node research-node node-item"{" open" if is_default else ""}>
                <summary><span class="node-title-wrap"><span class="stage-badge">{escape(str(stage.get("stage_name", "")), quote=True)}</span><span class="node-name">{escape(title, quote=True)}</span></span><span class="node-chevron" aria-hidden="true">⌄</span></summary>
                <div class="node-body">
                  <div class="node-summary-quote">{escape(str(node.get("summary", "")), quote=True)}</div>
                  {plain_html}
                  <div class="detail-row"><span class="detail-label">商业与财务</span><span class="detail-text">{escape(str(node.get("business_model", "")), quote=True)}</span></div>
                  <div class="detail-row"><span class="detail-label is-moat">壁垒议价权</span><span class="detail-text">{escape(str(node.get("moat_and_power", "")), quote=True)}</span></div>
                  <div class="detail-row"><span class="detail-label is-players">核心代表</span><span class="detail-text">{escape(str(node.get("representative_players", "")), quote=True)}</span></div>
                  {business_evidence_html}
                  <div class="detail-row"><span class="detail-label is-catalyst">新闻催化</span><span class="detail-text"><span class="catalyst-badge {catalyst_class}">{catalyst_label}</span>{escape(catalyst_text, quote=True)}</span></div>
                </div>
              </details>"""
            )
        stages.append(
            f"""
          <section class="stage-card">
            <div class="stage-header"><span class="stage-index">{stage_index:02d}</span><span>{escape(str(stage.get("stage_name", "")), quote=True)}</span></div>{"".join(nodes)}
          </section>"""
        )

    macro = chain.get("macro_overview", {})
    profit_pool = macro.get("profit_pool")
    key_kpi = macro.get("key_kpi")
    profit_plain = _macro_plain_text(macro, "profit_pool")
    kpi_plain = _macro_plain_text(macro, "key_kpi")
    profit_html = ""
    if not _is_placeholder_content(profit_pool):
        profit_html = (
            '<div class="macro-row"><span class="macro-label">利润池分布</span>'
            f'<div class="macro-value is-stack">{escape(str(profit_pool), quote=True)}'
            f'{f"<p class=macro-plain>{escape(profit_plain, quote=True)}</p>" if profit_plain else ""}'
            "</div></div>"
        )
    kpi_html = ""
    if not _is_placeholder_content(key_kpi):
        kpi_html = (
            '<div class="macro-row"><span class="macro-label">核心跟踪指标</span>'
            f'<div class="macro-value is-stack">{escape(str(key_kpi), quote=True)}'
            f'{f"<p class=macro-plain>{escape(kpi_plain, quote=True)}</p>" if kpi_plain else ""}'
            "</div></div>"
        )
    takeaway = chain.get("cognitive_takeaway", {})
    news_title = escape(str(chain.get("news_title", "")), quote=True)
    source_name = escape(str(chain.get("source_name", "原文")), quote=True)
    source_url = escape(str(chain.get("source_url", "")), quote=True)
    source_link = (
        f'<a class="source-link" href="{source_url}" target="_blank" rel="noopener noreferrer">'
        f'{source_name}原文 ↗</a>'
        if source_url else ""
    )
    return f"""
      <section class="industry-card research-card chain-container" aria-label="每日产业链投研笔记">
        <p class="industry-kicker">每日产业链投研笔记 · 看利润如何分配</p>
        <h2>{escape(str(chain.get("chain_name", "")), quote=True)}</h2>
        {f'<p class="news-title">{news_title}</p>' if news_title else ""}
        {source_link}
        <div class="plain-glossary" aria-label="关键名词白话解释">
          <span><b>利润池</b>：这个环节能拿走最多利润</span>
          <span><b>议价权</b>：谁更有资格跟对方谈条件、提价</span>
          <span><b>实质订单驱动</b>：已经有真实订单在推动，不只是概念</span>
        </div>
        <div class="macro-panel">
          <div class="macro-row"><span class="macro-label">产业链定性</span><span class="macro-value">{escape(str(macro.get("nature", "")), quote=True)}</span></div>
          {profit_html}
          {kpi_html}
          <div class="macro-gap spoiler-box" data-spoiler-key="expectation-gap" tabindex="0" role="button" aria-expanded="false" title="先在脑中推演 10 秒，再点击核对答案">
            <div class="spoiler-mask">🤔 停 10 秒想一下市场预期差 · 点击揭晓</div>
            <div class="macro-row spoiler-content"><span class="macro-label">市场预期差</span><span class="macro-value">{escape(str(macro.get("expectation_gap", "")), quote=True)}</span></div>
          </div>
        </div>
        <div class="industry-flow">{"".join(stages)}
        </div>
        <div class="cognitive-box spoiler-box" data-spoiler-key="cognitive-insight" tabindex="0" role="button" aria-expanded="false" title="先自己抽象底层规律，再点击揭晓">
          <div class="spoiler-mask is-cognitive">💡 这条新闻背后是什么通用商业规律？点击揭晓</div>
          <div class="spoiler-content cognitive-content">
            <button type="button" class="cognitive-tag" data-cognitive-tag="{escape(str(takeaway.get("tag", "")), quote=True)}" aria-pressed="false">{escape(str(takeaway.get("tag", "")), quote=True)} · 标记本日规律</button>
            <p class="cognitive-insight">{escape(str(takeaway.get("insight", "")), quote=True)}</p>
          </div>
        </div>
      </section>"""


def render_static_industry(chain: dict | None) -> str:
    if not chain:
        return ""
    if chain.get("chain_name") or chain.get("macro_overview"):
        return render_research_industry(chain)
    if not isinstance(chain.get("stages"), list) or not chain["stages"]:
        return ""

    default_node = resolve_default_chain_node(chain)
    default_opened = False
    stages = []
    for stage in chain["stages"]:
        nodes = []
        for item in stage.get("items", []):
            is_default = not default_opened and item.get("name") == default_node
            if is_default:
                default_opened = True
            nodes.append(
                f"""
              <details class="industry-node"{" open" if is_default else ""}>
                <summary><span class="node-name">{escape(str(item.get("name", "")), quote=True)}</span><span class="node-chevron" aria-hidden="true">⌄</span></summary>
                <div class="node-content">
                  <div class="node-row"><span class="node-label">它做什么</span><span>{escape(str(item.get("role", "")), quote=True)}</span></div>
                  <div class="node-row"><span class="node-label">说白了</span><span>{escape(str(item.get("plain", "")), quote=True)}</span></div>
                  <div class="node-row"><span class="node-label">典型角色</span><span>{escape("、".join(item.get("examples", [])), quote=True)}</span></div>
                  <div class="node-row"><span class="node-label is-risk">可能卡点</span><span>{escape(str(item.get("bottleneck", "")), quote=True)}</span></div>
                  <div class="node-row"><span class="node-label is-power">议价权</span><span>{escape(str(item.get("power", "")), quote=True)}</span></div>
                </div>
              </details>"""
            )
        stages.append(
            f"""
          <section class="industry-stage">
            <h3>{escape(str(stage.get("layer", "")), quote=True)}</h3>{"".join(nodes)}
          </section>"""
        )

    sources = "".join(
        f'<a href="{escape(str(source.get("url", "")), quote=True)}" target="_blank" '
        f'rel="noopener noreferrer">{escape(str(source.get("name", "原文")), quote=True)}原文 ↗</a>'
        for source in chain.get("sources", [])
    )
    concepts = "".join(
        f'<p><b>{escape(str(concept.get("term", "")), quote=True)}</b>：'
        f'{escape(str(concept.get("plain", "")), quote=True)}</p>'
        for concept in chain.get("concepts", [])
    )
    return f"""
      <section class="industry-card" aria-label="每日产业链分析">
        <p class="industry-kicker">每日产业链练习 · 今天换一条链</p>
        <h2>{escape(str(chain.get("title", "")), quote=True)}</h2>
        <p class="industry-trigger">{escape(str(chain.get("trigger", "")), quote=True)}</p>
        <div class="industry-sources">{sources}</div>
        <div class="industry-flow">{"".join(stages)}
        </div>
        <div class="industry-analysis">
          <h3>变化点</h3><p>{escape(str(chain.get("change", "")), quote=True)}</p>
          <h3>透过现象看本质</h3><p>{escape(str(chain.get("essence", "")), quote=True)}</p>
          <h3>什么会推翻判断</h3><p>{escape(str(chain.get("counter_evidence", "")), quote=True)}</p>
        </div>
        <div class="industry-concepts"><h3>概念与白话</h3>{concepts}</div>
        <div class="industry-question"><h3>轮到你判断</h3><p>{escape(str(chain.get("question", "")), quote=True)}</p></div>
      </section>"""


def render_html(data: dict, json_url: str = "./latest.json") -> str:
    initial_json = json.dumps(data, ensure_ascii=False).replace("</script>", "<\\/script>")
    json_url_js = json.dumps(json_url, ensure_ascii=False)
    focus_items = get_focus_items(data)
    sections = data.get("sections", [])
    total_items = sum(len(section.get("items", [])) for section in sections)
    static_signal_count = len(data.get("top_events", []))
    static_top_events = render_static_top_events(data)
    static_focus = (
        ""
        if static_signal_count
        else render_static_focus(focus_items)
    )
    static_chain_lesson = render_chain_lesson(data.get("industry_chain"))
    static_industry = wrap_advanced_section(
        "展开看完整上下游与利润分配",
        render_static_industry(data.get("industry_chain")),
    )
    static_deep_reports = wrap_advanced_section(
        "展开看深度分析",
        render_static_deep_reports(data),
    )
    static_history_followups = render_history_followups(data)
    static_history_index = render_history_index(data)
    category_buttons = "".join(
        f'<button type="button" class="category-filter" '
        f'data-category-filter="{escape(item["id"], quote=True)}" '
        f'aria-pressed="false">{escape(item["name"], quote=True)}</button>'
        for item in CATEGORIES
    )
    page_date = str(data.get("date", ""))
    page_title = f"{page_date} 每日热点简报"
    page_updated = str(data.get("updated_at", ""))
    headline_text = "；".join(
        str(item.get("title", "")).strip()
        for item in focus_items[:3]
        if item.get("title")
    )
    share_description = f"{page_title}：{headline_text}"[:160]
    page_url = "https://ygou80264-lab.github.io/daily-hotspot-brief/"
    share_title = escape(page_title, quote=True)
    share_description_attr = escape(share_description, quote=True)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <meta name="theme-color" content="#2563eb" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-title" content="每日简报" />
  <meta name="description" content="{share_description_attr}" />
  <meta property="og:type" content="website" />
  <meta property="og:site_name" content="每日热点简报" />
  <meta property="og:title" content="{share_title}" />
  <meta property="og:description" content="{share_description_attr}" />
  <meta property="og:url" content="{page_url}" />
  <meta property="og:image" content="{page_url}icon-512.png" />
  <meta name="twitter:card" content="summary">
  <meta name="twitter:title" content="{share_title}" />
  <meta name="twitter:description" content="{share_description_attr}" />
  <link rel="canonical" href="{page_url}" />
  <link rel="manifest" href="./manifest.webmanifest" />
  <link rel="apple-touch-icon" href="./icon-192.png" />
  <title>{share_title}</title>
  <style>
    :root {{
      --bg: #f8f9fa; --card: #ffffff; --text: #1a1d21; --muted: #5c6672;
      --border: #e6e8ec; --accent: #2563eb; --high-bg: #f0f5ff;
      --high-border: #2563eb; --badge-bg: #dbeafe; --badge-text: #1d4ed8;
      --nav-bg: rgba(248, 249, 250, 0.88); --ok: #16a34a;
    }}
    @media (prefers-color-scheme: dark) {{
      :root:not([data-theme="light"]) {{
        --bg: #0f1115; --card: #171a21; --text: #e6e8ec; --muted: #9aa3af;
        --border: #272c36; --accent: #60a5fa; --high-bg: #172033;
        --high-border: #3b82f6; --badge-bg: #1e3a5f; --badge-text: #93c5fd;
        --nav-bg: rgba(15, 17, 21, 0.88); --ok: #4ade80;
      }}
    }}
    :root[data-theme="dark"] {{
      --bg: #0f1115; --card: #171a21; --text: #e6e8ec; --muted: #9aa3af;
      --border: #272c36; --accent: #60a5fa; --high-bg: #172033;
      --high-border: #3b82f6; --badge-bg: #1e3a5f; --badge-text: #93c5fd;
      --nav-bg: rgba(15, 17, 21, 0.88); --ok: #4ade80;
    }}
    * {{ box-sizing: border-box; }}
    html {{ scroll-behavior: smooth; }}
    body {{
      margin: 0; background: var(--bg); color: var(--text);
      font: 15px/1.65 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
    }}
    .wrap {{ max-width: 720px; margin: 0 auto; padding: 20px 16px 64px; }}
    header {{ margin-bottom: 18px; }}
    .eyebrow {{
      display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap;
      font-size: 12px; letter-spacing: 0.04em; color: var(--muted);
    }}
    .live-dot {{
      display: inline-block; width: 7px; height: 7px; border-radius: 50%;
      background: var(--ok); margin-right: 5px; vertical-align: 1px;
    }}
    .toolbar {{ display: flex; gap: 6px; }}
    .tool-btn {{
      background: var(--card); color: var(--text); border: 1px solid var(--border);
      border-radius: 6px; padding: 4px 9px; font-size: 12px; cursor: pointer;
    }}
    .tool-btn:hover {{ border-color: var(--accent); color: var(--accent); }}
    h1 {{ margin: 8px 0 6px; font-size: 25px; line-height: 1.25; }}
    .meta {{ margin: 0; font-size: 13px; color: var(--muted); display: flex; gap: 12px; flex-wrap: wrap; }}
    .install-btn {{
      margin-top: 10px; padding: 7px 12px; border: 1px solid var(--accent);
      border-radius: 7px; background: var(--card); color: var(--accent);
      font-size: 13px; font-weight: 700; cursor: pointer;
    }}
    .install-hint {{
      margin: 7px 0 0; padding: 9px 11px; border-radius: 8px;
      background: var(--high-bg); color: var(--muted); font-size: 12px; line-height: 1.6;
    }}
    [hidden] {{ display: none !important; }}
    .update-banner {{
      display: flex; align-items: center; justify-content: space-between; gap: 10px;
      margin: 0 0 14px; padding: 10px 12px; border: 1px solid var(--accent);
      border-radius: 9px; background: var(--high-bg); color: var(--text); font-size: 13px;
    }}
    .update-banner button, .load-error button {{
      flex-shrink: 0; border: 1px solid var(--accent); border-radius: 6px;
      background: var(--accent); color: #fff; padding: 5px 9px; cursor: pointer;
      font-size: 12px; font-weight: 700;
    }}
    .load-error {{
      display: flex; align-items: center; justify-content: space-between; gap: 10px;
      margin: 0 0 14px; padding: 10px 12px; border: 1px solid #f59e0b;
      border-radius: 9px; background: rgba(245, 158, 11, .1);
      color: var(--text); font-size: 13px;
    }}
    .skeleton-list {{ display: grid; gap: 10px; margin-bottom: 16px; }}
    .skeleton-line {{
      height: 15px; border-radius: 5px;
      background: linear-gradient(90deg, var(--border) 25%, var(--high-bg) 50%, var(--border) 75%);
      background-size: 200% 100%; animation: skeleton-shimmer 1.4s linear infinite;
    }}
    .skeleton-line.short {{ width: 45%; }}
    .skeleton-card {{
      padding: 14px 16px; border: 1px solid var(--border); border-radius: 10px;
      background: var(--card); display: grid; gap: 9px;
    }}
    @keyframes skeleton-shimmer {{
      from {{ background-position: 200% 0; }}
      to {{ background-position: -200% 0; }}
    }}
    @media (prefers-reduced-motion: reduce) {{
      .skeleton-line {{ animation: none; }}
    }}
    .focus-card {{
      background: var(--high-bg); border: 1px solid var(--border);
      border-left: 4px solid var(--high-border); border-radius: 10px;
      padding: 14px 16px; margin-bottom: 18px;
    }}
    .focus-label {{ font-size: 12px; font-weight: 700; color: var(--accent); margin-bottom: 10px; }}
    .focus-list {{ display: grid; gap: 10px; }}
    .focus-item {{ padding-top: 10px; border-top: 1px solid var(--border); }}
    .focus-item:first-child {{ padding-top: 0; border-top: 0; }}
    .focus-rank {{ color: var(--accent); font-size: 11px; font-weight: 750; }}
    .focus-item h3 {{ margin: 3px 0 0; font-size: 15px; line-height: 1.45; }}
    .focus-item p {{ margin: 4px 0 0; color: var(--muted); font-size: 13px; }}
    .focus-item .src-link {{ display: inline-block; margin-top: 5px; }}
    .signal-section {{ margin-bottom: 18px; }}
    .signal-heading {{
      display: flex; align-items: flex-end; justify-content: space-between;
      gap: 10px; margin-bottom: 10px;
    }}
    .signal-heading h2 {{ margin: 0; font-size: 19px; }}
    .signal-heading p {{ margin: 2px 0 0; color: var(--muted); font-size: 12px; }}
    .signal-heading > span {{ color: var(--muted); font-size: 11px; text-align: right; }}
    .signal-grid {{ display: grid; gap: 9px; }}
    .signal-card {{
      position: relative; padding: 13px 14px; border: 1px solid var(--border);
      border-left: 4px solid var(--accent); border-radius: 10px;
      background: var(--card);
    }}
    .signal-card.is-rising {{ border-left-color: #f59e0b; }}
    .signal-card.is-talk {{ border-left-color: #94a3b8; }}
    .signal-card-head {{
      display: flex; align-items: center; justify-content: space-between; gap: 8px;
    }}
    .signal-index {{ color: var(--muted); font-size: 11px; font-weight: 750; }}
    .signal-tag {{
      padding: 2px 7px; border-radius: 999px; background: var(--high-bg);
      color: var(--accent); font-size: 10.5px; font-weight: 750;
    }}
    .signal-card.is-rising .signal-tag {{ color: #b45309; }}
    .signal-card.is-talk .signal-tag {{ color: var(--muted); }}
    .signal-card h3 {{ margin: 6px 0 9px; font-size: 16px; line-height: 1.4; }}
    .signal-fields {{ display: grid; gap: 7px; }}
    .signal-field {{
      display: grid; grid-template-columns: 70px minmax(0, 1fr);
      gap: 8px; align-items: start;
    }}
    .signal-field > span {{ color: var(--accent); font-size: 11px; font-weight: 700; }}
    .signal-field p {{ margin: 0; color: var(--text); font-size: 12.5px; line-height: 1.55; }}
    .signal-sources {{
      display: flex; flex-wrap: wrap; gap: 6px; margin-top: 9px;
      padding-top: 8px; border-top: 1px solid var(--border);
    }}
    .signal-sources a, .signal-sources span {{
      color: var(--accent); font-size: 10.5px; text-decoration: none;
    }}
    .signal-sources a {{ border-bottom: 1px dotted currentColor; }}
    .signal-detail {{
      margin-top: 9px; padding-top: 8px; border-top: 1px solid var(--border);
    }}
    .signal-detail summary {{
      cursor: pointer; color: var(--muted); font-size: 11.5px;
      font-weight: 600; list-style-position: inside;
    }}
    .signal-detail p {{
      margin: 6px 0 0; color: var(--muted); font-size: 12px; line-height: 1.55;
    }}
    .signal-detail p b {{ margin-right: 7px; color: var(--text); }}
    .chain-lesson {{
      margin: 18px 0; padding: 15px 16px; border-radius: 12px;
      border: 1px solid rgba(94,234,212,.28);
      background: linear-gradient(135deg, rgba(18,58,66,.96), rgba(15,45,55,.96));
      color: #fff;
    }}
    .chain-lesson-head {{
      display: flex; align-items: center; justify-content: space-between;
      gap: 8px; margin-bottom: 6px;
    }}
    .chain-lesson-kicker {{
      color: #5eead4; font-size: 12px; font-weight: 750;
    }}
    .chain-lesson-mode {{
      padding: 2px 7px; border-radius: 999px; color: #fbbf24;
      background: rgba(251,191,36,.12); font-size: 10.5px; font-weight: 700;
    }}
    .chain-lesson h2 {{ margin: 0 0 8px; color: #fff; font-size: 19px; }}
    .chain-lesson-note {{
      margin: 0 0 9px; color: #fbbf24; font-size: 11.5px;
    }}
    .chain-lesson-body {{ display: grid; gap: 8px; }}
    .chain-lesson-row {{
      padding: 8px 10px; border-radius: 8px; background: rgba(255,255,255,.055);
    }}
    .chain-lesson-row b {{
      display: block; margin-bottom: 3px; color: #9ed3d2;
      font-size: 11px; font-weight: 700;
    }}
    .chain-lesson-row p {{
      margin: 0; color: rgba(255,255,255,.9); font-size: 13px; line-height: 1.6;
      overflow-wrap: anywhere;
    }}
    .chain-lesson-row.is-test {{
      border-left: 3px solid #fbbf24; background: rgba(251,191,36,.08);
    }}
    .industry-card {{
      margin-bottom: 18px; padding: 16px; border-radius: 12px;
      background: #123a42; color: #fff;
    }}
    .industry-card h2 {{ margin: 3px 0 6px; color: #fff; font-size: 22px; }}
    .industry-kicker {{ margin: 0; color: #9ed3d2; font-size: 12px; font-weight: 750; }}
    .industry-trigger {{ margin: 0 0 12px; color: rgba(255,255,255,.75); font-size: 13px; }}
    .news-title {{
      margin: 5px 0 8px; color: rgba(255,255,255,.82);
      font-size: 14px; line-height: 1.55;
    }}
    .source-link {{
      display: inline-flex; margin-bottom: 12px; padding: 4px 9px;
      border: 1px solid rgba(191,233,230,.3); border-radius: 999px;
      color: #bfe9e6; font-size: 12px; text-decoration: none;
    }}
    .source-link:hover {{ border-color: rgba(191,233,230,.65); }}
    .plain-glossary {{
      display: flex; flex-wrap: wrap; gap: 7px; margin: 2px 0 10px;
    }}
    .plain-glossary span {{
      padding: 5px 9px; border: 1px solid rgba(191,233,230,.2);
      border-radius: 8px; background: rgba(255,255,255,.05);
      color: rgba(255,255,255,.72); font-size: 11.5px; line-height: 1.5;
    }}
    .plain-glossary b {{ color: #bfe9e6; }}
    .macro-panel {{
      display: grid; gap: 10px; margin: 16px 0 24px; padding: 16px;
      border: 1px solid rgba(94,234,212,.2); border-radius: 12px;
      background: rgba(255,255,255,.04);
    }}
    .macro-row {{
      display: grid; grid-template-columns: 84px minmax(0, 1fr);
      gap: 10px; font-size: 14px; line-height: 1.6;
    }}
    .macro-label {{ color: #5eead4; font-size: 13px; font-weight: 600; }}
    .macro-value {{ color: rgba(255,255,255,.9); }}
    .macro-value.is-stack {{ display: grid; gap: 5px; }}
    .macro-plain {{
      margin: 0; color: #bfe9e6; font-size: 12.5px; line-height: 1.55;
    }}
    .macro-gap {{
      margin-top: 4px; padding: 8px 12px; border-left: 3px solid #fbbf24;
      border-radius: 4px; background: rgba(251,191,36,.08);
    }}
    .macro-gap .macro-label {{ color: #fbbf24; }}
    .industry-flow {{ display: grid; gap: 22px; counter-reset: stage; }}
    .industry-stage {{
      position: relative; counter-increment: stage;
      padding: 10px; border: 1px solid rgba(255,255,255,.16);
      border-radius: 10px; background: rgba(255,255,255,.07);
    }}
    .stage-card {{
      position: relative; padding: 14px; margin-bottom: 16px;
      border: 1px solid rgba(255,255,255,.08); border-radius: 12px;
      background: rgba(255,255,255,.03);
    }}
    .stage-card:last-child {{ margin-bottom: 0; }}
    .stage-card:not(:last-child)::after {{
      content: "↓"; position: absolute; left: 50%; bottom: -18px;
      transform: translateX(-50%); color: rgba(158,211,210,.45);
      font-size: 14px; line-height: 1;
    }}
    .stage-header {{
      display: flex; align-items: center; gap: 8px;
      margin-bottom: 12px; color: #5eead4;
      font-size: 14px; font-weight: 600;
    }}
    .stage-index {{
      padding: 1px 6px; border-radius: 4px;
      background: rgba(94,234,212,.15); font-size: 11px;
    }}
    .industry-stage:not(:last-child)::after {{
      content: "↓"; position: absolute; left: 50%; bottom: -18px;
      transform: translateX(-50%); color: rgba(158, 211, 210, .5);
      font-size: 14px; line-height: 1;
    }}
    .industry-stage h3 {{
      display: flex; align-items: center; gap: 8px;
      margin: 0 0 7px; color: #9ed3d2; font-size: 13px;
    }}
    .industry-stage h3::before {{
      content: counter(stage, decimal-leading-zero);
      color: rgba(158, 211, 210, .55); font-size: 10px;
      font-weight: 750; letter-spacing: .06em;
      font-variant-numeric: tabular-nums;
    }}
    .industry-node {{
      margin-top: 6px; border-radius: 8px; background: rgba(255,255,255,.1);
    }}
    details.node-item {{
      margin-top: 0; margin-bottom: 10px; padding: 12px 14px;
      border-radius: 8px; background: rgba(255,255,255,.04);
      transition: background .2s;
    }}
    details.node-item:last-child {{ margin-bottom: 0; }}
    details.node-item:hover {{ background: rgba(255,255,255,.06); }}
    .industry-node summary {{
      display: flex; align-items: center; justify-content: space-between; gap: 10px;
      padding: 8px 9px; cursor: pointer; font-size: 13px; font-weight: 650;
      list-style: none; outline: none; -webkit-tap-highlight-color: transparent;
    }}
    details.node-item summary {{
      padding: 0; color: #fff; font-size: 15px; font-weight: 600;
    }}
    .industry-node summary::-webkit-details-marker {{ display: none; }}
    .node-title-wrap {{ display: flex; align-items: center; gap: 8px; min-width: 0; }}
    .stage-badge {{
      flex: 0 0 auto; padding: 2px 7px; border-radius: 4px;
      background: rgba(94,234,212,.14); color: #5eead4;
      font-size: 11px; font-weight: 600;
    }}
    .node-name {{ min-width: 0; overflow-wrap: anywhere; }}
    .node-chevron {{
      flex: 0 0 auto; color: rgba(255,255,255,.55); font-size: 16px;
      line-height: 1; transition: transform .18s ease;
    }}
    .industry-node[open] .node-chevron {{ transform: rotate(180deg); }}
    details.node-item[open] .node-chevron {{
      transform: rotate(180deg); color: #5eead4;
    }}
    .industry-node summary:focus-visible {{
      outline: 2px solid rgba(94, 234, 212, 0.5);
      outline-offset: 2px; border-radius: 6px;
    }}
    .node-content {{
      margin-top: 10px; padding: 12px 9px 4px;
      border-top: 1px solid rgba(255, 255, 255, 0.08);
      display: grid; gap: 8px;
    }}
    .node-body {{
      display: grid; gap: 9px; margin-top: 12px; padding-top: 12px;
      border-top: 1px solid rgba(255,255,255,.08);
    }}
    .node-summary-quote {{
      color: #e2e8f0; font-size: 14px; font-weight: 500; padding-bottom: 4px;
    }}
    .plain-explainer {{
      padding: 8px 10px; border-left: 3px solid #5eead4; border-radius: 6px;
      background: rgba(94,234,212,.08); color: #dff8f6;
      font-size: 13px; line-height: 1.6;
    }}
    .detail-row {{
      display: grid; grid-template-columns: 76px minmax(0, 1fr);
      gap: 10px; font-size: 13.5px; line-height: 1.65;
    }}
    .detail-label {{ color: rgba(255,255,255,.52); font-weight: 500; }}
    .detail-label.is-moat {{ color: #fbbf24; }}
    .detail-label.is-players {{ color: #93c5fd; }}
    .detail-label.is-catalyst {{ color: #5eead4; }}
    .detail-text {{ color: rgba(255,255,255,.88); min-width: 0; overflow-wrap: anywhere; }}
    .spoiler-box {{ position: relative; cursor: pointer; border-radius: 6px; overflow: hidden; user-select: none; }}
    .spoiler-box:not(.revealed) .spoiler-content {{
      filter: blur(6px); opacity: .35; transition: all .25s ease;
    }}
    .spoiler-mask {{
      position: absolute; inset: 0; display: flex; align-items: center;
      justify-content: center; gap: 6px; background: rgba(15,41,42,.55);
      color: #fbbf24; font-size: 13px; font-weight: 600;
      letter-spacing: .5px; transition: opacity .2s ease;
    }}
    .spoiler-mask.is-cognitive {{ color: #5eead4; }}
    .spoiler-box.revealed {{ cursor: default; user-select: text; }}
    .spoiler-box.revealed .spoiler-content {{ filter: none; opacity: 1; }}
    .spoiler-box.revealed .spoiler-mask {{ opacity: 0; pointer-events: none; }}
    .spoiler-box:focus-visible {{ outline: 2px solid rgba(94,234,212,.5); outline-offset: 2px; }}
    .cognitive-content {{ display: flex; flex-direction: column; gap: 8px; }}
    .node-row {{
      display: grid; grid-template-columns: 72px 1fr; gap: 10px;
      color: rgba(255,255,255,.82); font-size: 13px; line-height: 1.6;
    }}
    .node-row > span:last-child {{ min-width: 0; overflow-wrap: anywhere; }}
    .node-label {{ color: rgba(255, 255, 255, 0.55); font-weight: 500; }}
    .node-label.is-risk {{ color: #fbbf24; }}
    .node-label.is-power {{ color: #5eead4; }}
    .research-node .node-row {{ grid-template-columns: 92px minmax(0, 1fr); }}
    .catalyst-badge {{
      display: inline-block; margin-right: 7px; padding: 1px 6px;
      border-radius: 4px; font-size: 10px; font-weight: 750; vertical-align: 1px;
    }}
    .catalyst-badge.is-order {{ background: rgba(74, 222, 128, .16); color: #86efac; }}
    .catalyst-badge.is-forward {{ background: rgba(96, 165, 250, .17); color: #93c5fd; }}
    .catalyst-badge.is-neutral {{ background: rgba(255,255,255,.12); color: rgba(255,255,255,.75); }}
    .cognitive-box {{
      display: flex; flex-direction: column; gap: 8px; margin-top: 20px;
      padding: 14px 16px; border: 1px solid rgba(94,234,212,.22);
      border-radius: 10px;
      background: linear-gradient(135deg, rgba(94,234,212,.08), rgba(59,130,246,.08));
    }}
    .cognitive-tag {{
      align-self: flex-start; padding: 3px 10px; border-radius: 999px;
      border: 1px solid rgba(94,234,212,.35); background: rgba(94,234,212,.16);
      color: #5eead4; font-size: 12.5px; font-weight: 600;
      cursor: pointer; transition: background .15s, color .15s;
    }}
    .cognitive-tag:hover, .cognitive-tag.active {{
      background: #5eead4; color: #0f292a;
    }}
    .cognitive-insight {{ margin: 0; color: #f1f5f9; font-size: 14px; line-height: 1.6; }}
    @media (max-width: 380px) {{
      .node-row {{ grid-template-columns: 64px 1fr; gap: 8px; }}
      .research-node .node-row {{ grid-template-columns: 78px minmax(0, 1fr); }}
    }}
    .industry-analysis, .industry-concepts, .industry-question {{
      margin-top: 10px; padding: 12px; border-radius: 10px;
      background: rgba(255,255,255,.95); color: var(--text);
    }}
    .industry-analysis h3, .industry-concepts h3, .industry-question h3 {{
      margin: 0 0 6px; color: var(--accent); font-size: 14px;
    }}
    .industry-analysis p, .industry-concepts p, .industry-question p {{
      margin: 4px 0; color: var(--muted); font-size: 13px; line-height: 1.65;
    }}
    .industry-sources {{ display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0 18px; font-size: 12px; }}
    .industry-sources a {{
      display: inline-flex; align-items: center; padding: 4px 9px;
      border: 1px solid rgba(191,233,230,.3); border-radius: 999px;
      color: #bfe9e6; text-decoration: none; background: rgba(255,255,255,.04);
    }}
    .industry-sources a:hover {{ border-color: rgba(191,233,230,.65); }}
    .advanced-section {{
      margin: 18px 0; border: 1px solid var(--border); border-radius: 10px;
      background: var(--card);
    }}
    .advanced-section > summary {{
      cursor: pointer; padding: 12px 14px; color: var(--accent);
      font-size: 14px; font-weight: 700; list-style-position: inside;
    }}
    .advanced-section[open] > summary {{ border-bottom: 1px solid var(--border); }}
    .advanced-body {{ padding: 12px; }}
    .full-brief {{ margin: 18px 0 0; }}
    .full-brief > summary {{
      cursor: pointer; padding: 12px 14px; border: 1px solid var(--border);
      border-radius: 9px; background: var(--card); color: var(--accent);
      font-size: 14px; font-weight: 700; list-style-position: inside;
    }}
    .full-brief[open] > summary {{ margin-bottom: 16px; }}
    .full-count {{ float: right; color: var(--muted); font-weight: 500; }}
    nav.cat-nav {{
      position: sticky; top: 0; z-index: 10; background: var(--nav-bg);
      backdrop-filter: blur(8px); padding: 10px 0; margin: 0 -4px 18px;
      display: flex; gap: 8px; overflow-x: auto; border-bottom: 1px solid var(--border);
    }}
    nav.cat-nav a, .category-filter {{
      white-space: nowrap; font-size: 13px; color: var(--muted); text-decoration: none;
      padding: 4px 10px; border-radius: 99px; background: var(--card); border: 1px solid var(--border);
    }}
    nav.cat-nav a:hover, .category-filter:hover,
    .category-filter.active {{
      color: var(--accent); border-color: var(--accent); cursor: pointer;
    }}
    .news-section {{ margin-bottom: 28px; scroll-margin-top: 64px; }}
    .sec-head {{
      display: flex; justify-content: space-between; align-items: baseline;
      margin-bottom: 10px; padding-bottom: 6px; border-bottom: 1px solid var(--border);
    }}
    .sec-head h2 {{ margin: 0; font-size: 17px; }}
    .sec-count {{ font-size: 12px; color: var(--muted); }}
    .news-card {{
      background: var(--card); border: 1px solid var(--border); border-radius: 10px;
      padding: 14px 16px; margin-bottom: 10px; transition: opacity 0.2s; scroll-margin-top: 68px;
    }}
    .news-card.is-high {{ border-left: 3px solid var(--high-border); }}
    .news-card.is-read {{ opacity: 0.52; }}
    .card-head {{ display: flex; align-items: flex-start; gap: 8px; }}
    .idx {{ font-size: 12px; font-weight: 700; color: var(--muted); padding-top: 3px; font-variant-numeric: tabular-nums; }}
    .card-head h3 {{ margin: 0; font-size: 15.5px; line-height: 1.4; flex: 1; }}
    .news-meta {{ margin: 6px 0 0 24px; color: var(--muted); font-size: 11.5px; }}
    .badge-high {{
      display: inline-block; margin-left: 6px; padding: 1px 6px; font-size: 11px;
      border-radius: 4px; background: var(--badge-bg); color: var(--badge-text); vertical-align: 1px;
    }}
    .read-btn {{
      background: transparent; border: 1px solid var(--border); color: var(--muted);
      border-radius: 4px; font-size: 11px; padding: 2px 6px; cursor: pointer; flex-shrink: 0;
    }}
    .news-card.is-read .read-btn {{ border-color: var(--accent); color: var(--accent); }}
    .summary {{ margin: 6px 0 0 24px; color: var(--muted); font-size: 14px; }}
    .impact {{
      margin: 6px 0 0 24px; font-size: 13px; color: var(--text);
      background: var(--high-bg); padding: 4px 8px; border-radius: 6px;
    }}
    .card-foot {{ margin: 8px 0 0 24px; }}
    .news-background, .score-rationale {{
      margin: 6px 0 0 24px; color: var(--muted); font-size: 13px;
    }}
    .score-grid, .content-labels {{
      display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0 0 24px;
    }}
    .score-grid span, .content-labels span {{
      padding: 3px 7px; border-radius: 5px; background: var(--high-bg);
      color: var(--muted); font-size: 11px;
    }}
    .source-proofs {{ display: flex; flex-wrap: wrap; gap: 5px; margin: 6px 0 0 24px; }}
    .source-proofs span {{
      padding: 2px 7px; border: 1px solid var(--border); border-radius: 999px;
      color: var(--muted); font-size: 10.5px; background: var(--card);
    }}
    .source-evidence-links {{
      display: flex; flex-wrap: wrap; gap: 7px; margin: 6px 0 0 24px;
    }}
    .source-evidence-links a {{
      color: var(--accent); font-size: 10.5px; text-decoration: none;
      border-bottom: 1px dotted currentColor;
    }}
    .deep-section, .history-section, .history-index {{
      margin: 20px 0; padding: 16px; border: 1px solid var(--border);
      border-radius: 12px; background: var(--card);
    }}
    .deep-heading, .history-index {{ display: flex; justify-content: space-between; gap: 10px; }}
    .deep-heading h2, .history-section h2, .history-index h2 {{ margin: 0; font-size: 18px; }}
    .deep-report {{ margin-top: 10px; border-radius: 9px; background: var(--high-bg); }}
    .deep-report summary {{
      display: grid; grid-template-columns: minmax(0, 1fr) auto;
      align-items: start; gap: 10px; padding: 11px 12px;
      cursor: pointer; font-weight: 700; list-style: none;
    }}
    .deep-report summary::-webkit-details-marker {{ display: none; }}
    .deep-summary-main {{ display: grid; gap: 4px; min-width: 0; }}
    .deep-summary-title {{ color: var(--text); line-height: 1.45; }}
    .deep-quick-take {{
      color: var(--muted); font-size: 12.5px; font-weight: 500; line-height: 1.55;
    }}
    .deep-report-body {{ padding: 0 12px 12px; }}
    .deep-report-body section {{ margin-top: 12px; }}
    .deep-report-body h4 {{ margin: 0 0 4px; color: var(--accent); font-size: 13px; }}
    .deep-report-body div {{ font-size: 13px; line-height: 1.7; color: var(--text); }}
    .deep-chain {{ display: grid; gap: 8px; }}
    .deep-chain-row {{
      display: grid; grid-template-columns: 46px 1fr; gap: 9px;
      padding: 8px 10px; border-radius: 8px; background: rgba(255,255,255,.04);
    }}
    .deep-chain-row > b {{ color: var(--accent); font-size: 12px; }}
    .deep-nested-row {{ display: grid; gap: 2px; margin-top: 4px; }}
    .deep-nested-row:first-child {{ margin-top: 0; }}
    .deep-nested-row b {{ color: var(--muted); font-size: 11px; font-weight: 600; }}
    .impact-list {{ display: grid; gap: 8px; }}
    .impact-row {{
      padding: 9px 10px; border: 1px solid var(--border);
      border-radius: 8px; background: rgba(255,255,255,.035);
    }}
    .impact-head {{ display: flex; align-items: center; justify-content: space-between; gap: 8px; }}
    .impact-row p {{ margin: 5px 0 0; color: var(--muted); }}
    .impact-badge {{
      flex: none; padding: 2px 6px; border-radius: 999px;
      font-size: 10px; font-weight: 700; background: var(--high-bg);
    }}
    .impact-badge.is-actual_order {{ color: #5eead4; border: 1px solid rgba(94,234,212,.35); }}
    .impact-badge.is-potential_opportunity {{ color: #93c5fd; border: 1px solid rgba(147,197,253,.35); }}
    .impact-badge.is-concept_related {{ color: #fbbf24; border: 1px solid rgba(251,191,36,.35); }}
    .impact-badge.is-pressure {{ color: #fca5a5; border: 1px solid rgba(252,165,165,.35); }}
    .analysis-list {{ margin: 0; padding-left: 18px; }}
    .analysis-list li {{ margin: 4px 0; }}
    .trend-card {{ margin-top: 7px; padding: 9px 10px; border-radius: 8px; background: rgba(255,255,255,.04); }}
    .trend-card h5 {{ margin: 0 0 5px; color: var(--accent); font-size: 12px; }}
    .deep-empty {{ color: var(--muted); font-style: italic; }}
    .evidence-list, .counter-list, .enterprise-list {{ display: grid; gap: 8px; }}
    .analysis-section-list {{ display: grid; gap: 8px; }}
    .analysis-section-card {{
      padding: 9px 10px; border-radius: 8px; background: rgba(255,255,255,.035);
      border: 1px solid var(--border);
    }}
    .analysis-section-card h5 {{ margin: 0 0 4px; color: var(--accent); font-size: 12px; }}
    .analysis-section-card p {{ margin: 0; color: var(--text); }}
    .evidence-card, .counter-card, .enterprise-card {{
      padding: 9px 10px; border: 1px solid var(--border);
      border-radius: 8px; background: rgba(255,255,255,.035);
    }}
    .evidence-badge, .relationship-badge {{
      display: inline-block; margin-bottom: 5px; padding: 2px 7px;
      border-radius: 999px; font-size: 10.5px; font-weight: 700;
      color: var(--accent); background: var(--high-bg);
    }}
    .evidence-card strong, .counter-card strong {{ display: block; }}
    .evidence-card p, .counter-card p, .enterprise-card p {{
      margin: 5px 0 0; color: var(--muted);
    }}
    .evidence-links {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }}
    .evidence-links a {{
      color: var(--accent); font-size: 11px; text-decoration: none;
      border-bottom: 1px dotted currentColor;
    }}
    .enterprise-head {{ display: flex; align-items: center; justify-content: space-between; gap: 8px; }}
    .enterprise-card p b {{ margin-right: 6px; color: var(--text); font-size: 11px; }}
    .relationship-badge.is-actual_business {{ color: #5eead4; }}
    .relationship-badge.is-concept_only {{ color: #fbbf24; }}
    .deep-failure {{ color: #b45309; }}
    .history-followup {{ margin-top: 10px; padding: 10px; border-radius: 8px; background: var(--high-bg); }}
    .history-followup p {{ margin: 6px 0 0; font-size: 13px; color: var(--muted); }}
    .history-links {{ display: flex; flex-wrap: wrap; gap: 6px; justify-content: flex-end; }}
    .history-links a, .history-links button {{
      color: var(--accent); font-size: 12px; background: transparent;
      border: 1px solid var(--border); border-radius: 999px; padding: 3px 9px;
      cursor: pointer;
    }}
    .history-dialog {{
      width: min(720px, calc(100vw - 24px)); max-height: 88vh; padding: 0;
      border: 1px solid var(--border); border-radius: 14px;
      background: var(--card); color: var(--text);
    }}
    .history-dialog::backdrop {{ background: rgba(0,0,0,.62); }}
    .history-dialog-head {{
      position: sticky; top: 0; z-index: 2; display: flex; align-items: flex-start;
      justify-content: space-between; gap: 12px; padding: 14px 16px;
      border-bottom: 1px solid var(--border); background: var(--card);
    }}
    .history-dialog-head h2 {{ margin: 0; font-size: 18px; }}
    .history-dialog-head p {{ margin: 2px 0 0; color: var(--muted); font-size: 12px; }}
    .history-dialog-body {{ padding: 4px 16px 20px; overflow-wrap: anywhere; }}
    .archive-news, .archive-report {{
      margin-top: 10px; padding: 10px; border-radius: 8px;
      border: 1px solid var(--border); background: var(--high-bg);
    }}
    .archive-news p, .archive-report p {{ margin: 5px 0 0; color: var(--muted); font-size: 13px; }}
    .archive-report summary {{ cursor: pointer; font-weight: 700; }}
    .archive-note {{ margin-top: 18px; color: var(--muted); font-size: 11px; }}
    .src-link {{ font-size: 12.5px; color: var(--accent); text-decoration: none; }}
    .src-link:hover {{ text-decoration: underline; }}
    footer {{
      margin-top: 36px; padding-top: 16px; border-top: 1px solid var(--border);
      font-size: 12.5px; color: var(--muted); text-align: center;
    }}
    footer a {{ color: var(--accent); text-decoration: none; }}
  </style>
</head>
<body id="top">
  <div class="wrap">
    <header>
      <div class="eyebrow">
        <span id="liveStatus"><span class="live-dot"></span>更新于 {escape(page_updated or "--:--", quote=True)}</span>
        <div class="toolbar">
          <button type="button" class="tool-btn" id="refreshBtn">检查更新</button>
          <button type="button" class="tool-btn" id="copyBtn">复制</button>
          <button type="button" class="tool-btn" id="themeBtn">主题</button>
        </div>
      </div>
      <h1 id="pageTitle">{share_title}</h1>
      <p class="meta">
        <span id="metaCount">今天先看 {static_signal_count or len(focus_items)} {"个信号" if static_signal_count else "条"} · 共 {total_items} 条</span>
        <span id="progressText" hidden>已读 0/0</span>
      </p>
      <button type="button" class="install-btn" id="installBtn" hidden>安装到桌面</button>
      <p class="install-hint" id="installHint" hidden></p>
    </header>

    <div class="update-banner" id="updateBanner" role="status" hidden>
      <span>发现新简报，当前内容不会自动替换。</span>
      <button type="button" id="applyUpdateBtn">点击刷新</button>
    </div>
    <div class="load-error" id="loadError" role="alert" hidden>
      <span id="loadErrorText">更新失败，正在显示上次内容。</span>
      <button type="button" id="retryBtn">点击重试</button>
    </div>
    <div class="skeleton-list" id="loadingSkeleton" aria-label="正在加载简报" hidden>
      <div class="skeleton-card"><div class="skeleton-line short"></div><div class="skeleton-line"></div><div class="skeleton-line"></div></div>
      <div class="skeleton-card"><div class="skeleton-line short"></div><div class="skeleton-line"></div></div>
      <div class="skeleton-card"><div class="skeleton-line short"></div><div class="skeleton-line"></div></div>
      <div class="skeleton-card"><div class="skeleton-line short"></div><div class="skeleton-line"></div></div>
    </div>

    <div id="signalMount">{static_top_events}
    </div>
    <div id="industryMount">{static_chain_lesson}{static_industry}
    </div>
    <div id="focusMount">{static_focus}
    </div>
    <div id="deepReportsMount">{static_deep_reports}
    </div>
    <div id="historyFollowupsMount">{static_history_followups}
    </div>
    <div id="historyIndexMount">{static_history_index}
    </div>
    <dialog class="history-dialog" id="historyDialog">
      <div class="history-dialog-head">
        <div><h2 id="historyDialogTitle">历史简报</h2><p id="historyDialogMeta"></p></div>
        <button type="button" class="tool-btn" id="historyDialogClose" aria-label="关闭历史简报">关闭</button>
      </div>
      <div class="history-dialog-body" id="historyDialogBody"></div>
    </dialog>
    <details class="full-brief" id="fullBrief">
      <summary>展开全部新闻 <span class="full-count" id="fullCount">{total_items} 条</span></summary>
      <nav class="cat-nav" id="navMount" aria-label="分类筛选">
        <button type="button" class="category-filter active" data-category-filter="all" aria-pressed="true">全部</button>
        {category_buttons}
      </nav>
      <main id="mainMount"></main>
    </details>

    <footer>
      来源链接均已清洗核验 · 打开页面时检查更新 · <a href="#top">返回顶部 ↑</a>
    </footer>
  </div>

  <script>
    (function () {{
      const DATA_URL = {json_url_js};
      const CATEGORY_DEFINITIONS = {json.dumps(CATEGORIES, ensure_ascii=False)};
      const UPDATE_TIMEOUT_MS = 15000;
      const BRIEF_CACHE_KEY = "brief_cache_v1";
      const BRIEF_HISTORY_KEY = "brief_history_v2";
      const KEEP_READ_DAYS = 7;
      const KEEP_HISTORY_DAYS = 30;
      let currentData = {initial_json};
      let readSet = new Set();
      let deferredInstallPrompt = null;
      let pendingData = null;
      let updateInFlight = false;

      const installBtn = document.getElementById("installBtn");
      const progressText = document.getElementById("progressText");
      const loadingSkeleton = document.getElementById("loadingSkeleton");
      const loadError = document.getElementById("loadError");
      const loadErrorText = document.getElementById("loadErrorText");
      const updateBanner = document.getElementById("updateBanner");
      if (window.matchMedia("(display-mode: standalone)").matches) {{
        installBtn.hidden = true;
      }}
      window.addEventListener("beforeinstallprompt", (event) => {{
        event.preventDefault();
        deferredInstallPrompt = event;
        installBtn.textContent = "安装应用";
        installBtn.hidden = false;
      }});
      installBtn.addEventListener("click", async () => {{
        if (!deferredInstallPrompt) return;
        deferredInstallPrompt.prompt();
        await deferredInstallPrompt.userChoice;
        deferredInstallPrompt = null;
        installBtn.hidden = true;
      }});

      const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({{
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      }}[c]));

      function getStorageKey(date) {{ return "brief_read_" + date; }}
      function getCognitiveKey(date) {{ return "brief_cognitive_" + date; }}
      function getSpoilerKey(date) {{ return "brief_spoiler_" + date; }}
      function loadCachedBrief() {{
        try {{
          const cached = JSON.parse(localStorage.getItem(BRIEF_CACHE_KEY) || "null");
          return cached?.data && Array.isArray(cached.data.sections) ? cached.data : null;
        }} catch {{
          return null;
        }}
      }}
      function saveCachedBrief(data) {{
        try {{
          localStorage.setItem(BRIEF_CACHE_KEY, JSON.stringify({{ cached_at: Date.now(), data }}));
        }} catch {{}}
      }}
      function compactBriefForHistory(data) {{
        return {{
          date: data.date,
          updated_at: data.updated_at,
          news_items: (data.news_items || data.sections?.flatMap((section) => section.items || []) || []).map((item) => ({{
            id: item.id,
            title: item.title,
            summary: item.summary,
            source_name: item.source_name,
            source_url: item.source_url || item.url,
            published_at_label: item.published_at_label || item.published_at,
            category_name: item.category_name,
            news_type_label: item.news_type_label,
            verification_status: item.verification_status
          }})),
          deep_reports: (data.deep_reports || []).map((report) => ({{
            title: report.title,
            news_type_label: report.news_type_label,
            event_explanation: report.event_explanation,
            core_logic: report.core_logic,
            analysis_sections: report.analysis_sections || []
          }}))
        }};
      }}
      function archiveBrief(data) {{
        if (!data?.date) return;
        try {{
          const archive = JSON.parse(localStorage.getItem(BRIEF_HISTORY_KEY) || "{{}}");
          archive[data.date] = compactBriefForHistory(data);
          Object.keys(archive)
            .sort()
            .reverse()
            .slice(KEEP_HISTORY_DAYS)
            .forEach((date) => delete archive[date]);
          localStorage.setItem(BRIEF_HISTORY_KEY, JSON.stringify(archive));
        }} catch (error) {{
          console.warn("保存本地历史失败", error);
        }}
      }}
      function loadLocalHistory() {{
        try {{
          return JSON.parse(localStorage.getItem(BRIEF_HISTORY_KEY) || "{{}}");
        }} catch {{
          return {{}};
        }}
      }}
      function renderArchivedBrief(data) {{
        const news = (data.news_items || []).map((item, index) => `
          <article class="archive-news">
            <strong>${{String(index + 1).padStart(2, "0")}} · ${{esc(item.title)}}</strong>
            <p>${{esc(item.category_name || "")}} · ${{esc(item.news_type_label || "")}} · ${{esc(item.source_name || "原文")}}</p>
            <p>${{esc(item.summary || "")}}</p>
            <a class="src-link" href="${{esc(item.source_url || "#")}}" target="_blank" rel="noopener noreferrer">查看原文 ↗</a>
          </article>
        `).join("");
        const reports = (data.deep_reports || []).map((report, index) => `
          <details class="archive-report">
            <summary>重点 ${{index + 1}} · ${{esc(report.title || "深度分析")}}</summary>
            <p><b>事件解读</b>${{esc(report.event_explanation || "尚未核实")}}</p>
            <p><b>核心逻辑</b>${{esc(report.core_logic || "尚未核实")}}</p>
            ${{(report.analysis_sections || []).map((section) =>
              `<p><b>${{esc(section.title || "分析")}}</b>${{esc(section.content || "尚未核实")}}</p>`
            ).join("")}}
          </details>
        `).join("");
        const dialog = document.getElementById("historyDialog");
        document.getElementById("historyDialogTitle").textContent = `${{data.date}} 每日热点简报`;
        document.getElementById("historyDialogMeta").textContent = `更新于 ${{data.updated_at || "--:--"}}`;
        document.getElementById("historyDialogBody").innerHTML = `
          <section><h3>焦点新闻</h3>${{news}}</section>
          <section><h3>重点深度分析</h3>${{reports || '<p class="deep-empty">本期没有可用的深度分析。</p>'}}</section>
          <p class="archive-note">此页面来自当前设备保存的本地历史归档。</p>
        `;
        if (typeof dialog.showModal === "function") dialog.showModal();
        else dialog.setAttribute("open", "");
      }}
      function PruneReadHistory() {{
        try {{
          const readKeys = Object.keys(localStorage)
            .filter((key) => key.startsWith("brief_read_"))
            .sort()
            .reverse();
          readKeys.slice(KEEP_READ_DAYS).forEach((key) => localStorage.removeItem(key));
        }} catch {{}}
      }}
      function loadReadSet(date) {{
        try {{
          readSet = new Set(JSON.parse(localStorage.getItem(getStorageKey(date)) || "[]"));
        }} catch {{
          readSet = new Set();
        }}
        PruneReadHistory();
      }}
      function syncCognitiveTagUI() {{
        let savedTag = "";
        try {{
          savedTag = localStorage.getItem(getCognitiveKey(currentData.date)) || "";
        }} catch {{}}
        document.querySelectorAll("[data-cognitive-tag]").forEach((button) => {{
          const isActive = button.dataset.cognitiveTag === savedTag;
          button.classList.toggle("active", isActive);
          button.setAttribute("aria-pressed", String(isActive));
          button.textContent = `${{button.dataset.cognitiveTag}} · ${{isActive ? "已标记" : "标记本日规律"}}`;
        }});
      }}
      function toggleCognitiveTag(tag) {{
        let savedTag = "";
        try {{
          savedTag = localStorage.getItem(getCognitiveKey(currentData.date)) || "";
        }} catch {{}}
        try {{
          if (savedTag === tag) {{
            localStorage.removeItem(getCognitiveKey(currentData.date));
          }} else {{
            localStorage.setItem(getCognitiveKey(currentData.date), tag);
          }}
        }} catch {{}}
        syncCognitiveTagUI();
      }}
      function loadSpoilerSet() {{
        try {{
          return new Set(JSON.parse(localStorage.getItem(getSpoilerKey(currentData.date)) || "[]"));
        }} catch {{
          return new Set();
        }}
      }}
      function syncSpoilers() {{
        const revealed = loadSpoilerSet();
        document.querySelectorAll("[data-spoiler-key]").forEach((box) => {{
          const isRevealed = revealed.has(box.dataset.spoilerKey);
          box.classList.toggle("revealed", isRevealed);
          box.setAttribute("aria-expanded", String(isRevealed));
        }});
      }}
      function revealSpoiler(box) {{
        if (!box || box.classList.contains("revealed")) return;
        const revealed = loadSpoilerSet();
        revealed.add(box.dataset.spoilerKey);
        try {{
          localStorage.setItem(getSpoilerKey(currentData.date), JSON.stringify([...revealed]));
        }} catch {{}}
        box.classList.add("revealed");
        box.setAttribute("aria-expanded", "true");
      }}
      function showLoadError(message) {{
        loadErrorText.textContent = message;
        loadError.hidden = false;
      }}
      function hideLoadError() {{
        loadError.hidden = true;
      }}
      function hasReadableContent(data) {{
        return Boolean(data && (
          (data.sections || []).some((section) => (section.items || []).length) ||
          (data.industry_chain?.stages || []).length
        ));
      }}

      function syncReadUI() {{
        const cards = [...document.querySelectorAll(".news-card")];
        const currentIds = new Set(cards.map((card) => card.dataset.id));
        readSet = new Set([...readSet].filter((id) => currentIds.has(id)));
        if (!cards.length) {{
          progressText.hidden = true;
          return;
        }}
        cards.forEach((card) => {{
          const id = card.dataset.id;
          const isRead = readSet.has(id);
          card.classList.toggle("is-read", isRead);
          const btn = card.querySelector(".read-btn");
          if (btn) btn.textContent = isRead ? "已读" : "未读";
        }});
        progressText.textContent = `已读 ${{readSet.size}}/${{cards.length}}`;
        progressText.hidden = false;
        if (currentData.date) {{
          try {{
            localStorage.setItem(getStorageKey(currentData.date), JSON.stringify([...readSet]));
          }} catch {{}}
        }}
      }}

      const plainSentence = (value) => {{
        if (isPlaceholderValue(value)) return "";
        let text = String(value).replace(/\\s+/g, " ").trim();
        text = text.replace(/^简单说[:：]\\s*/, "");
        if (!text) return "";
        if (!/[。！？]$/.test(text)) text += "。";
        return `简单说：${{text}}`;
      }};
      const macroPlainText = (macro, key) => {{
        const explicit = plainSentence(macro[`${{key}}_plain`]);
        if (explicit) return explicit;
        if (isPlaceholderValue(macro[key])) return "";
        const fallbacks = {{
          profit_pool: "先看哪一环最难替代、最接近关键资源，利润通常会留在那里。",
          key_kpi: "这些指标像体温计，用来判断行业是在变热，还是只是新闻看起来热闹。"
        }};
        return plainSentence(fallbacks[key] || "");
      }};
      const nodePlainExplanation = (node) => {{
        for (const key of ["plain_explanation", "plain_language", "simple_explanation"]) {{
          const plain = plainSentence(node[key]);
          if (plain) return plain;
        }}
        return plainSentence(node.summary);
      }};

      function renderResearchIndustry(chain) {{
        const macro = chain.macro_overview || {{}};
        const takeaway = chain.cognitive_takeaway || {{}};
        const newsTitle = String(chain.news_title || "");
        const sourceLink = chain.source_url
          ? `<a class="source-link" href="${{esc(chain.source_url)}}" target="_blank" rel="noopener noreferrer">${{esc(chain.source_name || "原文")}}原文 ↗</a>`
          : "";
        const stageData = Array.isArray(chain.stages) && chain.stages.length
          ? chain.stages
          : (chain.core_nodes || []).map((node) => ({{
              stage_name: node.stage,
              nodes: [node],
            }}));
        let firstNodeOpened = false;
        const stages = stageData.map((stage, stageIndex) => {{
          const nodes = (stage.nodes || []).map((node, nodeIndex) => {{
            const isFirst = !firstNodeOpened;
            if (isFirst) firstNodeOpened = true;
            const catalystRaw = String(node.news_catalyst || "");
            let catalystClass = "is-neutral";
            let catalystLabel = "事件催化";
            let catalystText = catalystRaw;
            if (catalystRaw.includes("【业绩/订单驱动】")) {{
              catalystClass = "is-order";
              catalystLabel = "业绩/订单驱动";
              catalystText = catalystRaw.replace("【业绩/订单驱动】", "").trim();
            }} else if (catalystRaw.includes("【技术验证/远期催化】")) {{
              catalystClass = "is-forward";
              catalystLabel = "技术验证/远期催化";
              catalystText = catalystRaw.replace("【技术验证/远期催化】", "").trim();
            }}
            const plainExplanation = nodePlainExplanation(node);
            const businessEvidence = isPlaceholderValue(node.business_evidence)
              ? ""
              : node.business_evidence;
            const businessLinks = renderEvidenceLinks(node.evidence_urls || []);
            return `
              <details class="industry-node research-node node-item"${{isFirst ? " open" : ""}}>
                <summary><span class="node-title-wrap"><span class="stage-badge">${{esc(stage.stage_name)}}</span><span class="node-name">${{esc(node.node_title)}}</span></span><span class="node-chevron" aria-hidden="true">⌄</span></summary>
                <div class="node-body">
                  <div class="node-summary-quote">${{esc(node.summary)}}</div>
                  ${{plainExplanation ? `<div class="plain-explainer">${{esc(plainExplanation)}}</div>` : ""}}
                  <div class="detail-row"><span class="detail-label">商业与财务</span><span class="detail-text">${{esc(node.business_model)}}</span></div>
                  <div class="detail-row"><span class="detail-label is-moat">壁垒议价权</span><span class="detail-text">${{esc(node.moat_and_power)}}</span></div>
                  <div class="detail-row"><span class="detail-label is-players">核心代表</span><span class="detail-text">${{esc(node.representative_players)}}</span></div>
                  ${{businessEvidence ? `<div class="detail-row"><span class="detail-label">业务依据</span><span class="detail-text">${{esc(businessEvidence)}}${{businessLinks}}</span></div>` : ""}}
                  <div class="detail-row"><span class="detail-label is-catalyst">新闻催化</span><span class="detail-text"><span class="catalyst-badge ${{catalystClass}}">${{catalystLabel}}</span>${{esc(catalystText)}}</span></div>
                </div>
              </details>`;
          }}).join("");
          return `
          <section class="stage-card">
            <div class="stage-header"><span class="stage-index">${{String(stageIndex + 1).padStart(2, "0")}}</span><span>${{esc(stage.stage_name)}}</span></div>${{nodes}}
          </section>`;
        }}).join("");

        const profitPlain = macroPlainText(macro, "profit_pool");
        const kpiPlain = macroPlainText(macro, "key_kpi");
        return `
          <section class="industry-card research-card chain-container" aria-label="每日产业链投研笔记">
            <p class="industry-kicker">每日产业链投研笔记 · 看利润如何分配</p>
            <h2>${{esc(chain.chain_name)}}</h2>
            ${{newsTitle ? `<p class="news-title">${{esc(newsTitle)}}</p>` : ""}}
            ${{sourceLink}}
            <div class="plain-glossary" aria-label="关键名词白话解释">
              <span><b>利润池</b>：这个环节能拿走最多利润</span>
              <span><b>议价权</b>：谁更有资格跟对方谈条件、提价</span>
              <span><b>实质订单驱动</b>：已经有真实订单在推动，不只是概念</span>
            </div>
            <div class="macro-panel">
              <div class="macro-row"><span class="macro-label">产业链定性</span><span class="macro-value">${{esc(macro.nature)}}</span></div>
              ${{isPlaceholderValue(macro.profit_pool) ? "" : `<div class="macro-row"><span class="macro-label">利润池分布</span><div class="macro-value is-stack">${{esc(macro.profit_pool)}}${{profitPlain ? `<p class="macro-plain">${{esc(profitPlain)}}</p>` : ""}}</div></div>`}}
              ${{isPlaceholderValue(macro.key_kpi) ? "" : `<div class="macro-row"><span class="macro-label">核心跟踪指标</span><div class="macro-value is-stack">${{esc(macro.key_kpi)}}${{kpiPlain ? `<p class="macro-plain">${{esc(kpiPlain)}}</p>` : ""}}</div></div>`}}
              <div class="macro-gap spoiler-box" data-spoiler-key="expectation-gap" tabindex="0" role="button" aria-expanded="false" title="先在脑中推演 10 秒，再点击核对答案">
                <div class="spoiler-mask">🤔 停 10 秒想一下市场预期差 · 点击揭晓</div>
                <div class="macro-row spoiler-content"><span class="macro-label">市场预期差</span><span class="macro-value">${{esc(macro.expectation_gap)}}</span></div>
              </div>
            </div>
            <div class="industry-flow">${{stages}}</div>
            <div class="cognitive-box spoiler-box" data-spoiler-key="cognitive-insight" tabindex="0" role="button" aria-expanded="false" title="先自己抽象底层规律，再点击揭晓">
              <div class="spoiler-mask is-cognitive">💡 这条新闻背后是什么通用商业规律？点击揭晓</div>
              <div class="spoiler-content cognitive-content">
                <button type="button" class="cognitive-tag" data-cognitive-tag="${{esc(takeaway.tag)}}" aria-pressed="false">${{esc(takeaway.tag)}} · 标记本日规律</button>
                <p class="cognitive-insight">${{esc(takeaway.insight)}}</p>
              </div>
            </div>
          </section>`;
      }}

      const chainLessonFlow = (chain) => {{
        const stages = Array.isArray(chain.stages) && chain.stages.length
          ? chain.stages
          : (chain.core_nodes || []).map((node) => ({{stage_name: node.stage, nodes: [node]}}));
        return stages.map((stage) => {{
          const node = (stage.nodes || [])[0];
          if (!node) return "";
          return `${{stage.stage_name || stage.stage || "环节"}} ${{node.node_title || node.name || ""}}`.trim();
        }}).filter(Boolean).join(" → ");
      }};

      const renderChainLesson = (chain) => {{
        if (!chain || isPlaceholderValue(chain.chain_name || chain.title)) return "";
        const trigger = !isPlaceholderValue(chain.trigger_explanation)
          ? chain.trigger_explanation
          : chain.news_title;
        const flow = chainLessonFlow(chain);
        const focus = !isPlaceholderValue(chain.learning_focus)
          ? chain.learning_focus
          : (chain.cognitive_takeaway?.insight || "");
        const blocks = [
          !isPlaceholderValue(trigger)
            ? `<div class="chain-lesson-row"><b>今天为什么学这条链</b><p>${{esc(trigger)}}</p></div>`
            : "",
          flow
            ? `<div class="chain-lesson-row"><b>一条链条</b><p>${{esc(flow)}}</p></div>`
            : "",
          !isPlaceholderValue(focus)
            ? `<div class="chain-lesson-row"><b>今天只学一个关系</b><p>${{esc(focus)}}</p></div>`
            : "",
          !isPlaceholderValue(chain.self_test_question)
            ? `<div class="chain-lesson-row is-test"><b>自测</b><p>${{esc(chain.self_test_question)}}</p></div>`
            : ""
        ].filter(Boolean);
        if (!blocks.length) return "";
        const background = chain.knowledge_mode === "background";
        return `<section class="chain-lesson" aria-label="今日产业链小课"><div class="chain-lesson-head"><span class="chain-lesson-kicker">今日产业链小课</span>${{background ? '<span class="chain-lesson-mode">背景知识课</span>' : ""}}</div><h2>${{esc(chain.chain_name || chain.title)}}</h2>${{background && !isPlaceholderValue(chain.background_note) ? `<p class="chain-lesson-note">${{esc(chain.background_note)}}</p>` : ""}}<div class="chain-lesson-body">${{blocks.join("")}}</div></section>`;
      }};

      function renderIndustry(chain) {{
        if (!chain) return "";
        if (chain.chain_name || chain.macro_overview) return renderResearchIndustry(chain);
        if (!Array.isArray(chain.stages) || !chain.stages.length) return "";
        const chainNodes = chain.stages.flatMap((stage) => stage.items || []);
        const preferredNode = String(chain.default_open || "").trim();
        const defaultNode = preferredNode && chainNodes.some((item) => item.name === preferredNode)
          ? preferredNode
          : (chainNodes[0]?.name || "");
        let defaultOpened = false;
        const stages = chain.stages.map((stage) => `
          <section class="industry-stage">
            <h3>${{esc(stage.layer)}}</h3>
            ${{(stage.items || []).map((item) => {{
              const isDefault = !defaultOpened && item.name === defaultNode;
              if (isDefault) defaultOpened = true;
              return `
              <details class="industry-node"${{isDefault ? " open" : ""}}>
                <summary><span class="node-name">${{esc(item.name)}}</span><span class="node-chevron" aria-hidden="true">⌄</span></summary>
                <div class="node-content">
                  <div class="node-row"><span class="node-label">它做什么</span><span>${{esc(item.role)}}</span></div>
                  <div class="node-row"><span class="node-label">说白了</span><span>${{esc(item.plain)}}</span></div>
                  <div class="node-row"><span class="node-label">典型角色</span><span>${{esc((item.examples || []).join("、"))}}</span></div>
                  <div class="node-row"><span class="node-label is-risk">可能卡点</span><span>${{esc(item.bottleneck)}}</span></div>
                  <div class="node-row"><span class="node-label is-power">议价权</span><span>${{esc(item.power)}}</span></div>
                </div>
              </details>`;
            }}).join("")}}
          </section>
        `).join("");
        const sources = (chain.sources || []).map((source) =>
          `<a href="${{esc(source.url)}}" target="_blank" rel="noopener noreferrer">${{esc(source.name)}}原文 ↗</a>`
        ).join("");
        const concepts = (chain.concepts || []).map((concept) =>
          `<p><b>${{esc(concept.term)}}</b>：${{esc(concept.plain)}}</p>`
        ).join("");

        return `
          <section class="industry-card" aria-label="每日产业链分析">
            <p class="industry-kicker">每日产业链练习 · 今天换一条链</p>
            <h2>${{esc(chain.title)}}</h2>
            <p class="industry-trigger">${{esc(chain.trigger)}}</p>
            <div class="industry-sources">${{sources}}</div>
            <div class="industry-flow">${{stages}}</div>
            <div class="industry-analysis">
              <h3>变化点</h3><p>${{esc(chain.change)}}</p>
              <h3>透过现象看本质</h3><p>${{esc(chain.essence)}}</p>
              <h3>什么会推翻判断</h3><p>${{esc(chain.counter_evidence)}}</p>
            </div>
            <div class="industry-concepts"><h3>概念与白话</h3>${{concepts}}</div>
            <div class="industry-question"><h3>轮到你判断</h3><p>${{esc(chain.question)}}</p></div>
          </section>`;
      }}

      const SCORE_LABELS = {{
        news_importance: "新闻重要性",
        reliability: "信息可靠性",
        long_term_impact: "长期影响力",
        business_value: "商业价值",
        follow_up_value: "后续关注价值"
      }};
      const QUALITY_LABELS = {{
        source_reliability: "来源可靠性",
        information_completeness: "信息完整性",
        fact_verification: "事实核实度",
        analysis_value: "分析价值"
      }};
      const CONTENT_LABELS = {{
        facts: "事实",
        inferences: "推断",
        forecasts: "预测",
        unverified: "无法核实"
      }};
      const SOURCE_TYPE_LABELS = {{
        official_announcement: "官方公告",
        official_media: "官方媒体",
        original_report: "原创报道",
        repost: "转载报道",
        unknown: "来源类型未知"
      }};
      const sourceProofLabel = (item) => {{
        if (item.verification_status === "multi_source") {{
          return `多源验证 ${{Number(item.corroboration_count || 2)}}`;
        }}
        if (item.verification_status === "needs_cross_check") {{
          return "单一来源·待交叉核实";
        }}
        return "单一来源";
      }};
      const sourceEvidenceLinks = (item) => {{
        const refs = Array.isArray(item.source_evidence) ? item.source_evidence : [];
        if (!refs.length) return "";
        return `<div class="source-evidence-links">${{refs.map((ref) =>
          `<a href="${{esc(ref.source_url)}}" target="_blank" rel="noopener noreferrer">${{esc(ref.source_name || "来源")}}</a>`
        ).join("")}}</div>`;
      }};
      const displayValue = (value) => esc(
        typeof value === "string" ? value : JSON.stringify(value, null, 2)
      ).replace(/\\n/g, "<br>");
      const DEEP_VALUE_LABELS = {{
        text: "内容", summary: "概述", description: "说明", role: "作用",
        judgment: "判断", evidence: "依据", uncertainty: "不确定性",
        entity: "对象", reason: "原因"
      }};
      const DRIVEN_LABELS = {{
        actual_order: "已获实际订单",
        potential_opportunity: "潜在业务机会",
        concept_related: "仅概念关联",
        pressure: "承压"
      }};
      const CLAIM_LABELS = {{
        verified_fact: "已证实事实",
        public_support: "公开资料支持",
        reasonable_inference: "合理推测",
        unverified: "尚待验证"
      }};
      const RELATIONSHIP_LABELS = {{
        actual_business: "真实业务关系",
        concept_only: "仅概念关联",
        unclear: "关系尚不明确"
      }};
      const PLACEHOLDER_VALUES = ["无法判断", "尚未核实", "目前无法判断", "目前无法核实"];
      const isPlaceholderValue = (value) => {{
        if (value == null) return true;
        if (typeof value === "string") {{
          const text = value.trim();
          return !text || PLACEHOLDER_VALUES.includes(text) || text.startsWith("本次素材未提供");
        }}
        if (Array.isArray(value)) return !value.length || value.every(isPlaceholderValue);
        if (typeof value === "object") {{
          const keys = Object.keys(value);
          return !keys.length || keys.every((key) => isPlaceholderValue(value[key]));
        }}
        return false;
      }};
      const deepNestedDisplay = (value) => {{
        if (isPlaceholderValue(value)) return "";
        if (typeof value === "string") return esc(value).replace(/\\n/g, "<br>");
        if (typeof value !== "object") return esc(String(value));
        if (Array.isArray(value)) {{
          return value.filter((item) => !isPlaceholderValue(item)).map((item) =>
            `<div class="deep-nested-row"><span>${{deepNestedDisplay(item)}}</span></div>`
          ).join("");
        }}
        const rows = Object.entries(value)
          .filter(([, item]) => !isPlaceholderValue(item))
          .map(([key, item]) =>
            `<div class="deep-nested-row"><b>${{esc(DEEP_VALUE_LABELS[key] || key)}}</b><span>${{deepNestedDisplay(item)}}</span></div>`
          ).join("");
        return rows;
      }};
      const renderDeepIndustry = (value) => {{
        if (!value || typeof value !== "object" || Array.isArray(value)) return deepNestedDisplay(value);
        const rows = [["上游", "upstream"], ["中游", "midstream"], ["下游", "downstream"]]
          .filter(([, key]) => !isPlaceholderValue(value[key]))
          .map(([label, key]) =>
            `<div class="deep-chain-row"><b>${{label}}</b><div>${{deepNestedDisplay(value[key])}}</div></div>`
          ).join("");
        return `<div class="deep-chain">${{rows || deepNestedDisplay(value)}}</div>`;
      }};
      const renderDeepWinners = (value) => {{
        if (!Array.isArray(value)) return deepNestedDisplay(value);
        const rows = value.map((item) => {{
          if (typeof item === "string") return isPlaceholderValue(item) ? "" : `<li>${{deepNestedDisplay(item)}}</li>`;
          if (!item || typeof item !== "object") return "";
          const entity = item.entity || item.name || "未命名对象";
          if (isPlaceholderValue(entity)) return "";
          const drivenBy = String(item.driven_by || "");
          const drivenLabel = DRIVEN_LABELS[drivenBy] || "影响性质未说明";
          const drivenClass = DRIVEN_LABELS[drivenBy] ? drivenBy : "unknown";
          const reason = item.reason || item.description || "";
          const reasonHTML = isPlaceholderValue(reason) ? "" : `<p>${{deepNestedDisplay(reason)}}</p>`;
          return `<article class="impact-row"><div class="impact-head"><strong>${{esc(entity)}}</strong><span class="impact-badge is-${{drivenClass}}">${{drivenLabel}}</span></div>${{reasonHTML}}</article>`;
        }}).join("");
        return `<div class="impact-list">${{rows}}</div>`;
      }};
      const renderDeepTrends = (value) => {{
        if (!value || typeof value !== "object" || Array.isArray(value)) return deepNestedDisplay(value);
        const rows = [["短期 · 1至7天", "short_term"], ["中期 · 1至3个月", "medium_term"], ["长期 · 1至3年", "long_term"]]
          .filter(([, key]) => !isPlaceholderValue(value[key]))
          .map(([label, key]) =>
            `<article class="trend-card"><h5>${{label}}</h5>${{deepNestedDisplay(value[key])}}</article>`
          ).join("");
        return rows || deepNestedDisplay(value);
      }};
      const renderDeepList = (value) => {{
        if (!Array.isArray(value)) return deepNestedDisplay(value);
        const rows = value.filter((item) => !isPlaceholderValue(item))
          .map((item) => `<li>${{deepNestedDisplay(item)}}</li>`).join("");
        return rows ? `<ul class="analysis-list">${{rows}}</ul>` : '<span class="deep-empty">暂无信息</span>';
      }};
      const renderEvidenceLinks = (urls) => {{
        if (!Array.isArray(urls) || !urls.length) return "";
        const links = urls.map((url, index) => {{
          let label = "";
          try {{
            const parsed = new URL(url);
            label = `${{parsed.host}}${{parsed.pathname}}`.slice(0, 78);
          }} catch {{ label = `证据${{index + 1}}`; }}
          return `<a href="${{esc(url)}}" target="_blank" rel="noopener noreferrer">${{esc(label)}}</a>`;
        }}).join("");
        return `<div class="evidence-links">${{links}}</div>`;
      }};
      const renderClaimEvidence = (value) => {{
        if (!Array.isArray(value)) return deepNestedDisplay(value);
        const cards = value.map((item) => {{
          if (!item || typeof item !== "object") return "";
          const classification = item.classification || "unverified";
          const label = CLAIM_LABELS[classification] || "尚待验证";
          const claim = isPlaceholderValue(item.claim) ? "" : `<strong>${{deepNestedDisplay(item.claim)}}</strong>`;
          const explanation = isPlaceholderValue(item.explanation) ? "" : `<p>${{deepNestedDisplay(item.explanation)}}</p>`;
          const links = renderEvidenceLinks(item.evidence_urls || []);
          if (!claim && !explanation && !links) return "";
          return `<article class="evidence-card"><span class="evidence-badge is-${{esc(classification)}}">${{esc(label)}}</span>${{claim}}${{explanation}}${{links}}</article>`;
        }}).join("");
        return cards ? `<div class="evidence-list">${{cards}}</div>` : '<span class="deep-empty">暂无证据记录</span>';
      }};
      const renderAnalysisSections = (value) => {{
        if (!Array.isArray(value)) return deepNestedDisplay(value);
        const cards = value
          .filter((item) => item && typeof item === "object" && !isPlaceholderValue(item.content))
          .map((item) => `<article class="analysis-section-card"><h5>${{deepNestedDisplay(item.title || "分析")}}</h5><p>${{deepNestedDisplay(item.content)}}</p>${{renderEvidenceLinks(item.evidence_urls || [])}}</article>`)
          .join("");
        return `<div class="analysis-section-list">${{cards}}</div>`;
      }};
      const renderCounterEvidence = (value) => {{
        if (!Array.isArray(value)) return deepNestedDisplay(value);
        if (!value.length) return '<span class="deep-empty">暂未发现相反证据，仍需继续观察。</span>';
        const cards = value.map((item) => {{
          if (!item || typeof item !== "object") return "";
          const claim = isPlaceholderValue(item.claim) ? "" : `<strong>${{deepNestedDisplay(item.claim)}}</strong>`;
          const explanation = isPlaceholderValue(item.explanation) ? "" : `<p>${{deepNestedDisplay(item.explanation)}}</p>`;
          const links = renderEvidenceLinks(item.evidence_urls || []);
          if (!claim && !explanation && !links) return "";
          return `<article class="counter-card">${{claim}}${{explanation}}${{links}}</article>`;
        }}).join("");
        return cards ? `<div class="counter-list">${{cards}}</div>` : '<span class="deep-empty">暂未发现相反证据，仍需继续观察。</span>';
      }};
      const renderEnterpriseRoles = (value) => {{
        if (!Array.isArray(value)) return deepNestedDisplay(value);
        if (!value.length) return '<span class="deep-empty">本次新闻未识别出可直接核验的企业关系。</span>';
        const cards = value.map((item) => {{
          if (!item || typeof item !== "object") return "";
          const relationship = item.relationship || "unclear";
          const relationshipLabel = RELATIONSHIP_LABELS[relationship] || "关系尚不明确";
          const financialLabel = item.financial_status === "supported" ? "公开财务数据" : "财务数据尚未核实";
          const financial = isPlaceholderValue(item.financial_data)
            ? ""
            : `<p><b>${{financialLabel}}</b>${{deepNestedDisplay(item.financial_data)}}</p>`;
          const role = isPlaceholderValue(item.role) ? "" : `<p><b>链条位置</b>${{deepNestedDisplay(item.role)}}</p>`;
          const evidence = isPlaceholderValue(item.public_evidence) ? "" : `<p><b>公开依据</b>${{deepNestedDisplay(item.public_evidence)}}</p>`;
          return `<article class="enterprise-card"><div class="enterprise-head"><strong>${{deepNestedDisplay(item.company || "未命名企业")}}</strong><span class="relationship-badge is-${{esc(relationship)}}">${{esc(relationshipLabel)}}</span></div>${{role}}${{evidence}}${{financial}}${{renderEvidenceLinks(item.evidence_urls || [])}}</article>`;
        }}).join("");
        return `<div class="enterprise-list">${{cards}}</div>`;
      }};
      const renderDeepField = (key, value) => {{
        if (key === "industry_chain") return renderDeepIndustry(value);
        if (key === "winners_losers") return renderDeepWinners(value);
        if (key === "trends") return renderDeepTrends(value);
        if (key === "risks" || key === "watch_metrics") return renderDeepList(value);
        if (key === "claim_evidence") return renderClaimEvidence(value);
        if (key === "analysis_sections") return renderAnalysisSections(value);
        if (key === "counter_evidence") return renderCounterEvidence(value);
        if (key === "enterprise_roles") return renderEnterpriseRoles(value);
        return deepNestedDisplay(value);
      }};

      const deepQuickTake = (report) => {{
        for (const key of ["independent_judgment", "core_logic", "event_explanation"]) {{
          if (isPlaceholderValue(report[key])) continue;
          const text = String(report[key]).replace(/\\s+/g, " ").trim();
          const first = text.match(/^.*?[。！？]/)?.[0] || text;
          return first.length > 96 ? `${{first.slice(0, 95).replace(/[，、；：,;:\\s]+$/, "")}}…` : first;
        }}
        return "";
      }};

      const renderTopEvents = (data) => {{
        const events = Array.isArray(data.top_events) ? data.top_events.slice(0, 5) : [];
        if (!events.length) return "";
        const allItems = data.news_items && data.news_items.length
          ? data.news_items
          : (data.sections || []).flatMap((section) => section.items || []);
        const tagClasses = {{"实质落地": "is-landed", "博弈升温": "is-rising", "情绪嘴炮": "is-talk"}};
        const fields = [
          ["发生了什么", "delta"],
          ["为什么会发生", "why_it_happened"],
          ["和普通人有什么关系", "impact"],
          ["接下来看什么", "watch_next"]
        ];
        const cards = events.map((event, index) => {{
          const tag = String(event.signal_tag || "");
          if (!event.event_title || !tagClasses[tag]) return "";
          const sourceLinks = (event.source_ids || []).map((sourceId) => {{
            const source = allItems[Number(sourceId) - 1];
            if (!source) return "";
            const url = source.source_url || source.url || "";
            const label = `#${{sourceId}} ${{source.source_name || "原文"}}`;
            return url
              ? `<a href="${{esc(url)}}" target="_blank" rel="noopener noreferrer">${{esc(label)}}</a>`
              : `<span>${{esc(label)}}</span>`;
          }}).join("");
          const fieldHTML = fields.map(([label, key]) =>
            isPlaceholderValue(event[key]) ? "" :
              `<div class="signal-field"><span>${{label}}</span><p>${{esc(event[key])}}</p></div>`
          ).join("");
          const blindspot = isPlaceholderValue(event.blindspot)
            ? ""
            : `<p><b>报道盲区</b>${{esc(event.blindspot)}}</p>`;
          return `<article class="signal-card ${{tagClasses[tag]}}"><div class="signal-card-head"><span class="signal-index">${{String(index + 1).padStart(2, "0")}}</span></div><h3>${{esc(event.event_title)}}</h3><div class="signal-fields">${{fieldHTML}}</div><details class="signal-detail"><summary>判断依据与盲区</summary><p><b>信号类型</b>${{esc(tag)}}</p>${{blindspot}}<div class="signal-sources">${{sourceLinks}}</div></details></article>`;
        }}).join("");
        if (!cards) return "";
        const folded = (data.folded_ids || []).length
          ? `<span>其余 ${{data.folded_ids.length}} 条已放在完整列表中</span>`
          : "";
        return `<section class="signal-section" aria-label="今日 Top 5 信号"><div class="signal-heading"><div><h2>今日 Top 5 信号</h2><p>先看变化，再决定是否深挖</p></div>${{folded}}</div><div class="signal-grid">${{cards}}</div></section>`;
      }};

      const wrapAdvanced = (title, body) => body
        ? `<details class="advanced-section"><summary>${{esc(title)}}</summary><div class="advanced-body">${{body}}</div></details>`
        : "";

      function renderDeepReports(data) {{
        const reports = data.deep_reports || [];
        if (!reports.length) return "";
        const cards = reports.map((report, index) => {{
          if (report.status === "failed") {{
            return `<details class="deep-report"><summary><span>${{String(index + 1).padStart(2, "0")}} · ${{esc(report.title || "重点新闻")}}</span><span class="node-chevron">⌄</span></summary><div class="deep-report-body"><p class="deep-failure">本期深度分析生成失败，${{esc(report.error || "原因未知")}}</p></div></details>`;
          }}
          const fields = [
            ["事件解读", "event_explanation"],
            ["背景分析", "background"],
            ["核心逻辑", "core_logic"],
            ["产业链分析", "industry_chain"],
            ["受益方与受冲击方", "winners_losers"],
            ["商业价值", "business_value"],
            ["市场预期差", "expectation_gap"],
            ["风险分析", "risks"],
            ["未来趋势", "trends"],
            ["后续观察指标", "watch_metrics"],
            ["AI 独立判断", "independent_judgment"],
            ["分类型分析", "analysis_sections"],
            ["可信度与证据", "claim_evidence"],
            ["相反证据", "counter_evidence"],
            ["企业业务核实", "enterprise_roles"]
          ];
          const body = fields
            .filter(([, key]) => !isPlaceholderValue(report[key]))
            .map(([label, key]) =>
              `<section><h4>${{label}}</h4><div>${{renderDeepField(key, report[key] || "")}}</div></section>`
            ).join("");
          const source = report.source_url
            ? `<a class="src-link" href="${{esc(report.source_url)}}" target="_blank" rel="noopener noreferrer">查看${{esc(report.source_name || "原文")}}原文 ↗</a>`
            : "";
          const quickTake = deepQuickTake(report);
          return `<details class="deep-report"><summary><span class="deep-summary-main"><span class="deep-summary-title">${{String(index + 1).padStart(2, "0")}} · ${{esc(report.title || "重点新闻")}}</span>${{quickTake ? `<span class="deep-quick-take">${{esc(quickTake)}}</span>` : ""}}</span><span class="node-chevron">⌄</span></summary><div class="deep-report-body">${{body}}${{source}}</div></details>`;
        }}).join("");
        return `<section class="deep-section" aria-label="重点深度分析"><div class="deep-heading"><h2>重点深度分析</h2><span>${{reports.length}} 份</span></div>${{cards}}</section>`;
      }}

      function renderHistory(data) {{
        const followups = data.history_followups || [];
        const followupHTML = followups.length ? `
          <section class="history-section"><h2>今日判断复盘</h2>
          ${{followups.map((item) => {{
            const label = {{hit: "判断命中", miss: "判断偏差", unclear: "证据不足"}}[item.result] || "证据不足";
            return `<article class="history-followup"><strong>${{label}}</strong><p><b>此前判断</b>${{displayValue(item.prior_claim || "")}}</p><p><b>新增事实</b>${{displayValue(item.new_fact || "")}}</p><p><b>复盘说明</b>${{displayValue(item.explanation || "")}}</p></article>`;
          }}).join("")}}</section>` : "";
        const serverDates = data.history_index?.dates || [];
        const localArchive = loadLocalHistory();
        const localDates = Object.keys(localArchive).sort().reverse();
        const localButtons = localDates.slice(0,30)
          .map((date) => `<button type="button" data-history-date="${{esc(date)}}">${{esc(date)}}</button>`)
          .join("");
        const serverLinks = serverDates.slice(0,30)
          .filter((entry) => !localArchive[entry.date])
          .map((entry) => `<a href="./history/${{esc(entry.date)}}.html">${{esc(entry.date)}}</a>`)
          .join("");
        const indexHTML = localDates.length || serverDates.length ? `
          <section class="history-index"><h2>历史简报</h2><div class="history-links">
          ${{localButtons}}${{serverLinks}}
          </div></section>` : "";
        return followupHTML + indexHTML;
      }}

      function renderBrief(data) {{
        currentData = data;
        saveCachedBrief(data);
        archiveBrief(data);
        hideLoadError();
        loadReadSet(data.date);
        const sections = data.sections || [];
        const total = sections.reduce((sum, s) => sum + (s.items || []).length, 0);

        document.title = `${{data.date}} 每日热点简报`;
        document.getElementById("pageTitle").textContent = `${{data.date}} 每日热点简报`;
        document.getElementById("liveStatus").innerHTML =
          `<span class="live-dot"></span>更新于 ${{esc(data.updated_at || "--:--")}}`;
        const allItems = sections.flatMap((s) => s.items || []);
        const focusItems = data.focus_items?.length ? data.focus_items : allItems.slice(0, 5);
        document.getElementById("metaCount").textContent =
          data.top_events?.length
            ? `今天先看 ${{data.top_events.length}} 个信号 · 共 ${{total}} 条`
            : `今天先看 ${{focusItems.length}} 条 · 共 ${{total}} 条`;
        document.getElementById("fullCount").textContent = `${{total}} 条`;
        document.getElementById("signalMount").innerHTML = renderTopEvents(data);
        document.getElementById("industryMount").innerHTML =
          renderChainLesson(data.industry_chain) +
          wrapAdvanced(
            "展开看完整上下游与利润分配",
            renderIndustry(data.industry_chain)
          );
        document.getElementById("deepReportsMount").innerHTML = wrapAdvanced(
          "展开看深度分析",
          renderDeepReports(data)
        );
        const historyHTML = renderHistory(data);
        document.getElementById("historyFollowupsMount").innerHTML = historyHTML;
        document.getElementById("historyIndexMount").innerHTML = "";
        loadingSkeleton.hidden = true;
        syncSpoilers();
        syncCognitiveTagUI();

        document.getElementById("focusMount").innerHTML = data.top_events?.length ? "" : (focusItems.length ? `
          <section class="focus-card" aria-label="今日优先阅读">
            <div class="focus-label">先看这 ${{focusItems.length}} 条 · 其余新闻已折叠</div>
            <div class="focus-list">
              ${{focusItems.map((it, i) => `
                <article class="focus-item">
                  <span class="focus-rank">0${{i + 1}} · ${{i < 3 ? "重点" : "跟进"}}</span>
                  <h3>${{esc(it.title)}}</h3>
                  <p>${{esc(it.summary)}}</p>
                  ${{it.impact && !isPlaceholderValue(it.impact) ? `<p><strong>为什么值得看：</strong>${{esc(it.impact)}}</p>` : ""}}
                  <a class="src-link" href="${{esc(it.url || it.source_url || "")}}" rel="noopener noreferrer"
                     target="_blank">查看${{esc(it.source_name)}}原文 ↗</a>
                </article>
              `).join("")}}
            </div>
          </section>` : "");

        document.getElementById("navMount").innerHTML =
          `<button type="button" class="category-filter active" data-category-filter="all" aria-pressed="true">全部</button>` +
          CATEGORY_DEFINITIONS
            .map((category) => `<button type="button" class="category-filter" data-category-filter="${{esc(category.id)}}" aria-pressed="false">${{esc(category.name)}}</button>`)
            .join("");

        document.getElementById("mainMount").innerHTML = sections.map((s) => `
          <section class="news-section" id="sec-${{esc(s.id)}}">
            <div class="sec-head">
              <h2>${{esc(s.name)}}</h2>
              <span class="sec-count">${{(s.items || []).length}} 条</span>
            </div>
            ${{(s.items || []).map((it, idx) => {{
              const isHigh = it.importance === "high";
              return `
                <article class="news-card ${{isHigh ? "is-high" : ""}}" id="${{esc(it.id)}}" data-id="${{esc(it.id)}}">
                  <div class="card-head">
                    <span class="idx">${{String(idx + 1).padStart(2, "0")}}</span>
                    <h3>${{esc(it.title)}}${{isHigh ? '<span class="badge-high">焦点</span>' : ""}}</h3>
                    <button type="button" class="read-btn" data-toggle-read="${{esc(it.id)}}">未读</button>
                  </div>
                  <p class="news-meta">${{esc(it.news_type_label || it.category_name || s.name)}} · ${{esc(it.published_at_label || it.published_at || "发布时间未知")}} · ${{esc(it.source_name || "原文")}}</p>
                  <div class="source-proofs"><span>${{esc(SOURCE_TYPE_LABELS[it.source_type] || SOURCE_TYPE_LABELS.unknown)}}</span><span>${{esc(sourceProofLabel(it))}}</span></div>
                  ${{sourceEvidenceLinks(it)}}
                  <p class="summary">${{esc(it.summary)}}</p>
                  ${{it.background ? `<p class="news-background"><b>背景</b> ${{esc(it.background)}}</p>` : ""}}
                  ${{it.impact && !isPlaceholderValue(it.impact) ? `<p class="impact"><strong>为什么值得看：</strong>${{esc(it.impact)}}</p>` : ""}}
                  ${{it.scores ? `<div class="score-grid">${{Object.entries(SCORE_LABELS).map(([key, label]) => `<span>${{label}} <b>${{Number(it.scores[key] || 0)}}/10</b></span>`).join("")}}</div>` : ""}}
                  ${{it.quality_scores ? `<div class="score-grid quality-grid">${{Object.entries(QUALITY_LABELS).map(([key, label]) => `<span>${{label}} <b>${{Number(it.quality_scores[key] || 0)}}/10</b></span>`).join("")}}</div>` : ""}}
                  ${{it.score_rationale ? `<p class="score-rationale"><b>评分依据</b> ${{esc(it.score_rationale)}}</p>` : ""}}
                  ${{it.content_labels ? `<div class="content-labels">${{Object.entries(CONTENT_LABELS).map(([key, label]) => `<span>${{label}} ${{(it.content_labels[key] || []).length}}</span>`).join("")}}</div>` : ""}}
                  <div class="card-foot">
                    <a class="src-link" href="${{esc(it.url || it.source_url || "")}}" data-mark-read="${{esc(it.id)}}" rel="noopener noreferrer" target="_blank">
                      查看${{esc(it.source_name)}}原文 ↗
                    </a>
                  </div>
                </article>`;
            }}).join("")}}
          </section>
        `).join("");

        syncReadUI();
      }}

      function buildPlainText(data) {{
        const lines = [`# ${{data.date}} 每日热点简报（更新于 ${{data.updated_at}}）`, ""];
        if ((data.top_3 || []).length) {{
          lines.push("## 今日 Top 3");
          data.top_3.forEach((t, i) => lines.push(`${{i + 1}}. ${{t.headline}}`));
          lines.push("");
        }}
        (data.sections || []).forEach((s) => {{
          lines.push(`## ${{s.name}}`);
          (s.items || []).forEach((it, i) => {{
            const tag = it.importance === "high" ? "【焦点】" : "";
            lines.push(`${{String(i + 1).padStart(2, "0")}}. ${{tag}}${{it.title}}`);
            lines.push(`    ${{it.summary}}`);
            if (it.impact) lines.push(`    为什么值得看：${{it.impact}}`);
            lines.push(`    来源：${{it.source_name}} (${{it.url}})`);
          }});
          lines.push("");
        }});
        return lines.join("\\n").trim();
      }}

      const refreshBtn = document.getElementById("refreshBtn");
      const applyUpdateBtn = document.getElementById("applyUpdateBtn");
      const retryBtn = document.getElementById("retryBtn");

      async function requestLatest() {{
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), UPDATE_TIMEOUT_MS);
        try {{
          const res = await fetch(`${{DATA_URL}}?t=${{Date.now()}}`, {{
            cache: "no-store",
            signal: controller.signal
          }});
          if (!res.ok) throw new Error("HTTP " + res.status);
          return await res.json();
        }} finally {{
          clearTimeout(timeoutId);
        }}
      }}

      function applyPendingUpdate() {{
        if (!pendingData) return;
        renderBrief(pendingData);
        pendingData = null;
        updateBanner.hidden = true;
      }}

      async function checkUpdate(mode = "background") {{
        if (location.protocol === "file:" || updateInFlight) return;
        updateInFlight = true;
        const manual = mode === "manual";
        if (manual) refreshBtn.textContent = "检查中...";
        if (!hasReadableContent(currentData)) {{
          loadingSkeleton.hidden = false;
          progressText.hidden = true;
        }}

        try {{
          const fresh = await requestLatest();
          const changed = fresh.version !== currentData.version ||
            fresh.updated_at !== currentData.updated_at;
          hideLoadError();
          if (changed && manual) {{
            renderBrief(fresh);
            pendingData = null;
            updateBanner.hidden = true;
          }} else if (changed) {{
            pendingData = fresh;
            updateBanner.hidden = false;
          }}
          if (manual) refreshBtn.textContent = changed ? "已更新 ✓" : "已是最新";
        }} catch (error) {{
          const message = error?.name === "AbortError"
            ? "请求超时，请检查网络后点击重试。"
            : (hasReadableContent(currentData)
              ? "更新失败，正在显示上次内容。"
              : "简报加载失败，请检查网络后重试。");
          if (manual || !hasReadableContent(currentData)) {{
            showLoadError(message);
          }} else {{
            showLoadError("暂时无法检查更新，当前内容仍可正常阅读。");
          }}
          if (manual) refreshBtn.textContent = "更新失败";
        }} finally {{
          updateInFlight = false;
          loadingSkeleton.hidden = true;
          if (manual) setTimeout(() => (refreshBtn.textContent = "检查更新"), 1600);
        }}
      }}

      document.addEventListener("click", (e) => {{
        const categoryButton = e.target.closest("[data-category-filter]");
        if (categoryButton) {{
          const selected = categoryButton.dataset.categoryFilter;
          document.querySelectorAll("[data-category-filter]").forEach((button) => {{
            const active = button === categoryButton;
            button.classList.toggle("active", active);
            button.setAttribute("aria-pressed", String(active));
          }});
          document.querySelectorAll(".news-section").forEach((section) => {{
            section.hidden = selected !== "all" && section.id !== `sec-${{selected}}`;
          }});
          document.getElementById("fullBrief").open = true;
          return;
        }}
        const historyButton = e.target.closest("[data-history-date]");
        if (historyButton) {{
          const archived = loadLocalHistory()[historyButton.dataset.historyDate];
          if (archived) renderArchivedBrief(archived);
          return;
        }}
        const spoiler = e.target.closest("[data-spoiler-key]");
        if (spoiler && !spoiler.classList.contains("revealed")) {{
          revealSpoiler(spoiler);
          return;
        }}
        const cognitiveTag = e.target.closest("[data-cognitive-tag]");
        if (cognitiveTag) {{
          toggleCognitiveTag(cognitiveTag.dataset.cognitiveTag);
          return;
        }}
        const toggleBtn = e.target.closest("[data-toggle-read]");
        if (toggleBtn) {{
          const id = toggleBtn.dataset.toggleRead;
          readSet.has(id) ? readSet.delete(id) : readSet.add(id);
          syncReadUI();
          return;
        }}
        const link = e.target.closest("[data-mark-read]");
        if (link) {{
          readSet.add(link.dataset.markRead);
          syncReadUI();
        }}
      }});

      document.addEventListener("keydown", (e) => {{
        if (e.key !== "Enter" && e.key !== " ") return;
        const spoiler = e.target.closest("[data-spoiler-key]");
        if (!spoiler) return;
        e.preventDefault();
        revealSpoiler(spoiler);
      }});

      refreshBtn.addEventListener("click", () => checkUpdate("manual"));
      applyUpdateBtn.addEventListener("click", applyPendingUpdate);
      retryBtn.addEventListener("click", () => checkUpdate("manual"));
      document.getElementById("historyDialogClose").addEventListener("click", () => {{
        const dialog = document.getElementById("historyDialog");
        if (typeof dialog.close === "function") dialog.close();
        else dialog.removeAttribute("open");
      }});
      document.getElementById("historyDialog").addEventListener("click", (event) => {{
        if (event.target.id === "historyDialog") {{
          event.currentTarget.close();
        }}
      }});
      document.addEventListener("visibilitychange", () => {{
        if (document.visibilityState === "visible") checkUpdate("background");
      }});

      const root = document.documentElement;
      const savedTheme = localStorage.getItem("brief_theme");
      if (savedTheme) root.setAttribute("data-theme", savedTheme);
      document.getElementById("themeBtn").addEventListener("click", () => {{
        const isDark = root.getAttribute("data-theme") === "dark" ||
          (!root.getAttribute("data-theme") && window.matchMedia("(prefers-color-scheme: dark)").matches);
        const next = isDark ? "light" : "dark";
        root.setAttribute("data-theme", next);
        localStorage.setItem("brief_theme", next);
      }});

      const copyBtn = document.getElementById("copyBtn");
      copyBtn.addEventListener("click", async () => {{
        try {{
          await navigator.clipboard.writeText(buildPlainText(currentData));
          copyBtn.textContent = "已复制 ✓";
          setTimeout(() => (copyBtn.textContent = "复制"), 1600);
        }} catch {{
          alert("复制失败，请检查剪贴板权限");
        }}
      }});

      if ("serviceWorker" in navigator) {{
        window.addEventListener("load", () => {{
          navigator.serviceWorker.register("./sw.js").catch(() => {{}});
        }});
      }}

      const cachedData = loadCachedBrief();
      if (cachedData?.date) archiveBrief(cachedData);
      const startupData = cachedData &&
        Number(cachedData.version || 0) > Number(currentData.version || 0)
        ? cachedData
        : currentData;
      if (hasReadableContent(startupData)) {{
        renderBrief(startupData);
      }} else {{
        loadingSkeleton.hidden = false;
        progressText.hidden = true;
      }}
      checkUpdate("background");
    }})();
  </script>
</body>
</html>"""


def write_history_pages(history_dir: Path, output_dir: Path) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    index_path = history_dir / "index.json"
    index = {"dates": []}
    if index_path.exists():
        index = json.loads(index_path.read_text(encoding="utf-8"))
    for path in history_dir.glob("*.json"):
        if path.name == "index.json":
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        data["history_index"] = index
        (output_dir / f"{path.stem}.html").write_text(
            render_html(data, json_url="../latest.json"),
            encoding="utf-8",
        )
    if index_path.exists():
        shutil.copy2(index_path, output_dir / "index.json")
    return index


SAMPLE_DATA = {
    "date": "2026-11-21",
    "top_3": [
        {"ref_id": "world-01", "headline": "示例：配置 DEEPSEEK_API_KEY 后将自动抓取每日真实热点"},
    ],
    "industry_chain": {
        "chain_name": "AI芯片与算力产业链",
        "macro_overview": {
            "nature": "算力需求扩张与供应链约束并存",
            "profit_pool": "超额利润集中于先进芯片、制造设备和高端服务器环节",
            "key_kpi": "云端AI资本开支、先进制程产能利用率",
            "expectation_gap": "大众看模型热度，机构更看订单兑现和算力成本",
        },
        "core_nodes": [
            {
                "stage": "上游",
                "node_title": "半导体设备",
                "summary": "提供制造先进芯片所需设备",
                "business_model": "高单价设备销售，验收确认收入，现金流受扩产周期影响",
                "moat_and_power": "先进设备技术壁垒高，合格供应商少，对晶圆厂议价权较强",
                "representative_players": "应用材料覆盖沉积刻蚀设备，ASML主导高端光刻机",
                "news_catalyst": "【技术验证/远期催化】算力扩张提升设备需求，但收入取决于扩产落地",
            },
            {
                "stage": "中游",
                "node_title": "AI芯片设计",
                "summary": "设计训练与推理所需的算力芯片",
                "business_model": "芯片销售与平台生态并行，研发投入高，规模量产后现金流改善",
                "moat_and_power": "软件生态和先进制程供应形成壁垒，龙头对下游议价权强",
                "representative_players": "英伟达掌握训练芯片生态，AMD提供通用GPU替代方案",
                "news_catalyst": "【实质订单驱动】云厂商资本开支增加可直接转化为高端芯片订单",
            },
            {
                "stage": "下游",
                "node_title": "云数据中心",
                "summary": "采购服务器并向企业出租算力",
                "business_model": "按算力使用量收费，前期资本开支重，回款取决于企业续费",
                "moat_and_power": "规模、能源和客户入口形成壁垒，超大云厂商对芯片商有采购议价权",
                "representative_players": "亚马逊AWS和微软Azure均为全球头部云基础设施提供方",
                "news_catalyst": "【实质订单驱动】企业AI需求提升可推动云收入和服务器采购同步增长",
            },
        ],
        "cognitive_takeaway": {
            "tag": "#卖水人逻辑",
            "insight": "需求扩张时，越难替代且先收钱的环节越容易沉淀利润",
        },
    },
    "sections": [
        {
            "id": "world",
            "name": "国际动态",
            "items": [
                {
                    "id": "world-01",
                    "importance": "high",
                    "title": "系统已就绪（当前为内置示例）",
                    "summary": "在 GitHub 仓库 Settings -> Secrets 中添加 DEEPSEEK_API_KEY 后，每天早8点将自动抓取并更新。",
                    "impact": "支持手机端添加到主屏幕、深色模式与已读进度保存。",
                    "source_name": "GitHub",
                    "url": "https://github.com",
                }
            ],
        }
    ],
}


def main():
    parser = argparse.ArgumentParser(description="清洗简报 JSON 并生成支持实时热更新的静态页")
    parser.add_argument("-i", "--input", help="输入的 JSON 文件路径（不传则使用内置示例）")
    parser.add_argument("-o", "--output", default="index.html", help="输出的 HTML 文件路径")
    parser.add_argument("--json-out", default="latest.json", help="供前端实时拉取的 JSON 路径")
    parser.add_argument("--history-dir", default="history", help="历史 JSON 文件目录")
    parser.add_argument("--history-out", default="", help="历史网页输出目录")
    parser.add_argument("--verify-https", action="store_true", help="联网探活验证 http 升级 https")
    args = parser.parse_args()

    raw_data = json.loads(Path(args.input).read_text(encoding="utf-8")) if args.input else SAMPLE_DATA
    cleaned, warnings = clean_and_validate(raw_data, verify_https=args.verify_https)
    history_dir = Path(args.history_dir)
    if history_dir.exists():
        index_path = history_dir / "index.json"
        if index_path.exists():
            cleaned["history_index"] = json.loads(
                index_path.read_text(encoding="utf-8")
            )

    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
    write_pwa_assets(Path(args.output).parent)
    Path(args.json_out).write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    Path(args.output).write_text(render_html(cleaned, json_url=f"./{Path(args.json_out).name}"), encoding="utf-8")
    history_output = (
        Path(args.history_out)
        if args.history_out
        else Path(args.output).parent / "history"
    )
    if history_dir.exists():
        write_history_pages(history_dir, history_output)

    print(f"[{cleaned['updated_at']}] 已生成 {args.output} & {args.json_out}")
    for w in warnings:
        print("  ", w)


if __name__ == "__main__":
    main()
