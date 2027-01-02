#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
每日热点简报自动化清洗与静态页生成脚本（零第三方依赖）
支持：链接清洗、重复度质检、配额兜底、Top 3 速览、深色模式、localStorage 已读追踪、一键复制、前端实时热更新
"""

import argparse
import hashlib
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
import period_digest

HISTORY_RECENT_LIMIT = 7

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
    "name": "洞见",
    "short_name": "洞见",
    "description": "每日信号、深度拆解、产业链与宏观周期",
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

SERVICE_WORKER = """const CACHE_NAME = "daily-brief-v28";
const SHELL = ["./", "./index.html", "./style.css", "./manifest.webmanifest", "./icon-192.png", "./icon-512.png"];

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


def style_asset_version() -> str:
    style_path = Path(__file__).resolve().parent / "assets" / "style.css"
    if style_path.exists():
        return hashlib.sha1(style_path.read_bytes()).hexdigest()[:10]
    return "v1"


def write_pwa_assets(output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "manifest.webmanifest").write_text(
        json.dumps(PWA_MANIFEST, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (output_dir / "sw.js").write_text(SERVICE_WORKER, encoding="utf-8")

    asset_dir = Path(__file__).resolve().parent / "assets"
    style_source = asset_dir / "style.css"
    if style_source.exists():
        shutil.copy2(style_source, output_dir / "style.css")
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

    # Prioritize exact URL match against core_nodes[].evidence_urls so the
    # linked trigger article matches the actual news driving the industry chain.
    node_urls: list[str] = []
    for node in chain.get("core_nodes", []):
        if not isinstance(node, dict):
            continue
        for url in node.get("evidence_urls", []):
            norm = _norm_url(url)
            if norm and norm not in node_urls:
                node_urls.append(norm)
    if node_urls:
        url_to_item: dict[str, dict] = {}
        for item in all_items:
            for u in [
                item.get("source_url", ""),
                item.get("url", ""),
                *[
                    ref.get("source_url", "")
                    for ref in (item.get("source_evidence") or [])
                    if isinstance(ref, dict)
                ],
            ]:
                norm = _norm_url(u)
                if norm and norm not in url_to_item:
                    url_to_item[norm] = item
        for u in node_urls:
            if u in url_to_item:
                return url_to_item[u]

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


def clean_and_validate(
    data: dict,
    verify_https: bool = False,
    preserve_timestamps: bool = False,
) -> tuple[dict, list[str]]:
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
    if not (preserve_timestamps and data.get("updated_at")):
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
            chain["news_title"] = trigger_item.get("title", "")
            chain["source_name"] = trigger_item.get("source_name", "原文")
            chain["source_url"] = trigger_item.get("url") or trigger_item.get("source_url", "")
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


def _visible_deep_reports(data: dict) -> list[dict]:
    reports = [r for r in (data.get("deep_reports") or []) if isinstance(r, dict)]
    complete = [r for r in reports if r.get("status") != "failed"]
    return complete if complete else reports


def _match_deep_report_index(
    event: dict,
    all_items: list[dict],
    deep_reports: list[dict],
) -> int:
    visible = [r for r in (deep_reports or []) if isinstance(r, dict) and r.get("status") != "failed"]
    if not visible:
        return 0
    candidate_ids: set[str] = set()
    candidate_urls: set[str] = set()
    for source_id in event.get("source_ids", []):
        try:
            idx = int(source_id) - 1
        except (TypeError, ValueError):
            continue
        if 0 <= idx < len(all_items):
            src = all_items[idx]
            if src.get("id"):
                candidate_ids.add(str(src["id"]))
            url = _norm_url(src.get("source_url") or src.get("url") or "")
            if url:
                candidate_urls.add(url)
    for r_idx, report in enumerate(visible, start=1):
        if str(report.get("news_id", "")) in candidate_ids:
            return r_idx
        if _norm_url(report.get("source_url", "")) in candidate_urls:
            return r_idx
    return 0


SHORT_CATEGORY_LABELS = {
    "politics_policy": "政策法规",
    "world": "国际局势",
    "macro": "宏观经济",
    "finance": "财经金融",
    "tech_ai": "科技与AI",
    "business_industry": "商业产业",
    "energy": "能源",
    "space_defense": "航天国防",
    "society": "社会民生",
    "health_education": "医疗教育",
    "environment": "环境自然",
}


def compute_signal_stars(
    event: dict,
    *,
    rank_index: int = 1,
    corrob_count: int = 1,
    is_official: bool = False,
    has_deep: bool = False,
) -> int:
    tag = str(event.get("signal_tag", ""))
    stars = {"实质落地": 4, "博弈升温": 3, "情绪嘴炮": 2}.get(tag, 3)
    if tag == "实质落地" and (rank_index <= 2 or corrob_count >= 2 or is_official or has_deep):
        stars += 1
    elif tag == "博弈升温" and (corrob_count >= 2 or is_official or has_deep):
        stars += 1
    return max(2, min(5, stars))


def compute_news_stars(item: dict) -> int:
    scores = item.get("scores") if isinstance(item.get("scores"), dict) else {}
    imp = scores.get("news_importance")
    lt = scores.get("long_term_impact")
    biz = scores.get("business_value")
    if all(isinstance(v, (int, float)) for v in (imp, lt, biz)):
        weighted = (float(imp) * 1.4 + float(lt) * 1.2 + float(biz) * 1.0) / 3.6
    else:
        weighted = 7.4 if item.get("importance") == "high" else 6.4
    if item.get("importance") == "high":
        weighted += 0.6
    if item.get("source_tier") == "official":
        weighted += 0.6
    if (
        item.get("verification_status") == "multi_source"
        or int(item.get("corroboration_count") or 0) >= 2
    ):
        weighted += 0.5
    if weighted >= 8.7:
        return 5
    if weighted >= 7.7:
        return 4
    if weighted >= 6.6:
        return 3
    return 2


def render_star_rating(stars: int) -> str:
    n = max(1, min(5, int(stars or 3)))
    cls = " is-top" if n >= 5 else ""
    return (
        f'<span class="star-rating{cls}" title="重点指数：{n}/5 星" '
        f'aria-label="重点指数 {n} 星（满分 5 星）">{"★" * n}</span>'
    )


def render_static_top_events(data: dict) -> str:
    events = data.get("top_events", [])
    if not isinstance(events, list) or not events:
        return ""
    all_items = get_all_news_items(data)
    deep_reports = data.get("deep_reports", [])
    tag_classes = {
        "实质落地": "is-landed",
        "博弈升温": "is-rising",
        "情绪嘴炮": "is-talk",
    }
    valid_events = [
        ev for ev in events[:5]
        if isinstance(ev, dict)
        and not _is_placeholder_content(ev.get("event_title"))
        and str(ev.get("signal_tag", "")) in tag_classes
    ]
    if not valid_events:
        return ""

    tag_counts = {tag: 0 for tag in tag_classes}
    for ev in valid_events:
        tag_counts[str(ev.get("signal_tag", ""))] += 1

    filter_btns = [
        f'<button type="button" class="signal-filter-btn is-active" data-signal-filter="all" aria-pressed="true">全部 {len(valid_events)}</button>'
    ]
    for tag, cls in tag_classes.items():
        if tag_counts[tag] > 0:
            filter_btns.append(
                f'<button type="button" class="signal-filter-btn {cls}" data-signal-filter="{escape(tag, quote=True)}" aria-pressed="false">'
                f'<span class="signal-filter-dot" aria-hidden="true"></span>{escape(tag, quote=True)} {tag_counts[tag]}</button>'
            )
    filter_bar = (
        '<div class="signal-filter-bar">'
        f'<div class="signal-filters" role="group" aria-label="按信号级别筛选">{"".join(filter_btns)}</div>'
        '<span class="signal-filter-hint">默认展示变化与影响</span>'
        '</div>'
        if len(valid_events) >= 2 else ""
    )

    cards = []
    for index, event in enumerate(valid_events, start=1):
        title = event.get("event_title")
        tag = str(event.get("signal_tag", ""))
        matched_sources = []
        source_links = []
        for source_id in event.get("source_ids", []):
            try:
                source_index = int(source_id) - 1
            except (TypeError, ValueError):
                continue
            if not 0 <= source_index < len(all_items):
                continue
            source = all_items[source_index]
            matched_sources.append(source)
            source_url = source.get("source_url") or source.get("url") or ""
            source_name = source.get("source_name", "原文")
            source_links.append(
                f'<a href="{escape(str(source_url), quote=True)}" target="_blank" '
                f'rel="noopener noreferrer">#{source_index + 1} '
                f'{escape(str(source_name), quote=True)} ↗</a>'
                if source_url else
                f'<span>#{source_index + 1} {escape(str(source_name), quote=True)}</span>'
            )

        primary_src = matched_sources[0] if matched_sources else None
        domain_label = ""
        if primary_src:
            cat_id = str(primary_src.get("category_id", ""))
            domain_label = SHORT_CATEGORY_LABELS.get(cat_id) or str(primary_src.get("category_name", "")).strip()
        domain_html = (
            f'<span class="signal-domain">{escape(domain_label, quote=True)}</span>'
            if domain_label else ""
        )
        src_count = len(matched_sources)
        corrob = max(
            src_count,
            int(primary_src.get("corroboration_count") or 0) if primary_src else 0,
        )
        src_meta_html = ""
        primary_link_html = ""
        if primary_src:
            p_name = str(primary_src.get("source_name", "原文")).strip()
            p_url = str(primary_src.get("source_url") or primary_src.get("url") or "").strip()
            if corrob >= 2:
                src_meta_html = f'<span class="signal-src-meta is-multi">{escape(p_name, quote=True)} 等{corrob}源</span>'
            else:
                src_meta_html = f'<span class="signal-src-meta">{escape(p_name, quote=True)} · 单源</span>'
            if p_url:
                primary_link_html = (
                    f'<a class="signal-src-link" href="{escape(p_url, quote=True)}" '
                    f'target="_blank" rel="noopener noreferrer">{escape(p_name, quote=True)}原文 ↗</a>'
                )

        primary_fields = (
            ("变化", "delta", "is-delta"),
            ("影响", "impact", "is-impact"),
        )
        field_html = "".join(
            f'<div class="signal-field {cls}"><span>{label}</span>'
            f'<p>{escape(str(event.get(key, "")), quote=True)}</p></div>'
            for label, key, cls in primary_fields
            if not _is_placeholder_content(event.get(key))
        )
        extra_rows = "".join(
            f'<div class="signal-detail-row {cls}"><b>{label}</b>'
            f'<span>{escape(str(event.get(key)), quote=True)}</span></div>'
            for label, key, cls in (
                ("一句本质", "essence", "is-essence"),
                ("底层原因", "why_it_happened", ""),
                ("后续观察", "watch_next", ""),
                ("报道盲区", "blindspot", "is-blindspot"),
            )
            if not _is_placeholder_content(event.get(key))
        )
        extra_sources_html = (
            f'<div class="signal-sources">{"".join(source_links)}</div>'
            if len(source_links) > 1 or not primary_link_html else ""
        )
        deep_idx = _match_deep_report_index(event, all_items, deep_reports)
        stars = compute_signal_stars(
            event,
            rank_index=index,
            corrob_count=corrob,
            is_official=bool(primary_src and primary_src.get("source_tier") == "official"),
            has_deep=bool(deep_idx),
        )
        star_html = render_star_rating(stars)
        jump_btn = (
            f'<button type="button" class="signal-deep-jump" data-jump-deep="deep-report-{deep_idx}">看深度拆解 →</button>'
            if deep_idx else ""
        )
        lead_cls = " is-lead" if index == 1 else ""
        cards.append(
            f"""
            <article class="signal-card {tag_classes[tag]}{lead_cls}" data-signal-tag="{escape(tag, quote=True)}">
              <div class="signal-card-head">
                <div class="signal-head-left">
                  <span class="signal-index">{index:02d}</span>
                  {domain_html}
                  {src_meta_html}
                </div>
                <div class="signal-head-right">
                  {star_html}
                  <span class="signal-tag">{escape(tag, quote=True)}</span>
                </div>
              </div>
              <h3>{escape(str(title), quote=True)}</h3>
              <div class="signal-fields">{field_html}</div>
              <div class="signal-card-foot">
                <details class="signal-detail">
                  <summary>拆解、观察与盲区</summary>
                  <div class="signal-detail-body">{extra_rows}{extra_sources_html}</div>
                </details>
                <div class="signal-actions">{primary_link_html}{jump_btn}</div>
              </div>
            </article>"""
        )
    if not cards:
        return ""
    return f"""
      <section class="signal-section" aria-label="今日 Top 5 信号">
        {filter_bar}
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


def _norm_url(value: str) -> str:
    return str(value or "").strip().rstrip("/")


def _render_evidence_links(
    urls,
    *,
    primary_url: str = "",
    source_map: dict[str, str] | None = None,
) -> str:
    if not isinstance(urls, list):
        return ""
    primary_key = _norm_url(primary_url)
    seen: set[str] = set()
    links = []
    for index, url in enumerate(urls, start=1):
        norm = _norm_url(url)
        if not norm or norm in seen:
            continue
        if primary_key and norm == primary_key:
            continue
        seen.add(norm)
        safe_url = escape(str(url), quote=True)
        mapped = (source_map or {}).get(norm)
        if mapped:
            label = f"来源：{mapped} ↗"
        else:
            parsed = urlparse(str(url))
            label = f"{parsed.netloc} ↗" if parsed.netloc else f"证据{index} ↗"
        links.append(
            f'<a href="{safe_url}" target="_blank" rel="noopener noreferrer">'
            f"{escape(label, quote=True)}</a>"
        )
    return f'<div class="evidence-links">{"".join(links)}</div>' if links else ""


def _render_claim_evidence(
    value,
    *,
    primary_url: str = "",
    source_map: dict[str, str] | None = None,
) -> str:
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
        links_html = _render_evidence_links(
            item.get("evidence_urls", []),
            primary_url=primary_url,
            source_map=source_map,
        )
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


def _is_filler_analysis_section(title: str, content: str) -> bool:
    t = str(title or "").strip()
    c = str(content or "").strip()
    if "公开材料未给出" in t or "未给出" in t or "信息不足" in t:
        return True
    if c.startswith(("公开材料未给出", "公开材料没有披露", "目前无法判断", "尚未核实")):
        return True
    return False


def _render_analysis_sections(
    value,
    *,
    primary_url: str = "",
    source_map: dict[str, str] | None = None,
) -> str:
    if not isinstance(value, list):
        return _deep_nested_display(value)
    valid = [
        item for item in value
        if isinstance(item, dict) and not _is_placeholder_content(item.get("content", "尚未核实"))
    ]
    non_filler = [
        item for item in valid
        if not _is_filler_analysis_section(item.get("title", ""), item.get("content", ""))
    ]
    chosen = non_filler if non_filler else valid
    cards = []
    for item in chosen:
        content = item.get("content", "尚未核实")
        cards.append(
            '<article class="analysis-section-card">'
            f'<h5>{_deep_nested_display(item.get("title", "分析"))}</h5>'
            f'<p>{_deep_nested_display(content)}</p>'
            f'{_render_evidence_links(item.get("evidence_urls", []), primary_url=primary_url, source_map=source_map)}'
            "</article>"
        )
    return f'<div class="analysis-section-list">{"".join(cards)}</div>'


def _render_counter_evidence(
    value,
    *,
    primary_url: str = "",
    source_map: dict[str, str] | None = None,
) -> str:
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
        links_html = _render_evidence_links(
            item.get("evidence_urls", []),
            primary_url=primary_url,
            source_map=source_map,
        )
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


def _render_enterprise_roles(
    value,
    *,
    primary_url: str = "",
    source_map: dict[str, str] | None = None,
) -> str:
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
            f'{_render_evidence_links(item.get("evidence_urls", []), primary_url=primary_url, source_map=source_map)}'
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


def _split_deep_verdict(text: str) -> tuple[str, list[str]]:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return "", []
    match = re.match(r"^(.+?[。！？!?])(.*)$", clean)
    if not match:
        return clean, []
    lead = match.group(1).strip()
    rest = match.group(2).strip()
    if not rest:
        return lead, []
    rest = re.sub(r"^(?:理由|原因|依据|核心理由)\s*[:：]\s*", "", rest)
    if "；" in rest or ";" in rest:
        raw_parts = re.split(r"[；;]+", rest)
    elif re.search(r"(?:一是|二是|三是|第一[，,、：:]|第二[，,、：:]|第三[，,、：:])", rest):
        raw_parts = re.split(r"(?=(?:[一二三四五]是|第[一二三四五][，,、：:]))", rest)
    else:
        raw_parts = re.findall(r".+?(?:[。！？!?]|$)", rest)
    reasons: list[str] = []
    for part in raw_parts:
        item = re.sub(
            r"^(?:(?:理由|原因)\s*[:：]\s*)?(?:[一二三四五]是|第[一二三四五][，,、：:]?|[1-9][.、）)])\s*",
            "",
            part.strip(),
        ).strip(" ；;。")
        if item and item != lead.rstrip("。！？!?"):
            reasons.append(item)
        if len(reasons) >= 4:
            break
    return lead, reasons


def _render_deep_verdict(value) -> str:
    if _is_placeholder_content(value):
        return ""
    lead, reasons = _split_deep_verdict(str(value))
    if not lead:
        return ""
    reasons_html = (
        '<ul class="deep-verdict-reasons">'
        + "".join(f"<li>{escape(item, quote=True)}</li>" for item in reasons)
        + "</ul>"
        if reasons else ""
    )
    return (
        '<div class="deep-verdict">'
        '<span class="deep-verdict-label">核心判断</span>'
        f'<p class="deep-verdict-lead">{escape(lead, quote=True)}</p>'
        f"{reasons_html}"
        "</div>"
    )


def _render_thinking_pair(first_principles, feynman_explanation) -> str:
    cards: list[str] = []
    if not _is_placeholder_content(first_principles):
        rows: list[str] = []
        if isinstance(first_principles, dict):
            essence = first_principles.get("core_essence") or first_principles.get("essence") or ""
            constraint = first_principles.get("hard_constraint") or first_principles.get("constraint") or ""
            if not _is_placeholder_content(essence):
                rows.append(
                    f'<div class="thinking-row"><b>本质</b><span>{_deep_nested_display(essence)}</span></div>'
                )
            if not _is_placeholder_content(constraint):
                rows.append(
                    f'<div class="thinking-row"><b>硬约束</b><span>{_deep_nested_display(constraint)}</span></div>'
                )
        else:
            rows.append(f'<p class="thinking-prose">{_deep_nested_display(first_principles)}</p>')
        if rows:
            cards.append(
                '<article class="thinking-card is-fp">'
                '<span class="thinking-badge">底层逻辑</span>'
                f'{"".join(rows)}'
                '</article>'
            )
    if not _is_placeholder_content(feynman_explanation):
        cards.append(
            '<article class="thinking-card is-feynman">'
            '<span class="thinking-badge">通俗解读</span>'
            f'<p class="thinking-prose">{_deep_nested_display(feynman_explanation)}</p>'
            '</article>'
        )
    if not cards:
        return ""
    return f'<div class="thinking-grid">{"".join(cards)}</div>'


def _render_trends(value) -> str:
    if not isinstance(value, dict):
        return _deep_nested_display(value)
    labels = (("短期 · 1–7天", "short_term"), ("中期 · 1–3月", "medium_term"), ("长期 · 1–3年", "long_term"))
    cards = []
    for label, key in labels:
        item = value.get(key)
        if _is_placeholder_content(item):
            continue
        if isinstance(item, dict):
            judgment = item.get("judgment")
            uncertainty = item.get("uncertainty")
            inner_parts = []
            if not _is_placeholder_content(judgment):
                inner_parts.append(f'<p class="trend-judgment">{_deep_nested_display(judgment)}</p>')
            if not _is_placeholder_content(uncertainty):
                inner_parts.append(f'<p class="trend-note"><span>变数</span>{_deep_nested_display(uncertainty)}</p>')
            inner = "".join(inner_parts) or _deep_nested_display(item)
        else:
            inner = f'<p class="trend-judgment">{_deep_nested_display(item)}</p>'
        cards.append(f'<article class="trend-card"><h5>{label}</h5>{inner}</article>')
    return f'<div class="trend-grid">{"".join(cards)}</div>' if cards else _deep_nested_display(value)


def _render_simple_list(value) -> str:
    if not isinstance(value, list):
        return _deep_nested_display(value)
    items = "".join(
        f'<li>{_deep_nested_display(item)}</li>'
        for item in value
        if not _is_placeholder_content(item)
    )
    return f'<ul class="analysis-list">{items}</ul>' if items else '<span class="deep-empty">暂无信息</span>'


def _render_deep_value(
    key: str,
    value,
    *,
    primary_url: str = "",
    source_map: dict[str, str] | None = None,
) -> str:
    if key == "industry_chain":
        return _render_industry_chain(value)
    if key == "winners_losers":
        return _render_winners_losers(value)
    if key == "trends":
        return _render_trends(value)
    if key in {"risks", "watch_metrics"}:
        return _render_simple_list(value)
    if key == "claim_evidence":
        return _render_claim_evidence(value, primary_url=primary_url, source_map=source_map)
    if key == "analysis_sections":
        return _render_analysis_sections(value, primary_url=primary_url, source_map=source_map)
    if key == "counter_evidence":
        return _render_counter_evidence(value, primary_url=primary_url, source_map=source_map)
    if key == "enterprise_roles":
        return _render_enterprise_roles(value, primary_url=primary_url, source_map=source_map)
    return _deep_nested_display(value)


def _render_policy_breakdown(value) -> str:
    if not isinstance(value, dict):
        return ""
    rows = []
    for label, key in (
        ("政策动作", "policy_action"),
        ("真实意图", "real_intent"),
        ("规则变化", "rule_change"),
        ("落地卡点", "execution_timeline"),
        ("切身影响", "who_affected"),
    ):
        val = value.get(key)
        if not _is_placeholder_content(val):
            rows.append(
                '<div class="policy-bd-row">'
                f'<b>{label}</b>'
                f'<span>{_deep_nested_display(val)}</span>'
                '</div>'
            )
    if not rows:
        return ""
    return (
        '<div class="policy-breakdown">'
        '<span class="policy-bd-title">政策要点速拆</span>'
        f'{"".join(rows)}'
        '</div>'
    )


def render_static_deep_reports(data: dict) -> str:
    reports = _visible_deep_reports(data)
    if not reports:
        return ""
    gen_count = sum(1 for r in reports if isinstance(r, dict) and r.get("deep_track") != "policy")
    pol_count = sum(1 for r in reports if isinstance(r, dict) and r.get("deep_track") == "policy")
    filter_bar = (
        '<div class="deep-filter-bar">'
        '<div class="deep-filters" role="group" aria-label="按深度类型筛选">'
        f'<button type="button" class="signal-filter-btn is-active" data-deep-filter="all" aria-pressed="true">全部 {len(reports)}</button>'
        f'<button type="button" class="signal-filter-btn" data-deep-filter="general" aria-pressed="false">综合深度 {gen_count}</button>'
        f'<button type="button" class="signal-filter-btn is-policy" data-deep-filter="policy" aria-pressed="false">政策专解 {pol_count}</button>'
        '</div>'
        '</div>'
        if gen_count > 0 and pol_count > 0 else ""
    )
    cards = []
    gen_idx = 0
    pol_idx = 0
    for index, report in enumerate(reports, start=1):
        title = escape(str(report.get("title", f"重点新闻 {index}")), quote=True)
        raw_source_url = str(report.get("source_url", ""))
        source_url = escape(raw_source_url, quote=True)
        source_name = escape(str(report.get("source_name", "原文")), quote=True)
        source_map = {
            _norm_url(ref.get("source_url", "")): str(ref.get("source_name", "")).strip()
            for ref in (report.get("source_evidence") or [])
            if isinstance(ref, dict) and ref.get("source_url") and ref.get("source_name")
        }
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
            parts: list[str] = []
            verdict_html = _render_deep_verdict(report.get("independent_judgment"))
            if verdict_html:
                parts.append(verdict_html)

            thinking_html = _render_thinking_pair(
                report.get("first_principles"),
                report.get("feynman_explanation"),
            )
            if thinking_html:
                parts.append(thinking_html)

            policy_bd_html = _render_policy_breakdown(report.get("policy_breakdown"))
            if policy_bd_html:
                parts.append(policy_bd_html)

            insight_rows = []
            for label, key, cls in (
                ("逻辑", "core_logic", "is-logic"),
                ("预期差", "expectation_gap", "is-gap"),
                ("影响", "business_value", "is-impact"),
            ):
                if not _is_placeholder_content(report.get(key)):
                    insight_rows.append(
                        f'<div class="deep-insight-row {cls}">'
                        f'<span>{label}</span>'
                        f'<p>{_deep_nested_display(report.get(key))}</p>'
                        '</div>'
                    )
            if insight_rows:
                parts.append(f'<div class="deep-insights">{"".join(insight_rows)}</div>')

            two_col = []
            if not _is_placeholder_content(report.get("risks")):
                two_col.append(
                    f'<div class="deep-box is-risk"><h4>核心风险</h4>{_render_simple_list(report.get("risks"))}</div>'
                )
            if not _is_placeholder_content(report.get("watch_metrics")):
                two_col.append(
                    f'<div class="deep-box is-watch"><h4>后续观察</h4>{_render_simple_list(report.get("watch_metrics"))}</div>'
                )
            if two_col:
                parts.append(f'<div class="deep-two-col">{"".join(two_col)}</div>')

            if not _is_placeholder_content(report.get("trends")):
                parts.append(
                    '<section><h4>趋势推演</h4><div>'
                    f'{_render_deep_value("trends", report.get("trends", ""), primary_url=raw_source_url, source_map=source_map)}'
                    '</div></section>'
                )

            more_sections = []
            more_count = 0
            context_rows = []
            for label, key in (("事件脉络", "event_explanation"), ("背景前提", "background")):
                if not _is_placeholder_content(report.get(key)):
                    context_rows.append(
                        f'<p><b>{label}</b>{_deep_nested_display(report.get(key))}</p>'
                    )
            if context_rows:
                more_count += 1
                more_sections.append(
                    '<section><h4>事件背景</h4>'
                    f'<div class="deep-context-box">{"".join(context_rows)}</div>'
                    '</section>'
                )
            for label, key in (
                ("分维度拆解", "analysis_sections"),
                ("产业链影响", "industry_chain"),
                ("受益方与承压方", "winners_losers"),
            ):
                val = report.get(key)
                if not _is_placeholder_content(val):
                    if isinstance(val, list):
                        non_filler = [
                            s for s in val
                            if isinstance(s, dict)
                            and not _is_placeholder_content(s.get("content"))
                            and not _is_filler_analysis_section(s.get("title", ""), s.get("content", ""))
                        ]
                        more_count += len(non_filler) if (key == "analysis_sections" and non_filler) else len(val)
                    else:
                        more_count += 1
                    more_sections.append(
                        f'<section><h4>{label}</h4><div>'
                        f'{_render_deep_value(key, val, primary_url=raw_source_url, source_map=source_map)}'
                        '</div></section>'
                    )
            if more_sections:
                more_suffix = f"（{more_count} 节）" if more_count else ""
                parts.append(
                    '<details class="deep-more">'
                    f'<summary>展开详细拆解与事件背景{more_suffix}</summary>'
                    f'<div class="deep-more-body">{"".join(more_sections)}</div>'
                    '</details>'
                )

            audit_sections = []
            audit_count = 0
            for label, key in (
                ("可信度与证据", "claim_evidence"),
                ("相反证据", "counter_evidence"),
                ("涉及主体与业务核实", "enterprise_roles"),
            ):
                val = report.get(key)
                if not _is_placeholder_content(val):
                    if isinstance(val, list):
                        audit_count += len(val)
                    audit_sections.append(
                        f'<section><h4>{label}</h4><div>'
                        f'{_render_deep_value(key, val, primary_url=raw_source_url, source_map=source_map)}'
                        '</div></section>'
                    )
            if audit_sections:
                count_suffix = f"（共 {audit_count} 项）" if audit_count else ""
                parts.append(
                    '<details class="deep-audit">'
                    f'<summary>证据溯源、反证与主体核实{count_suffix}</summary>'
                    f'<div class="deep-audit-body">{"".join(audit_sections)}</div>'
                    '</details>'
                )
            body = "".join(parts)
        source_link = (
            f'<div class="deep-foot"><a class="src-link" href="{source_url}" target="_blank" '
            f'rel="noopener noreferrer">查看{source_name}原文 ↗</a></div>'
            if source_url else ""
        )
        is_policy_track = report.get("deep_track") == "policy"
        track = "policy" if is_policy_track else "general"
        scope = str(report.get("policy_scope") or "")
        if is_policy_track:
            pol_idx += 1
            kicker_label = f"政策 {pol_idx:02d}"
            scope_text = "国内政策" if scope == "domestic" else ("海外政策" if scope == "global" else "政策专解")
            scope_cls = "is-domestic" if scope == "domestic" else "is-global"
            type_badge = f'<span class="deep-scope-pill {scope_cls}">{scope_text}</span>'
        else:
            gen_idx += 1
            kicker_label = f"深度 {gen_idx:02d}"
            type_label = escape(str(report.get("news_type_label", "")).strip(), quote=True)
            type_badge = f'<span class="deep-type-pill">{type_label}</span>' if type_label else ""
        deep_stars = 5 if (index == 1 or is_policy_track or report.get("verification_status") == "multi_source") else 4
        deep_star_html = render_star_rating(deep_stars)
        policy_cls = " is-policy" if is_policy_track else ""
        cards.append(
            f"""
            <details class="deep-report{policy_cls}" id="deep-report-{index}" data-deep-track="{track}" data-policy-scope="{escape(scope, quote=True)}">
              <summary>
                <span class="deep-summary-main">
                  <span class="deep-summary-kicker"><span>{kicker_label}</span>{type_badge}{deep_star_html}</span>
                  <span class="deep-summary-title">{title}</span>
                  {quick_take_html}
                </span>
                <span class="node-chevron">⌄</span>
              </summary>
              <div class="deep-report-body">{body}{source_link}</div>
            </details>"""
        )
    return f"""
      <section class="deep-section" aria-label="重点深度分析">
        {filter_bar}{''.join(cards)}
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


def _short_history_label(date_str: str) -> str:
    return date_str[5:] if len(date_str) == 10 and date_str[4] == "-" else date_str


def render_header_date_switcher(
    data: dict,
    *,
    history_prefix: str = "./history/",
    home_href: str = "",
) -> str:
    raw_dates = [
        str(entry.get("date", "")).strip()
        for entry in data.get("history_index", {}).get("dates", [])
        if isinstance(entry, dict) and str(entry.get("date", "")).strip()
    ]
    current_date = str(data.get("date", "")).strip()
    if current_date and current_date not in raw_dates:
        raw_dates.append(current_date)
    unique_dates = sorted(set(raw_dates), reverse=True)
    if not unique_dates:
        return ""
    options = "".join(
        f'<option value="{escape(history_prefix, quote=True)}{escape(d, quote=True)}.html"'
        f'{" selected" if d == current_date else ""}>{escape(d, quote=True)}</option>'
        for d in unique_dates
    )
    back_link = (
        f'<a class="history-back-link" href="{escape(home_href, quote=True)}">今日</a>'
        if home_href else ""
    )
    return (
        f'<div class="date-switcher" id="dateSwitcherMount">'
        f'<select class="history-select" data-history-select aria-label="切换历史简报日期（共 {len(unique_dates)} 期）">{options}</select>'
        f'{back_link}'
        f'</div>'
    )


def render_history_index(
    data: dict,
    *,
    history_prefix: str = "./history/",
    home_href: str = "",
) -> str:
    raw_dates = [
        str(entry.get("date", "")).strip()
        for entry in data.get("history_index", {}).get("dates", [])
        if isinstance(entry, dict) and str(entry.get("date", "")).strip()
    ]
    current_date = str(data.get("date", "")).strip()
    if current_date and current_date not in raw_dates:
        raw_dates.append(current_date)
    unique_dates = sorted(set(raw_dates), reverse=True)
    if not unique_dates:
        return ""

    def render_pill(date_str: str) -> str:
        safe_date = escape(date_str, quote=True)
        short_label = escape(_short_history_label(date_str), quote=True)
        if date_str == current_date:
            return f'<span class="history-pill is-current" aria-current="page" title="{safe_date}">{short_label}</span>'
        return f'<a href="{escape(history_prefix, quote=True)}{safe_date}.html" title="{safe_date}">{short_label}</a>'

    recent = unique_dates[:HISTORY_RECENT_LIMIT]
    recent_links = "".join(render_pill(date_str) for date_str in recent)
    options = "".join(
        f'<option value="{escape(history_prefix, quote=True)}{escape(d, quote=True)}.html"'
        f'{" selected" if d == current_date else ""}>{escape(d, quote=True)}</option>'
        for d in unique_dates
    )
    select_html = (
        f'<select class="history-select" data-history-select aria-label="选择历史简报日期">{options}</select>'
        if len(unique_dates) > 1 else ""
    )
    back_link = (
        f'<a class="history-back-link" href="{escape(home_href, quote=True)}">返回今日</a>'
        if home_href else ""
    )
    return f"""
      <section class="history-index">
        <div class="history-index-head">
          <div class="history-index-title">
            <h2>历史简报</h2>
            <span class="history-total">共 {len(unique_dates)} 期</span>
          </div>
          <div class="history-index-meta">
            {select_html}
            {back_link}
          </div>
        </div>
        <div class="history-links">{recent_links}</div>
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
        ("【实质订单驱动】", "is-order", "实质订单驱动"),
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


def _chain_lesson_flow_html(chain: dict) -> str:
    stages_data = chain.get("stages")
    if not isinstance(stages_data, list) or not stages_data:
        stages_data = [
            {
                "stage_name": node.get("stage", ""),
                "nodes": [node],
            }
            for node in chain.get("core_nodes", [])
        ]
    pills = []
    for stage in stages_data:
        nodes = stage.get("nodes", [])
        if not nodes:
            continue
        node_title = nodes[0].get("node_title") or nodes[0].get("name")
        stage_name = stage.get("stage_name") or stage.get("stage") or "环节"
        if node_title:
            pills.append(
                f'<span class="chain-flow-pill"><em>{escape(str(stage_name), quote=True)}</em>'
                f'{escape(str(node_title), quote=True)}</span>'
            )
    if not pills:
        return ""
    return '<div class="chain-flow-nodes">' + '<span class="chain-flow-arrow" aria-hidden="true">→</span>'.join(pills) + '</div>'


def _chain_flow_buttons_html(chain: dict) -> str:
    stages_data = chain.get("stages")
    if not isinstance(stages_data, list) or not stages_data:
        stages_data = [
            {
                "stage_name": node.get("stage", ""),
                "nodes": [node],
            }
            for node in chain.get("core_nodes", [])
        ]
    pills = []
    node_idx = 0
    for stage in stages_data:
        nodes = stage.get("nodes", [])
        if not nodes:
            continue
        node_idx += 1
        node_title = nodes[0].get("node_title") or nodes[0].get("name")
        stage_name = stage.get("stage_name") or stage.get("stage") or "环节"
        if node_title:
            pills.append(
                f'<button type="button" class="chain-flow-pill" data-chain-node="chain-node-{node_idx}">'
                f'<em>{escape(str(stage_name), quote=True)}</em>'
                f'{escape(str(node_title), quote=True)}</button>'
            )
    if not pills:
        return ""
    return '<div class="chain-flow-nodes">' + '<span class="chain-flow-arrow" aria-hidden="true">→</span>'.join(pills) + '</div>'


def _compact_player_badge(text: str) -> str:
    raw = str(text or "").strip()
    if not raw or raw.startswith(("公开材料未", "暂无", "尚未核实")):
        return ""
    cleaned = re.sub(r"（[^）]*背景知识[^）]*）", "", raw).strip(" ，、。")
    if not cleaned:
        return ""
    return cleaned[:24] + ("…" if len(cleaned) > 24 else "")


def render_unified_industry_chain(chain: dict | None) -> str:
    if not isinstance(chain, dict) or not chain:
        return ""
    chain_name = chain.get("chain_name") or chain.get("title")
    if _is_placeholder_content(chain_name):
        return ""

    mode = str(chain.get("knowledge_mode", "")).strip()
    mode_label = (
        '<span class="chain-lesson-mode">延伸科普</span>'
        if mode == "background" else ""
    )
    background_note = (
        f'<p class="chain-lesson-note">{escape(str(chain.get("background_note", "")), quote=True)}</p>'
        if mode == "background" and not _is_placeholder_content(chain.get("background_note"))
        else ""
    )
    source_url = escape(str(chain.get("source_url", "")), quote=True)
    source_name = escape(str(chain.get("source_name", "原文")), quote=True)
    source_link = (
        f'<a class="chain-hero-source" href="{source_url}" target="_blank" rel="noopener noreferrer">'
        f'触发新闻：{source_name} ↗</a>'
        if source_url else ""
    )
    trigger = chain.get("trigger_explanation")
    if _is_placeholder_content(trigger):
        trigger = chain.get("news_title")
    flow_html = _chain_flow_buttons_html(chain)
    focus = chain.get("learning_focus")
    if _is_placeholder_content(focus):
        focus = (chain.get("cognitive_takeaway") or {}).get("insight")

    hero_html = (
        '<section class="chain-hero">'
        '<div class="chain-hero-top">'
        f'<div class="chain-hero-badges"><span class="chain-lesson-kicker">今日产业链小课</span>{mode_label}</div>'
        f'{source_link}'
        '</div>'
        f'<h2>{escape(str(chain_name), quote=True)}</h2>'
        f'{background_note}'
        f'{f"<p class=chain-hero-trigger>{escape(str(trigger), quote=True)}</p>" if not _is_placeholder_content(trigger) else ""}'
        f'{flow_html}'
        f'{f"<div class=chain-focus-strip><span>核心关系</span><p>{escape(str(focus), quote=True)}</p></div>" if not _is_placeholder_content(focus) else ""}'
        '</section>'
    )

    thinking_html = _render_thinking_pair(
        chain.get("first_principles"),
        chain.get("feynman_explanation"),
    )

    stages_data = chain.get("stages")
    if not isinstance(stages_data, list) or not stages_data:
        stages_data = [
            {"stage_name": node.get("stage", ""), "nodes": [node]}
            for node in chain.get("core_nodes", [])
        ]
    node_cards = []
    node_idx = 0
    for stage in stages_data:
        stage_name = str(stage.get("stage_name") or stage.get("stage") or "环节")
        for node in stage.get("nodes", []):
            node_idx += 1
            title = str(node.get("node_title") or node.get("name") or "")
            if not title:
                continue
            plain_raw = str(node.get("plain_explanation") or node.get("summary") or "").strip()
            player_badge = _compact_player_badge(node.get("representative_players", ""))
            player_html = (
                f'<span class="chain-node-player">{escape(player_badge, quote=True)}</span>'
                if player_badge else ""
            )
            catalyst_class, catalyst_label, catalyst_text = split_catalyst(
                str(node.get("news_catalyst", ""))
            )
            detail_rows = []
            if not _is_placeholder_content(node.get("business_model")):
                detail_rows.append(
                    f'<div class="detail-row"><span class="detail-label">盈利模式</span>'
                    f'<span class="detail-text">{escape(str(node.get("business_model")), quote=True)}</span></div>'
                )
            if not _is_placeholder_content(node.get("moat_and_power")):
                detail_rows.append(
                    f'<div class="detail-row"><span class="detail-label is-moat">壁垒议价</span>'
                    f'<span class="detail-text">{escape(str(node.get("moat_and_power")), quote=True)}</span></div>'
                )
            if not _is_placeholder_content(node.get("representative_players")):
                detail_rows.append(
                    f'<div class="detail-row"><span class="detail-label is-players">核心代表</span>'
                    f'<span class="detail-text">{escape(str(node.get("representative_players")), quote=True)}</span></div>'
                )
            if not _is_placeholder_content(catalyst_text):
                detail_rows.append(
                    f'<div class="detail-row"><span class="detail-label is-catalyst">新闻催化</span>'
                    f'<span class="detail-text"><span class="catalyst-badge {catalyst_class}">{catalyst_label}</span>'
                    f'{escape(catalyst_text, quote=True)}</span></div>'
                )
            if not _is_placeholder_content(node.get("business_evidence")):
                ev_links = _render_evidence_links(node.get("evidence_urls", []), primary_url=str(chain.get("source_url", "")))
                detail_rows.append(
                    f'<div class="detail-row"><span class="detail-label">业务依据</span>'
                    f'<span class="detail-text">{escape(str(node.get("business_evidence")), quote=True)}{ev_links}</span></div>'
                )
            node_cards.append(
                f'<details class="chain-node" id="chain-node-{node_idx}"{" open" if node_idx == 1 else ""}>'
                '<summary>'
                '<div class="chain-node-head">'
                f'<div class="chain-node-top"><span class="stage-badge">{node_idx:02d} {escape(stage_name, quote=True)}</span>'
                f'<span class="chain-node-title">{escape(title, quote=True)}</span>{player_html}</div>'
                f'{f"<p class=chain-node-plain>{escape(plain_raw, quote=True)}</p>" if plain_raw else ""}'
                '</div>'
                '<span class="node-chevron" aria-hidden="true">⌄</span>'
                '</summary>'
                f'<div class="chain-node-body">{"".join(detail_rows)}</div>'
                '</details>'
            )
    nodes_html = (
        '<section class="chain-nodes-block">'
        '<div class="chain-section-title"><h3>上中下游拆解</h3><span>点击节点展开商业模式与壁垒</span></div>'
        f'{"".join(node_cards)}'
        '</section>'
        if node_cards else ""
    )

    macro = chain.get("macro_overview") or {}
    takeaway = chain.get("cognitive_takeaway") or {}
    macro_rows = []
    if not _is_placeholder_content(macro.get("profit_pool")):
        plain = _macro_plain_text(macro, "profit_pool")
        macro_rows.append(
            '<div class="chain-macro-row"><span>利润池</span><div class="chain-macro-val">'
            f'<p>{escape(str(macro.get("profit_pool")), quote=True)}</p>'
            f'{f"<p class=chain-macro-plain>{escape(plain, quote=True)}</p>" if plain else ""}'
            '</div></div>'
        )
    if not _is_placeholder_content(macro.get("key_kpi")):
        plain = _macro_plain_text(macro, "key_kpi")
        macro_rows.append(
            '<div class="chain-macro-row"><span>跟踪指标</span><div class="chain-macro-val">'
            f'<p>{escape(str(macro.get("key_kpi")), quote=True)}</p>'
            f'{f"<p class=chain-macro-plain>{escape(plain, quote=True)}</p>" if plain else ""}'
            '</div></div>'
        )
    if not _is_placeholder_content(macro.get("expectation_gap")):
        macro_rows.append(
            '<div class="chain-macro-row is-gap"><span>预期差</span><div class="chain-macro-val">'
            f'<p>{escape(str(macro.get("expectation_gap")), quote=True)}</p>'
            '</div></div>'
        )
    if not _is_placeholder_content(takeaway.get("insight")):
        tag_text = escape(str(takeaway.get("tag") or "#商业规律"), quote=True)
        macro_rows.append(
            '<div class="chain-macro-row is-rule"><span>商业规律</span><div class="chain-macro-val">'
            f'<p>{escape(str(takeaway.get("insight")), quote=True)}</p>'
            f'<div class="chain-rule-foot"><button type="button" class="cognitive-tag" data-cognitive-tag="{tag_text}" aria-pressed="false">{tag_text} · 标记本日规律</button></div>'
            '</div></div>'
        )
    macro_html = f'<section class="chain-macro">{"".join(macro_rows)}</section>' if macro_rows else ""

    quiz_html = ""
    self_test_q = chain.get("self_test_question")
    if not _is_placeholder_content(self_test_q):
        ans = chain.get("self_test_answer")
        if _is_placeholder_content(ans):
            fallback_parts = [
                str(p).strip()
                for p in (focus, macro.get("profit_pool_plain"))
                if not _is_placeholder_content(p)
            ]
            ans = " ".join(dict.fromkeys(fallback_parts))
        answer_html = (
            '<details class="chain-quiz-answer">'
            '<summary>先想几秒，点击看参考思路</summary>'
            f'<p>{escape(str(ans), quote=True)}</p>'
            '</details>'
            if not _is_placeholder_content(ans) else ""
        )
        quiz_html = (
            '<section class="chain-quiz">'
            '<span class="chain-quiz-kicker">延伸思考</span>'
            f'<p class="chain-quiz-q">{escape(str(self_test_q), quote=True)}</p>'
            f'{answer_html}'
            '</section>'
        )

    return f'<div class="chain-hub" aria-label="今日产业链小课">{hero_html}{thinking_html}{nodes_html}{macro_html}{quiz_html}</div>'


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
    flow_html = _chain_lesson_flow_html(chain)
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
    if flow_html:
        blocks.append(
            '<div class="chain-lesson-row"><b>上下游链条</b>'
            f'{flow_html}</div>'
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


def render_period_digests(data: dict, *, history_prefix: str = "./history/") -> str:
    digests = data.get("period_digests")
    if not isinstance(digests, dict):
        return ""
    periods = [
        p for p in (digests.get("periods") or [])
        if isinstance(p, dict) and int(p.get("days_count") or 0) > 0
    ]
    if not periods:
        return ""

    switcher_btns = []
    panels = []
    for idx, p in enumerate(periods):
        key = str(p.get("key", f"p{idx}"))
        label = str(p.get("label", key))
        range_label = str(p.get("range_label", ""))
        active = idx == 0
        switcher_btns.append(
            f'<button type="button" class="period-btn{" is-active" if active else ""}" '
            f'data-period-btn="{escape(key, quote=True)}" aria-pressed="{"true" if active else "false"}">'
            f'<strong>{escape(label, quote=True)}</strong><span>{escape(range_label, quote=True)}</span></button>'
        )

        coverage_note = str(p.get("coverage_note") or "").strip()
        coverage_html = (
            f'<p class="period-coverage-note">{escape(coverage_note, quote=True)}</p>'
            if coverage_note else ""
        )
        ai_rev = p.get("ai_review") if isinstance(p.get("ai_review"), dict) else {}
        ai_blocks = []
        if not _is_placeholder_content(ai_rev.get("macro_thesis")):
            ai_blocks.append(
                '<div class="period-thesis">'
                '<span class="period-thesis-label">周期主线总判</span>'
                f'<p>{escape(str(ai_rev.get("macro_thesis")), quote=True)}</p>'
                '</div>'
            )
        tp = _render_thinking_pair(
            ai_rev.get("first_principles_shift"),
            ai_rev.get("feynman_summary"),
        )
        if tp:
            ai_blocks.append(tp)
        watch_list = [w for w in (ai_rev.get("watch_horizon") or []) if not _is_placeholder_content(w)]
        if watch_list:
            ai_blocks.append(
                '<div class="period-watch"><h4>下一周期拐点观察</h4>'
                f'<ul class="analysis-list">{"".join(f"<li>{escape(str(w), quote=True)}</li>" for w in watch_list)}</ul>'
                '</div>'
            )

        bars_html = "".join(
            f'<div class="period-bar-row"><span>{escape(str(d.get("name", "")), quote=True)}</span>'
            f'<div class="period-bar-track"><div class="period-bar-fill" style="width:{min(100, max(4, int(d.get("pct") or 0)))}%"></div></div>'
            f'<em>{int(d.get("pct") or 0)}%</em></div>'
            for d in (p.get("domain_distribution") or [])[:4]
        )
        hero_html = (
            '<section class="period-hero">'
            '<div class="period-hero-head">'
            f'<h2>{escape(label, quote=True)} · 宏观脉络</h2>'
            f'<span class="period-range-pill">{escape(str(p.get("start_date", "")), quote=True)} ~ {escape(str(p.get("end_date", "")), quote=True)} · {int(p.get("days_count") or 0)} 期</span>'
            '</div>'
            f'{coverage_html}'
            '<div class="period-stats">'
            f'<div class="period-stat"><b>{int(p.get("total_news") or 0)}</b><span>归档快讯</span></div>'
            f'<div class="period-stat"><b>{int(p.get("total_deep") or 0)}</b><span>深度拆解</span></div>'
            f'<div class="period-stat"><b>{int(p.get("policy_count") or 0)}</b><span>政策与官方</span></div>'
            f'<div class="period-stat"><b>{int(p.get("multi_source_count") or 0)}</b><span>多源证实</span></div>'
            '</div>'
            f'{"".join(ai_blocks)}'
            f'{f"<div class=period-bars>{bars_html}</div>" if bars_html else ""}'
            '</section>'
        )

        thread_cards = []
        for t in (p.get("recurring_threads") or [])[:3]:
            traj = t.get("trajectory") or []
            steps = "".join(
                f'<div class="period-traj-step">'
                f'<a href="{escape(history_prefix, quote=True)}{escape(str(st.get("date", "")), quote=True)}.html">{escape(_short_history_label(str(st.get("date", ""))), quote=True)}</a>'
                f'<span>{escape(str(st.get("title", "")), quote=True)}</span></div>'
                for st in traj
            )
            latest_date = str(t.get("latest_date") or "")
            latest_title = str(t.get("latest_title") or "")
            traj_drawer = (
                f'<details class="period-thread-more"><summary>演变轨迹（{len(traj)} 个节点）</summary>'
                f'<div class="period-trajectory">{steps}</div></details>'
                if len(traj) >= 2 else ""
            )
            thread_cards.append(
                '<article class="period-thread">'
                '<div class="period-thread-top">'
                f'<strong>{escape(str(t.get("theme", "")), quote=True)}</strong>'
                f'<span class="period-thread-meta">跨 {int(t.get("days_count") or 0)} 天 · {int(t.get("item_count") or 0)} 条</span>'
                '</div>'
                f'<div class="period-thread-latest"><a href="{escape(history_prefix, quote=True)}{escape(latest_date, quote=True)}.html">{escape(_short_history_label(latest_date), quote=True)}</a><span>{escape(latest_title, quote=True)}</span></div>'
                f'{traj_drawer}'
                '</article>'
            )
        threads_html = (
            '<section class="period-block">'
            '<div class="period-block-head"><h3>核心发酵主线（Top 3）</h3><span>点击节点看跨日演变</span></div>'
            f'<div class="period-thread-list">{"".join(thread_cards)}</div>'
            '</section>'
            if thread_cards else ""
        )

        ms_items = p.get("milestones") or []
        ms_cards = []
        for m in ms_items:
            d_str = str(m.get("date", ""))
            tag_cls = " is-policy" if m.get("is_policy") else ""
            ms_cards.append(
                '<article class="period-ms-compact">'
                f'<a class="period-ms-date" href="{escape(history_prefix, quote=True)}{escape(d_str, quote=True)}.html">{escape(_short_history_label(d_str), quote=True)}</a>'
                f'<span class="period-ms-tag{tag_cls}">{escape(str(m.get("tag", "")), quote=True)}</span>'
                f'<span class="period-ms-title">{escape(str(m.get("title", "")), quote=True)}</span>'
                '</article>'
            )
        milestones_html = (
            '<details class="period-drawer">'
            f'<summary><span>重大政策与实质落地大事记</span><small>精选 {len(ms_cards)} 条</small></summary>'
            f'<div class="period-drawer-body"><div class="period-milestone-list">{"".join(ms_cards)}</div></div>'
            '</details>'
            if ms_cards else ""
        )

        chain_items = p.get("industry_chains") or []
        total_chains = max(len(chain_items), int(p.get("total_unique_chains") or 0))
        chain_cards = []
        for c in chain_items:
            d_str = str(c.get("date", ""))
            chain_cards.append(
                '<article class="period-chain-row">'
                f'<a href="{escape(history_prefix, quote=True)}{escape(d_str, quote=True)}.html">{escape(_short_history_label(d_str), quote=True)}</a>'
                f'<strong>{escape(str(c.get("chain_name", "")), quote=True)}</strong>'
                f'<span>{escape(str(c.get("tag", "#商业规律")), quote=True)}</span>'
                '</article>'
            )
        chain_count_label = (
            f"近期 {len(chain_cards)} / 累计 {total_chains} 条"
            if total_chains > len(chain_cards) else f"共 {len(chain_cards)} 条"
        )
        chains_html = (
            '<details class="period-drawer">'
            f'<summary><span>本周期产业链知识沉淀</span><small>{chain_count_label}</small></summary>'
            f'<div class="period-drawer-body"><div class="period-chain-list">{"".join(chain_cards)}</div></div>'
            '</details>'
            if chain_cards else ""
        )

        panels.append(
            f'<div class="period-panel" data-period-panel="{escape(key, quote=True)}"{"" if active else " hidden"}>'
            f'<div class="period-view">{hero_html}{threads_html}{milestones_html}{chains_html}</div>'
            '</div>'
        )

    return (
        '<div class="period-hub" aria-label="宏观周期复盘">'
        f'<div class="period-switcher" role="group" aria-label="切换周期视角">{"".join(switcher_btns)}</div>'
        f'{"".join(panels)}'
        '</div>'
    )


def render_html(data: dict, json_url: str = "./latest.json") -> str:
    initial_json = json.dumps(data, ensure_ascii=False).replace("</script>", "<\\/script>")
    json_url_js = json.dumps(json_url, ensure_ascii=False)
    is_history_page = json_url.startswith("../")
    asset_prefix = "../" if is_history_page else "./"
    history_prefix = "./" if is_history_page else "./history/"
    home_href = "../" if is_history_page else ""
    style_href = f"{asset_prefix}style.css?v={style_asset_version()}"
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
    static_chain_lesson = render_unified_industry_chain(data.get("industry_chain"))
    static_industry = ""
    static_period_digests = render_period_digests(data, history_prefix=history_prefix)
    static_deep_reports = render_static_deep_reports(data)
    static_history_followups = render_history_followups(data)
    static_date_switcher = render_header_date_switcher(
        data,
        history_prefix=history_prefix,
        home_href=home_href,
    )
    deep_count = len(_visible_deep_reports(data))
    has_chain = bool(static_chain_lesson or static_industry)
    has_period = bool(static_period_digests)
    category_buttons = "".join(
        f'<button type="button" class="category-filter" '
        f'data-category-filter="{escape(sec["id"], quote=True)}" '
        f'aria-pressed="false">{escape(SHORT_CATEGORY_LABELS.get(sec["id"], sec["name"]), quote=True)} {len(sec.get("items", []))}</button>'
        for sec in sections if sec.get("items")
    )
    page_date = str(data.get("date", ""))
    page_title = f"{page_date} · 洞见"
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
  <meta name="apple-mobile-web-app-title" content="洞见" />
  <meta name="description" content="{share_description_attr}" />
  <meta property="og:type" content="website" />
  <meta property="og:site_name" content="洞见" />
  <meta property="og:title" content="{share_title}" />
  <meta property="og:description" content="{share_description_attr}" />
  <meta property="og:url" content="{page_url}" />
  <meta property="og:image" content="{page_url}icon-512.png" />
  <meta name="twitter:card" content="summary">
  <meta name="twitter:title" content="{share_title}" />
  <meta name="twitter:description" content="{share_description_attr}" />
  <link rel="canonical" href="{page_url}" />
  <link rel="manifest" href="{asset_prefix}manifest.webmanifest" />
  <link rel="apple-touch-icon" href="{asset_prefix}icon-192.png" />
  <link rel="stylesheet" href="{style_href}" />
  <title>{share_title}</title>
</head>
<body id="top">
  <div class="read-progress-bar" id="readProgressBar" aria-hidden="true"></div>
  <div class="wrap">
    <header>
      <div class="masthead-top">
        <div class="masthead-brand">
          <h1 id="pageTitle">洞见</h1>
          {static_date_switcher}
        </div>
        <div class="toolbar">
          <button type="button" class="tool-btn" id="fontBtn" aria-pressed="false" title="切换标准/大字号">A+</button>
          <button type="button" class="tool-btn" id="refreshBtn">刷新</button>
          <button type="button" class="tool-btn" id="copyBtn">复制</button>
          <button type="button" class="tool-btn" id="themeBtn">主题</button>
        </div>
      </div>
      <div class="eyebrow">
        <div class="eyebrow-left">
          <span id="liveStatus"><span class="live-dot"></span>更新于 {escape(page_updated or "--:--", quote=True)}</span>
          <span class="eyebrow-sep">·</span>
          <span id="metaCount">{static_signal_count or len(focus_items)} 信号 · {deep_count} 深度 · {total_items} 快讯</span>
          <span id="progressText" hidden></span>
        </div>
      </div>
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
    </div>

    <nav class="tab-bar" id="tabBar" role="tablist" aria-label="简报板块">
      <button type="button" class="tab-btn is-active" role="tab" aria-selected="true" data-tab-btn="signals">今日信号<span class="tab-count" id="tabCountSignals">{static_signal_count or len(focus_items)}</span></button>
      <button type="button" class="tab-btn" role="tab" aria-selected="false" data-tab-btn="deep">深度拆解<span class="tab-count" id="tabCountDeep">{deep_count}</span></button>
      <button type="button" class="tab-btn" role="tab" aria-selected="false" data-tab-btn="chain"{"" if has_chain else " hidden"}>产业链</button>
      <button type="button" class="tab-btn" role="tab" aria-selected="false" data-tab-btn="macro"{"" if has_period else " hidden"}>宏观周期</button>
      <button type="button" class="tab-btn" role="tab" aria-selected="false" data-tab-btn="all">全部快讯<span class="tab-count" id="fullCount">{total_items}</span></button>
    </nav>

    <section class="tab-panel" data-tab-panel="signals">
      <div id="signalMount">{static_top_events}</div>
      <div id="focusMount">{static_focus}</div>
      <div id="historyFollowupsMount">{static_history_followups}</div>
    </section>

    <section class="tab-panel" data-tab-panel="deep" hidden>
      <div id="deepReportsMount">{static_deep_reports}</div>
    </section>

    <section class="tab-panel" data-tab-panel="chain" hidden>
      <div id="industryMount">{static_chain_lesson}{static_industry}</div>
    </section>

    <section class="tab-panel" data-tab-panel="macro" hidden>
      <div id="periodMount">{static_period_digests}</div>
    </section>

    <section class="tab-panel" data-tab-panel="all" hidden>
      <div class="full-brief" id="fullBrief">
        <nav class="cat-nav" id="navMount" aria-label="分类筛选">
          <button type="button" class="category-filter active" data-category-filter="all" aria-pressed="true">全部</button>
          {category_buttons}
        </nav>
        <main id="mainMount"></main>
      </div>
    </section>

    <dialog class="history-dialog" id="historyDialog">
      <div class="history-dialog-head">
        <div><h2 id="historyDialogTitle">历史简报</h2><p id="historyDialogMeta"></p></div>
        <button type="button" class="tool-btn" id="historyDialogClose" aria-label="关闭历史简报">关闭</button>
      </div>
      <div class="history-dialog-body" id="historyDialogBody"></div>
    </dialog>

    <footer>
      来源链接均已清洗核验 · 打开页面时检查更新 · <a href="#top">返回顶部 ↑</a>
    </footer>
  </div>

  <script>
    (function () {{
      const DATA_URL = {json_url_js};
      const IS_HISTORY_PAGE = {"true" if is_history_page else "false"};
      const HISTORY_PREFIX = {json.dumps(history_prefix, ensure_ascii=False)};
      const HOME_HREF = {json.dumps(home_href, ensure_ascii=False)};
      const SW_URL = {json.dumps(f"{asset_prefix}sw.js", ensure_ascii=False)};
      const HISTORY_RECENT_LIMIT = {HISTORY_RECENT_LIMIT};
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

      function renderKeyFacts(item) {{
        const facts = (item.key_facts || []).filter(
          (fact) => fact && fact.text && /\\d/.test(String(fact.text))
        );
        if (!facts.length) return "";
        const rows = facts.map((fact) => {{
          const sourceName = esc(fact.source_name || item.source_name || "原文");
          const url = esc(fact.source_url || item.source_url || item.url || "");
          const date = esc(fact.time_basis || fact.published_at_label || item.published_at_label || "时间未知");
          const source = url
            ? `<a href="${{url}}" target="_blank" rel="noopener noreferrer">${{sourceName}}</a>`
            : sourceName;
          return `<li><span>${{esc(fact.text)}}</span><small>${{date}} · ${{source}}</small></li>`;
        }}).join("");
        return `<details class="fact-evidence"><summary>关键数字与出处</summary><ul>${{rows}}</ul></details>`;
      }}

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
        document.getElementById("historyDialogTitle").textContent = `${{data.date}} · 洞见`;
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
        if (readSet.size > 0) {{
          progressText.textContent = `已标记 ${{readSet.size}} 条`;
          progressText.hidden = false;
        }} else {{
          progressText.hidden = true;
        }}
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

      const chainLessonFlowHTML = (chain) => {{
        const stages = Array.isArray(chain.stages) && chain.stages.length
          ? chain.stages
          : (chain.core_nodes || []).map((node) => ({{stage_name: node.stage, nodes: [node]}}));
        const pills = stages.map((stage) => {{
          const node = (stage.nodes || [])[0];
          if (!node) return "";
          const stageName = stage.stage_name || stage.stage || "环节";
          const nodeTitle = node.node_title || node.name || "";
          if (!nodeTitle) return "";
          return `<span class="chain-flow-pill"><em>${{esc(stageName)}}</em>${{esc(nodeTitle)}}</span>`;
        }}).filter(Boolean);
        if (!pills.length) return "";
        return `<div class="chain-flow-nodes">${{pills.join('<span class="chain-flow-arrow" aria-hidden="true">→</span>')}}</div>`;
      }};

      const compactPlayerBadge = (text) => {{
        const raw = String(text || "").trim();
        if (!raw || /^(?:公开材料未|暂无|尚未核实)/.test(raw)) return "";
        const cleaned = raw.replace(/（[^）]*背景知识[^）]*）/g, "").replace(/^[\\s，、。]+|[\\s，、。]+$/g, "");
        if (!cleaned) return "";
        return cleaned.length > 24 ? `${{cleaned.slice(0, 24)}}…` : cleaned;
      }};

      const renderThinkingPair = (firstPrinciples, feynmanExplanation) => {{
        const cards = [];
        if (!isPlaceholderValue(firstPrinciples)) {{
          const rows = [];
          if (firstPrinciples && typeof firstPrinciples === "object" && !Array.isArray(firstPrinciples)) {{
            const essence = firstPrinciples.core_essence || firstPrinciples.essence || "";
            const constraint = firstPrinciples.hard_constraint || firstPrinciples.constraint || "";
            if (!isPlaceholderValue(essence)) {{
              rows.push(`<div class="thinking-row"><b>本质</b><span>${{deepNestedDisplay(essence)}}</span></div>`);
            }}
            if (!isPlaceholderValue(constraint)) {{
              rows.push(`<div class="thinking-row"><b>硬约束</b><span>${{deepNestedDisplay(constraint)}}</span></div>`);
            }}
          }} else {{
            rows.push(`<p class="thinking-prose">${{deepNestedDisplay(firstPrinciples)}}</p>`);
          }}
          if (rows.length) {{
            cards.push(`<article class="thinking-card is-fp"><span class="thinking-badge">底层逻辑</span>${{rows.join("")}}</article>`);
          }}
        }}
        if (!isPlaceholderValue(feynmanExplanation)) {{
          cards.push(`<article class="thinking-card is-feynman"><span class="thinking-badge">通俗解读</span><p class="thinking-prose">${{deepNestedDisplay(feynmanExplanation)}}</p></article>`);
        }}
        return cards.length ? `<div class="thinking-grid">${{cards.join("")}}</div>` : "";
      }};

      const renderUnifiedIndustryChain = (chain) => {{
        if (!chain || isPlaceholderValue(chain.chain_name || chain.title)) return "";
        const chainName = chain.chain_name || chain.title;
        const mode = String(chain.knowledge_mode || "").trim();
        const modeLabel = mode === "background" ? '<span class="chain-lesson-mode">延伸科普</span>' : "";
        const bgNote = mode === "background" && !isPlaceholderValue(chain.background_note)
          ? `<p class="chain-lesson-note">${{esc(chain.background_note)}}</p>`
          : "";
        const sourceLink = chain.source_url
          ? `<a class="chain-hero-source" href="${{esc(chain.source_url)}}" target="_blank" rel="noopener noreferrer">触发新闻：${{esc(chain.source_name || "原文")}} ↗</a>`
          : "";
        const trigger = !isPlaceholderValue(chain.trigger_explanation) ? chain.trigger_explanation : chain.news_title;
        const focus = !isPlaceholderValue(chain.learning_focus)
          ? chain.learning_focus
          : (chain.cognitive_takeaway?.insight || "");
        const stageData = Array.isArray(chain.stages) && chain.stages.length
          ? chain.stages
          : (chain.core_nodes || []).map((node) => ({{ stage_name: node.stage, nodes: [node] }}));

        let pillIdx = 0;
        const flowPills = stageData.map((stage) => {{
          const node = (stage.nodes || [])[0];
          if (!node) return "";
          const stageName = stage.stage_name || stage.stage || "环节";
          const nodeTitle = node.node_title || node.name || "";
          if (!nodeTitle) return "";
          pillIdx += 1;
          return `<button type="button" class="chain-flow-pill" data-chain-node="chain-node-${{pillIdx}}"><em>${{esc(stageName)}}</em>${{esc(nodeTitle)}}</button>`;
        }}).filter(Boolean);
        const flowHTML = flowPills.length
          ? `<div class="chain-flow-nodes">${{flowPills.join('<span class="chain-flow-arrow" aria-hidden="true">→</span>')}}</div>`
          : "";

        const heroHTML = `
          <section class="chain-hero">
            <div class="chain-hero-top">
              <div class="chain-hero-badges"><span class="chain-lesson-kicker">今日产业链小课</span>${{modeLabel}}</div>
              ${{sourceLink}}
            </div>
            <h2>${{esc(chainName)}}</h2>
            ${{bgNote}}
            ${{!isPlaceholderValue(trigger) ? `<p class="chain-hero-trigger">${{esc(trigger)}}</p>` : ""}}
            ${{flowHTML}}
            ${{!isPlaceholderValue(focus) ? `<div class="chain-focus-strip"><span>核心关系</span><p>${{esc(focus)}}</p></div>` : ""}}
          </section>`;

        const thinkingHTML = renderThinkingPair(chain.first_principles, chain.feynman_explanation);

        let nodeIdx = 0;
        const nodeCards = stageData.flatMap((stage) => {{
          const stageName = stage.stage_name || stage.stage || "环节";
          return (stage.nodes || []).map((node) => {{
            const title = node.node_title || node.name || "";
            if (!title) return "";
            nodeIdx += 1;
            const plainRaw = String(node.plain_explanation || node.summary || "").trim();
            const playerBadge = compactPlayerBadge(node.representative_players);
            const playerHTML = playerBadge ? `<span class="chain-node-player">${{esc(playerBadge)}}</span>` : "";
            const catalystRaw = String(node.news_catalyst || "");
            let catalystClass = "is-neutral";
            let catalystLabel = "事件催化";
            let catalystText = catalystRaw;
            if (catalystRaw.includes("【业绩/订单驱动】") || catalystRaw.includes("【实质订单驱动】")) {{
              catalystClass = "is-order";
              catalystLabel = catalystRaw.includes("【实质订单驱动】") ? "实质订单驱动" : "业绩/订单驱动";
              catalystText = catalystRaw.replace(/【(?:业绩\\/订单驱动|实质订单驱动)】/, "").trim();
            }} else if (catalystRaw.includes("【技术验证/远期催化】")) {{
              catalystClass = "is-forward";
              catalystLabel = "技术验证/远期催化";
              catalystText = catalystRaw.replace("【技术验证/远期催化】", "").trim();
            }}
            const rows = [];
            if (!isPlaceholderValue(node.business_model)) {{
              rows.push(`<div class="detail-row"><span class="detail-label">盈利模式</span><span class="detail-text">${{esc(node.business_model)}}</span></div>`);
            }}
            if (!isPlaceholderValue(node.moat_and_power)) {{
              rows.push(`<div class="detail-row"><span class="detail-label is-moat">壁垒议价</span><span class="detail-text">${{esc(node.moat_and_power)}}</span></div>`);
            }}
            if (!isPlaceholderValue(node.representative_players)) {{
              rows.push(`<div class="detail-row"><span class="detail-label is-players">核心代表</span><span class="detail-text">${{esc(node.representative_players)}}</span></div>`);
            }}
            if (!isPlaceholderValue(catalystText)) {{
              rows.push(`<div class="detail-row"><span class="detail-label is-catalyst">新闻催化</span><span class="detail-text"><span class="catalyst-badge ${{catalystClass}}">${{catalystLabel}}</span>${{esc(catalystText)}}</span></div>`);
            }}
            if (!isPlaceholderValue(node.business_evidence)) {{
              const evLinks = renderEvidenceLinks(node.evidence_urls || [], String(chain.source_url || ""));
              rows.push(`<div class="detail-row"><span class="detail-label">业务依据</span><span class="detail-text">${{esc(node.business_evidence)}}${{evLinks}}</span></div>`);
            }}
            return `<details class="chain-node" id="chain-node-${{nodeIdx}}"${{nodeIdx === 1 ? " open" : ""}}><summary><div class="chain-node-head"><div class="chain-node-top"><span class="stage-badge">${{String(nodeIdx).padStart(2, "0")}} ${{esc(stageName)}}</span><span class="chain-node-title">${{esc(title)}}</span>${{playerHTML}}</div>${{plainRaw ? `<p class="chain-node-plain">${{esc(plainRaw)}}</p>` : ""}}</div><span class="node-chevron" aria-hidden="true">⌄</span></summary><div class="chain-node-body">${{rows.join("")}}</div></details>`;
          }});
        }}).filter(Boolean);
        const nodesHTML = nodeCards.length
          ? `<section class="chain-nodes-block"><div class="chain-section-title"><h3>上中下游拆解</h3><span>点击节点展开商业模式与壁垒</span></div>${{nodeCards.join("")}}</section>`
          : "";

        const macro = chain.macro_overview || {{}};
        const takeaway = chain.cognitive_takeaway || {{}};
        const macroRows = [];
        if (!isPlaceholderValue(macro.profit_pool)) {{
          const plain = macroPlainText(macro, "profit_pool");
          macroRows.push(`<div class="chain-macro-row"><span>利润池</span><div class="chain-macro-val"><p>${{esc(macro.profit_pool)}}</p>${{plain ? `<p class="chain-macro-plain">${{esc(plain)}}</p>` : ""}}</div></div>`);
        }}
        if (!isPlaceholderValue(macro.key_kpi)) {{
          const plain = macroPlainText(macro, "key_kpi");
          macroRows.push(`<div class="chain-macro-row"><span>跟踪指标</span><div class="chain-macro-val"><p>${{esc(macro.key_kpi)}}</p>${{plain ? `<p class="chain-macro-plain">${{esc(plain)}}</p>` : ""}}</div></div>`);
        }}
        if (!isPlaceholderValue(macro.expectation_gap)) {{
          macroRows.push(`<div class="chain-macro-row is-gap"><span>预期差</span><div class="chain-macro-val"><p>${{esc(macro.expectation_gap)}}</p></div></div>`);
        }}
        if (!isPlaceholderValue(takeaway.insight)) {{
          const tagText = esc(takeaway.tag || "#商业规律");
          macroRows.push(`<div class="chain-macro-row is-rule"><span>商业规律</span><div class="chain-macro-val"><p>${{esc(takeaway.insight)}}</p><div class="chain-rule-foot"><button type="button" class="cognitive-tag" data-cognitive-tag="${{tagText}}" aria-pressed="false">${{tagText}} · 标记本日规律</button></div></div></div>`);
        }}
        const macroHTML = macroRows.length ? `<section class="chain-macro">${{macroRows.join("")}}</section>` : "";

        let quizHTML = "";
        if (!isPlaceholderValue(chain.self_test_question)) {{
          let ans = chain.self_test_answer;
          if (isPlaceholderValue(ans)) {{
            const fb = [focus, macro.profit_pool_plain].filter((v) => !isPlaceholderValue(v));
            ans = [...new Set(fb.map((v) => String(v).trim()))].join(" ");
          }}
          const ansHTML = !isPlaceholderValue(ans)
            ? `<details class="chain-quiz-answer"><summary>先想几秒，点击看参考思路</summary><p>${{esc(ans)}}</p></details>`
            : "";
          quizHTML = `<section class="chain-quiz"><span class="chain-quiz-kicker">延伸思考</span><p class="chain-quiz-q">${{esc(chain.self_test_question)}}</p>${{ansHTML}}</section>`;
        }}
        return `<div class="chain-hub" aria-label="今日产业链小课">${{heroHTML}}${{thinkingHTML}}${{nodesHTML}}${{macroHTML}}${{quizHTML}}</div>`;
      }};

      const renderChainLesson = (chain) => {{
        if (!chain || isPlaceholderValue(chain.chain_name || chain.title)) return "";
        const trigger = !isPlaceholderValue(chain.trigger_explanation)
          ? chain.trigger_explanation
          : chain.news_title;
        const flowHTML = chainLessonFlowHTML(chain);
        const focus = !isPlaceholderValue(chain.learning_focus)
          ? chain.learning_focus
          : (chain.cognitive_takeaway?.insight || "");
        const blocks = [
          !isPlaceholderValue(trigger)
            ? `<div class="chain-lesson-row"><b>今天为什么学这条链</b><p>${{esc(trigger)}}</p></div>`
            : "",
          flowHTML
            ? `<div class="chain-lesson-row"><b>上下游链条</b>${{flowHTML}}</div>`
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
        const rows = [["短期 · 1–7天", "short_term"], ["中期 · 1–3月", "medium_term"], ["长期 · 1–3年", "long_term"]]
          .filter(([, key]) => !isPlaceholderValue(value[key]))
          .map(([label, key]) => {{
            const item = value[key];
            let inner = "";
            if (item && typeof item === "object" && !Array.isArray(item)) {{
              const parts = [];
              if (!isPlaceholderValue(item.judgment)) {{
                parts.push(`<p class="trend-judgment">${{deepNestedDisplay(item.judgment)}}</p>`);
              }}
              if (!isPlaceholderValue(item.uncertainty)) {{
                parts.push(`<p class="trend-note"><span>变数</span>${{deepNestedDisplay(item.uncertainty)}}</p>`);
              }}
              inner = parts.join("") || deepNestedDisplay(item);
            }} else {{
              inner = `<p class="trend-judgment">${{deepNestedDisplay(item)}}</p>`;
            }}
            return `<article class="trend-card"><h5>${{label}}</h5>${{inner}}</article>`;
          }}).join("");
        return rows ? `<div class="trend-grid">${{rows}}</div>` : deepNestedDisplay(value);
      }};
      const renderDeepList = (value) => {{
        if (!Array.isArray(value)) return deepNestedDisplay(value);
        const rows = value.filter((item) => !isPlaceholderValue(item))
          .map((item) => `<li>${{deepNestedDisplay(item)}}</li>`).join("");
        return rows ? `<ul class="analysis-list">${{rows}}</ul>` : '<span class="deep-empty">暂无信息</span>';
      }};
      const normUrl = (value) => String(value || "").trim().replace(/\\/+$/, "");
      const renderEvidenceLinks = (urls, primaryUrl = "", sourceMap = {{}}) => {{
        if (!Array.isArray(urls) || !urls.length) return "";
        const primaryKey = normUrl(primaryUrl);
        const seen = new Set();
        const links = urls.map((url, index) => {{
          const norm = normUrl(url);
          if (!norm || seen.has(norm) || (primaryKey && norm === primaryKey)) return "";
          seen.add(norm);
          let label = sourceMap[norm] ? `来源：${{sourceMap[norm]}} ↗` : "";
          if (!label) {{
            try {{
              const parsed = new URL(url);
              label = `${{parsed.host}} ↗`;
            }} catch {{ label = `证据${{index + 1}} ↗`; }}
          }}
          return `<a href="${{esc(url)}}" target="_blank" rel="noopener noreferrer">${{esc(label)}}</a>`;
        }}).filter(Boolean).join("");
        return links ? `<div class="evidence-links">${{links}}</div>` : "";
      }};
      const renderClaimEvidence = (value, primaryUrl = "", sourceMap = {{}}) => {{
        if (!Array.isArray(value)) return deepNestedDisplay(value);
        const cards = value.map((item) => {{
          if (!item || typeof item !== "object") return "";
          const classification = item.classification || "unverified";
          const label = CLAIM_LABELS[classification] || "尚待验证";
          const claim = isPlaceholderValue(item.claim) ? "" : `<strong>${{deepNestedDisplay(item.claim)}}</strong>`;
          const explanation = isPlaceholderValue(item.explanation) ? "" : `<p>${{deepNestedDisplay(item.explanation)}}</p>`;
          const links = renderEvidenceLinks(item.evidence_urls || [], primaryUrl, sourceMap);
          if (!claim && !explanation && !links) return "";
          return `<article class="evidence-card"><span class="evidence-badge is-${{esc(classification)}}">${{esc(label)}}</span>${{claim}}${{explanation}}${{links}}</article>`;
        }}).join("");
        return cards ? `<div class="evidence-list">${{cards}}</div>` : '<span class="deep-empty">暂无证据记录</span>';
      }};
      const isFillerAnalysisSection = (item) => {{
        const title = String(item?.title || "").trim();
        const content = String(item?.content || "").trim();
        if (title.includes("公开材料未给出") || title.includes("未给出") || title.includes("信息不足")) return true;
        return /^(?:公开材料未给出|公开材料没有披露|目前无法判断|尚未核实)/.test(content);
      }};
      const renderAnalysisSections = (value, primaryUrl = "", sourceMap = {{}}) => {{
        if (!Array.isArray(value)) return deepNestedDisplay(value);
        const valid = value.filter((item) => item && typeof item === "object" && !isPlaceholderValue(item.content));
        const nonFiller = valid.filter((item) => !isFillerAnalysisSection(item));
        const chosen = nonFiller.length ? nonFiller : valid;
        const cards = chosen
          .map((item) => `<article class="analysis-section-card"><h5>${{deepNestedDisplay(item.title || "分析")}}</h5><p>${{deepNestedDisplay(item.content)}}</p>${{renderEvidenceLinks(item.evidence_urls || [], primaryUrl, sourceMap)}}</article>`)
          .join("");
        return `<div class="analysis-section-list">${{cards}}</div>`;
      }};
      const renderCounterEvidence = (value, primaryUrl = "", sourceMap = {{}}) => {{
        if (!Array.isArray(value)) return deepNestedDisplay(value);
        if (!value.length) return '<span class="deep-empty">暂未发现相反证据，仍需继续观察。</span>';
        const cards = value.map((item) => {{
          if (!item || typeof item !== "object") return "";
          const claim = isPlaceholderValue(item.claim) ? "" : `<strong>${{deepNestedDisplay(item.claim)}}</strong>`;
          const explanation = isPlaceholderValue(item.explanation) ? "" : `<p>${{deepNestedDisplay(item.explanation)}}</p>`;
          const links = renderEvidenceLinks(item.evidence_urls || [], primaryUrl, sourceMap);
          if (!claim && !explanation && !links) return "";
          return `<article class="counter-card">${{claim}}${{explanation}}${{links}}</article>`;
        }}).join("");
        return cards ? `<div class="counter-list">${{cards}}</div>` : '<span class="deep-empty">暂未发现相反证据，仍需继续观察。</span>';
      }};
      const renderEnterpriseRoles = (value, primaryUrl = "", sourceMap = {{}}) => {{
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
          return `<article class="enterprise-card"><div class="enterprise-head"><strong>${{deepNestedDisplay(item.company || "未命名企业")}}</strong><span class="relationship-badge is-${{esc(relationship)}}">${{esc(relationshipLabel)}}</span></div>${{role}}${{evidence}}${{financial}}${{renderEvidenceLinks(item.evidence_urls || [], primaryUrl, sourceMap)}}</article>`;
        }}).join("");
        return `<div class="enterprise-list">${{cards}}</div>`;
      }};
      const renderDeepField = (key, value, primaryUrl = "", sourceMap = {{}}) => {{
        if (key === "industry_chain") return renderDeepIndustry(value);
        if (key === "winners_losers") return renderDeepWinners(value);
        if (key === "trends") return renderDeepTrends(value);
        if (key === "risks" || key === "watch_metrics") return renderDeepList(value);
        if (key === "claim_evidence") return renderClaimEvidence(value, primaryUrl, sourceMap);
        if (key === "analysis_sections") return renderAnalysisSections(value, primaryUrl, sourceMap);
        if (key === "counter_evidence") return renderCounterEvidence(value, primaryUrl, sourceMap);
        if (key === "enterprise_roles") return renderEnterpriseRoles(value, primaryUrl, sourceMap);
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

      const visibleDeepReports = (reports) => {{
        const list = Array.isArray(reports) ? reports.filter((r) => r && typeof r === "object") : [];
        const complete = list.filter((r) => r.status !== "failed");
        return complete.length ? complete : list;
      }};

      const matchDeepReportIndex = (event, allItems, deepReports) => {{
        const visible = visibleDeepReports(deepReports).filter((r) => r.status !== "failed");
        if (!visible.length) return 0;
        const ids = new Set();
        const urls = new Set();
        (event.source_ids || []).forEach((sourceId) => {{
          const src = allItems[Number(sourceId) - 1];
          if (!src) return;
          if (src.id) ids.add(String(src.id));
          const u = normUrl(src.source_url || src.url || "");
          if (u) urls.add(u);
        }});
        for (let i = 0; i < visible.length; i += 1) {{
          const report = visible[i];
          if (report.news_id && ids.has(String(report.news_id))) return i + 1;
          if (report.source_url && urls.has(normUrl(report.source_url))) return i + 1;
        }}
        return 0;
      }};

      const SHORT_CATEGORY_LABELS = {{
        politics_policy: "政策法规",
        world: "国际局势",
        macro: "宏观经济",
        finance: "财经金融",
        tech_ai: "科技与AI",
        business_industry: "商业产业",
        energy: "能源",
        space_defense: "航天国防",
        society: "社会民生",
        health_education: "医疗教育",
        environment: "环境自然"
      }};

      const computeSignalStars = (event, rankIndex, corrobCount, isOfficial, hasDeep) => {{
        const tag = String(event?.signal_tag || "");
        let stars = {{"实质落地": 4, "博弈升温": 3, "情绪嘴炮": 2}}[tag] || 3;
        if (tag === "实质落地" && (rankIndex <= 2 || corrobCount >= 2 || isOfficial || hasDeep)) stars += 1;
        else if (tag === "博弈升温" && (corrobCount >= 2 || isOfficial || hasDeep)) stars += 1;
        return Math.max(2, Math.min(5, stars));
      }};
      const computeNewsStars = (item) => {{
        const scores = item?.scores || {{}};
        const hasScores = ["news_importance", "long_term_impact", "business_value"].every((k) => typeof scores[k] === "number");
        let w = hasScores
          ? (scores.news_importance * 1.4 + scores.long_term_impact * 1.2 + scores.business_value * 1.0) / 3.6
          : (item?.importance === "high" ? 7.4 : 6.4);
        if (item?.importance === "high") w += 0.6;
        if (item?.source_tier === "official") w += 0.6;
        if (item?.verification_status === "multi_source" || Number(item?.corroboration_count || 0) >= 2) w += 0.5;
        if (w >= 8.7) return 5;
        if (w >= 7.7) return 4;
        if (w >= 6.6) return 3;
        return 2;
      }};
      const renderStarRating = (stars) => {{
        const n = Math.max(1, Math.min(5, Number(stars || 3)));
        const cls = n >= 5 ? " is-top" : "";
        return `<span class="star-rating${{cls}}" title="重点指数：${{n}}/5 星" aria-label="重点指数 ${{n}} 星（满分 5 星）">${{"★".repeat(n)}}</span>`;
      }};

      const renderTopEvents = (data) => {{
        const events = Array.isArray(data.top_events) ? data.top_events.slice(0, 5) : [];
        if (!events.length) return "";
        const allItems = data.news_items && data.news_items.length
          ? data.news_items
          : (data.sections || []).flatMap((section) => section.items || []);
        const deepReports = data.deep_reports || [];
        const tagClasses = {{"实质落地": "is-landed", "博弈升温": "is-rising", "情绪嘴炮": "is-talk"}};
        const validEvents = events.filter((ev) => ev && ev.event_title && tagClasses[String(ev.signal_tag || "")]);
        if (!validEvents.length) return "";

        const tagCounts = {{"实质落地": 0, "博弈升温": 0, "情绪嘴炮": 0}};
        validEvents.forEach((ev) => {{ tagCounts[String(ev.signal_tag)] += 1; }});
        const filterBtns = [
          `<button type="button" class="signal-filter-btn is-active" data-signal-filter="all" aria-pressed="true">全部 ${{validEvents.length}}</button>`,
          ...Object.entries(tagClasses)
            .filter(([tag]) => tagCounts[tag] > 0)
            .map(([tag, cls]) => `<button type="button" class="signal-filter-btn ${{cls}}" data-signal-filter="${{esc(tag)}}" aria-pressed="false"><span class="signal-filter-dot" aria-hidden="true"></span>${{esc(tag)}} ${{tagCounts[tag]}}</button>`)
        ];
        const filterBar = validEvents.length >= 2
          ? `<div class="signal-filter-bar"><div class="signal-filters" role="group" aria-label="按信号级别筛选">${{filterBtns.join("")}}</div><span class="signal-filter-hint">默认展示变化与影响</span></div>`
          : "";

        const fields = [
          ["变化", "delta", "is-delta"],
          ["影响", "impact", "is-impact"]
        ];
        const cards = validEvents.map((event, index) => {{
          const tag = String(event.signal_tag || "");
          const matchedSources = [];
          const sourceLinks = (event.source_ids || []).map((sourceId) => {{
            const source = allItems[Number(sourceId) - 1];
            if (!source) return "";
            matchedSources.push(source);
            const url = source.source_url || source.url || "";
            const label = `#${{sourceId}} ${{source.source_name || "原文"}} ↗`;
            return url
              ? `<a href="${{esc(url)}}" target="_blank" rel="noopener noreferrer">${{esc(label)}}</a>`
              : `<span>#${{sourceId}} ${{esc(source.source_name || "原文")}}</span>`;
          }}).filter(Boolean);

          const primarySrc = matchedSources[0] || null;
          const domainLabel = primarySrc
            ? (SHORT_CATEGORY_LABELS[primarySrc.category_id] || String(primarySrc.category_name || "").trim())
            : "";
          const domainHTML = domainLabel ? `<span class="signal-domain">${{esc(domainLabel)}}</span>` : "";
          const corrob = Math.max(matchedSources.length, Number(primarySrc?.corroboration_count || 0));
          let srcMetaHTML = "";
          let primaryLinkHTML = "";
          if (primarySrc) {{
            const pName = String(primarySrc.source_name || "原文").trim();
            const pUrl = String(primarySrc.source_url || primarySrc.url || "").trim();
            srcMetaHTML = corrob >= 2
              ? `<span class="signal-src-meta is-multi">${{esc(pName)}} 等${{corrob}}源</span>`
              : `<span class="signal-src-meta">${{esc(pName)}} · 单源</span>`;
            if (pUrl) {{
              primaryLinkHTML = `<a class="signal-src-link" href="${{esc(pUrl)}}" target="_blank" rel="noopener noreferrer">${{esc(pName)}}原文 ↗</a>`;
            }}
          }}

          const fieldHTML = fields.map(([label, key, cls]) =>
            isPlaceholderValue(event[key]) ? "" :
              `<div class="signal-field ${{cls}}"><span>${{label}}</span><p>${{esc(event[key])}}</p></div>`
          ).join("");
          const extraRows = [
            ["一句本质", "essence", "is-essence"],
            ["底层原因", "why_it_happened", ""],
            ["后续观察", "watch_next", ""],
            ["报道盲区", "blindspot", "is-blindspot"]
          ]
            .filter(([, key]) => !isPlaceholderValue(event[key]))
            .map(([label, key, cls]) => `<div class="signal-detail-row ${{cls}}"><b>${{label}}</b><span>${{esc(event[key])}}</span></div>`)
            .join("");
          const extraSourcesHTML = (sourceLinks.length > 1 || !primaryLinkHTML) && sourceLinks.length
            ? `<div class="signal-sources">${{sourceLinks.join("")}}</div>`
            : "";
          const deepIdx = matchDeepReportIndex(event, allItems, deepReports);
          const stars = computeSignalStars(
            event,
            index + 1,
            corrob,
            primarySrc?.source_tier === "official",
            Boolean(deepIdx)
          );
          const starHTML = renderStarRating(stars);
          const jumpBtn = deepIdx
            ? `<button type="button" class="signal-deep-jump" data-jump-deep="deep-report-${{deepIdx}}">看深度拆解 →</button>`
            : "";
          const leadCls = index === 0 ? " is-lead" : "";
          return `<article class="signal-card ${{tagClasses[tag]}}${{leadCls}}" data-signal-tag="${{esc(tag)}}"><div class="signal-card-head"><div class="signal-head-left"><span class="signal-index">${{String(index + 1).padStart(2, "0")}}</span>${{domainHTML}}${{srcMetaHTML}}</div><div class="signal-head-right">${{starHTML}}<span class="signal-tag">${{esc(tag)}}</span></div></div><h3>${{esc(event.event_title)}}</h3><div class="signal-fields">${{fieldHTML}}</div><div class="signal-card-foot"><details class="signal-detail"><summary>拆解、观察与盲区</summary><div class="signal-detail-body">${{extraRows}}${{extraSourcesHTML}}</div></details><div class="signal-actions">${{primaryLinkHTML}}${{jumpBtn}}</div></div></article>`;
        }}).join("");
        if (!cards) return "";
        return `<section class="signal-section" aria-label="今日 Top 5 信号">${{filterBar}}<div class="signal-grid">${{cards}}</div></section>`;
      }};

      const wrapAdvanced = (title, body) => body
        ? `<details class="advanced-section"><summary>${{esc(title)}}</summary><div class="advanced-body">${{body}}</div></details>`
        : "";

      const splitDeepVerdict = (text) => {{
        const clean = String(text || "").replace(/\\s+/g, " ").trim();
        if (!clean) return {{ lead: "", reasons: [] }};
        const m = clean.match(/^(.+?[。！？!?])(.*)$/);
        if (!m) return {{ lead: clean, reasons: [] }};
        const lead = m[1].trim();
        let rest = m[2].trim().replace(/^(?:理由|原因|依据|核心理由)\\s*[:：]\\s*/, "");
        if (!rest) return {{ lead, reasons: [] }};
        let rawParts;
        if (/[；;]/.test(rest)) {{
          rawParts = rest.split(/[；;]+/);
        }} else if (/(?:一是|二是|三是|第一[，,、：:]|第二[，,、：:]|第三[，,、：:])/.test(rest)) {{
          rawParts = rest.split(/(?=(?:[一二三四五]是|第[一二三四五][，,、：:]))/);
        }} else {{
          rawParts = rest.match(/.+?(?:[。！？!?]|$)/g) || [];
        }}
        const leadBare = lead.replace(/[。！？!?]+$/, "");
        const reasons = [];
        for (const part of rawParts) {{
          const item = part.trim()
            .replace(/^(?:(?:理由|原因)\\s*[:：]\\s*)?(?:[一二三四五]是|第[一二三四五][，,、：:]?|[1-9][.、）)])\\s*/, "")
            .replace(/^[\\s；;。]+|[\\s；;。]+$/g, "");
          if (item && item !== leadBare) reasons.push(item);
          if (reasons.length >= 4) break;
        }}
        return {{ lead, reasons }};
      }};

      const renderDeepVerdict = (value) => {{
        if (isPlaceholderValue(value)) return "";
        const {{ lead, reasons }} = splitDeepVerdict(value);
        if (!lead) return "";
        const reasonsHTML = reasons.length
          ? `<ul class="deep-verdict-reasons">${{reasons.map((r) => `<li>${{esc(r)}}</li>`).join("")}}</ul>`
          : "";
        return `<div class="deep-verdict"><span class="deep-verdict-label">核心判断</span><p class="deep-verdict-lead">${{esc(lead)}}</p>${{reasonsHTML}}</div>`;
      }};

      const renderPolicyBreakdown = (bd) => {{
        if (!bd || typeof bd !== "object" || Array.isArray(bd)) return "";
        const rows = [
          ["政策动作", "policy_action"],
          ["真实意图", "real_intent"],
          ["规则变化", "rule_change"],
          ["落地卡点", "execution_timeline"],
          ["切身影响", "who_affected"]
        ]
          .filter(([, key]) => !isPlaceholderValue(bd[key]))
          .map(([label, key]) => `<div class="policy-bd-row"><b>${{label}}</b><span>${{deepNestedDisplay(bd[key])}}</span></div>`)
          .join("");
        return rows ? `<div class="policy-breakdown"><span class="policy-bd-title">政策要点速拆</span>${{rows}}</div>` : "";
      }};

      function renderDeepReports(data) {{
        const reports = visibleDeepReports(data.deep_reports);
        if (!reports.length) return "";
        const genCount = reports.filter((r) => r && r.deep_track !== "policy").length;
        const polCount = reports.filter((r) => r && r.deep_track === "policy").length;
        const filterBar = (genCount > 0 && polCount > 0)
          ? `<div class="deep-filter-bar"><div class="deep-filters" role="group" aria-label="按深度类型筛选"><button type="button" class="signal-filter-btn is-active" data-deep-filter="all" aria-pressed="true">全部 ${{reports.length}}</button><button type="button" class="signal-filter-btn" data-deep-filter="general" aria-pressed="false">综合深度 ${{genCount}}</button><button type="button" class="signal-filter-btn is-policy" data-deep-filter="policy" aria-pressed="false">政策专解 ${{polCount}}</button></div></div>`
          : "";
        let genIdx = 0;
        let polIdx = 0;
        const cards = reports.map((report, index) => {{
          const isPolicyTrack = report.deep_track === "policy";
          const track = isPolicyTrack ? "policy" : "general";
          const scope = String(report.policy_scope || "");
          if (report.status === "failed") {{
            return `<details class="deep-report" data-deep-track="${{track}}"><summary><span>${{String(index + 1).padStart(2, "0")}} · ${{esc(report.title || "重点新闻")}}</span><span class="node-chevron">⌄</span></summary><div class="deep-report-body"><p class="deep-failure">本期深度分析生成失败，${{esc(report.error || "原因未知")}}</p></div></details>`;
          }}
          const primaryUrl = String(report.source_url || "");
          const sourceMap = Object.fromEntries(
            (report.source_evidence || [])
              .filter((ref) => ref && ref.source_url && ref.source_name)
              .map((ref) => [normUrl(ref.source_url), String(ref.source_name).trim()])
          );
          const parts = [];
          const verdictHTML = renderDeepVerdict(report.independent_judgment);
          if (verdictHTML) parts.push(verdictHTML);

          const thinkingHTML = renderThinkingPair(
            report.first_principles,
            report.feynman_explanation
          );
          if (thinkingHTML) parts.push(thinkingHTML);

          const policyBdHTML = renderPolicyBreakdown(report.policy_breakdown);
          if (policyBdHTML) parts.push(policyBdHTML);

          const insightRows = [
            ["逻辑", "core_logic", "is-logic"],
            ["预期差", "expectation_gap", "is-gap"],
            ["影响", "business_value", "is-impact"]
          ]
            .filter(([, key]) => !isPlaceholderValue(report[key]))
            .map(([label, key, cls]) => `<div class="deep-insight-row ${{cls}}"><span>${{label}}</span><p>${{deepNestedDisplay(report[key])}}</p></div>`)
            .join("");
          if (insightRows) parts.push(`<div class="deep-insights">${{insightRows}}</div>`);

          const twoCol = [];
          if (!isPlaceholderValue(report.risks)) {{
            twoCol.push(`<div class="deep-box is-risk"><h4>核心风险</h4>${{renderDeepList(report.risks)}}</div>`);
          }}
          if (!isPlaceholderValue(report.watch_metrics)) {{
            twoCol.push(`<div class="deep-box is-watch"><h4>后续观察</h4>${{renderDeepList(report.watch_metrics)}}</div>`);
          }}
          if (twoCol.length) parts.push(`<div class="deep-two-col">${{twoCol.join("")}}</div>`);

          if (!isPlaceholderValue(report.trends)) {{
            parts.push(`<section><h4>趋势推演</h4><div>${{renderDeepField("trends", report.trends, primaryUrl, sourceMap)}}</div></section>`);
          }}

          const moreSections = [];
          let moreCount = 0;
          const contextRows = [
            ["事件脉络", "event_explanation"],
            ["背景前提", "background"]
          ]
            .filter(([, key]) => !isPlaceholderValue(report[key]))
            .map(([label, key]) => `<p><b>${{label}}</b>${{deepNestedDisplay(report[key])}}</p>`)
            .join("");
          if (contextRows) {{
            moreCount += 1;
            moreSections.push(`<section><h4>事件背景</h4><div class="deep-context-box">${{contextRows}}</div></section>`);
          }}
          [
            ["分维度拆解", "analysis_sections"],
            ["产业链影响", "industry_chain"],
            ["受益方与承压方", "winners_losers"]
          ].forEach(([label, key]) => {{
            const val = report[key];
            if (!isPlaceholderValue(val)) {{
              if (Array.isArray(val)) {{
                const nonFiller = key === "analysis_sections"
                  ? val.filter((s) => s && typeof s === "object" && !isPlaceholderValue(s.content) && !isFillerAnalysisSection(s))
                  : [];
                moreCount += nonFiller.length || val.length;
              }} else {{
                moreCount += 1;
              }}
              moreSections.push(`<section><h4>${{label}}</h4><div>${{renderDeepField(key, val, primaryUrl, sourceMap)}}</div></section>`);
            }}
          }});
          if (moreSections.length) {{
            const moreSuffix = moreCount ? `（${{moreCount}} 节）` : "";
            parts.push(`<details class="deep-more"><summary>展开详细拆解与事件背景${{moreSuffix}}</summary><div class="deep-more-body">${{moreSections.join("")}}</div></details>`);
          }}

          const auditSections = [];
          let auditCount = 0;
          [
            ["可信度与证据", "claim_evidence"],
            ["相反证据", "counter_evidence"],
            ["涉及主体与业务核实", "enterprise_roles"]
          ].forEach(([label, key]) => {{
            const val = report[key];
            if (!isPlaceholderValue(val)) {{
              if (Array.isArray(val)) auditCount += val.length;
              auditSections.push(`<section><h4>${{label}}</h4><div>${{renderDeepField(key, val, primaryUrl, sourceMap)}}</div></section>`);
            }}
          }});
          if (auditSections.length) {{
            const countSuffix = auditCount ? `（共 ${{auditCount}} 项）` : "";
            parts.push(`<details class="deep-audit"><summary>证据溯源、反证与主体核实${{countSuffix}}</summary><div class="deep-audit-body">${{auditSections.join("")}}</div></details>`);
          }}

          const source = primaryUrl
            ? `<div class="deep-foot"><a class="src-link" href="${{esc(primaryUrl)}}" target="_blank" rel="noopener noreferrer">查看${{esc(report.source_name || "原文")}}原文 ↗</a></div>`
            : "";
          const quickTake = deepQuickTake(report);
          let kickerLabel = "";
          let typeBadge = "";
          if (isPolicyTrack) {{
            polIdx += 1;
            kickerLabel = `政策 ${{String(polIdx).padStart(2, "0")}}`;
            const scopeText = scope === "domestic" ? "国内政策" : (scope === "global" ? "海外政策" : "政策专解");
            const scopeCls = scope === "domestic" ? "is-domestic" : "is-global";
            typeBadge = `<span class="deep-scope-pill ${{scopeCls}}">${{scopeText}}</span>`;
          }} else {{
            genIdx += 1;
            kickerLabel = `深度 ${{String(genIdx).padStart(2, "0")}}`;
            typeBadge = report.news_type_label ? `<span class="deep-type-pill">${{esc(report.news_type_label)}}</span>` : "";
          }}
          const deepStarHTML = renderStarRating((index === 0 || isPolicyTrack || report.verification_status === "multi_source") ? 5 : 4);
          const policyCls = isPolicyTrack ? " is-policy" : "";
          return `<details class="deep-report${{policyCls}}" id="deep-report-${{index + 1}}" data-deep-track="${{track}}" data-policy-scope="${{esc(scope)}}"><summary><span class="deep-summary-main"><span class="deep-summary-kicker"><span>${{kickerLabel}}</span>${{typeBadge}}${{deepStarHTML}}</span><span class="deep-summary-title">${{esc(report.title || "重点新闻")}}</span>${{quickTake ? `<span class="deep-quick-take">${{esc(quickTake)}}</span>` : ""}}</span><span class="node-chevron">⌄</span></summary><div class="deep-report-body">${{parts.join("")}}${{source}}</div></details>`;
        }}).join("");
        return `<section class="deep-section" aria-label="重点深度分析">${{filterBar}}${{cards}}</section>`;
      }}

      function renderDateSwitcher(data) {{
        const serverDates = (data.history_index?.dates || [])
          .map((entry) => String(entry?.date || "").trim())
          .filter(Boolean);
        const serverDateSet = new Set(serverDates);
        const localArchive = loadLocalHistory();
        const localDates = Object.keys(localArchive);
        const allDates = [...new Set([
          ...serverDates,
          ...localDates,
          ...(data.date ? [String(data.date).trim()] : [])
        ])].filter(Boolean).sort().reverse();
        const mount = document.getElementById("dateSwitcherMount");
        if (!mount || !allDates.length) return;
        const optionsHTML = allDates.map((date) => {{
          const safeDate = esc(date);
          const val = serverDateSet.has(date) ? `url:${{HISTORY_PREFIX}}${{safeDate}}.html` : `local:${{safeDate}}`;
          const selected = date === data.date ? " selected" : "";
          return `<option value="${{esc(val)}}"${{selected}}>${{safeDate}}</option>`;
        }}).join("");
        const backHTML = HOME_HREF
          ? `<a class="history-back-link" href="${{HOME_HREF}}">今日</a>`
          : "";
        mount.innerHTML = `<select class="history-select" data-history-select aria-label="切换历史简报日期（共 ${{allDates.length}} 期）">${{optionsHTML}}</select>${{backHTML}}`;
      }}

      const shortDateLabel = (d) => (String(d || "").length === 10 && String(d)[4] === "-") ? String(d).slice(5) : String(d || "");

      function renderPeriodDigests(data) {{
        const periods = (data.period_digests?.periods || []).filter((p) => p && Number(p.days_count || 0) > 0);
        if (!periods.length) return "";
        const btns = periods.map((p, idx) => {{
          const active = idx === 0;
          return `<button type="button" class="period-btn${{active ? " is-active" : ""}}" data-period-btn="${{esc(p.key)}}" aria-pressed="${{active}}"><strong>${{esc(p.label)}}</strong><span>${{esc(p.range_label || "")}}</span></button>`;
        }}).join("");

        const panels = periods.map((p, idx) => {{
          const active = idx === 0;
          const covHTML = p.coverage_note ? `<p class="period-coverage-note">${{esc(p.coverage_note)}}</p>` : "";
          const ai = p.ai_review || {{}};
          const aiBlocks = [];
          if (!isPlaceholderValue(ai.macro_thesis)) {{
            aiBlocks.push(`<div class="period-thesis"><span class="period-thesis-label">周期主线总判</span><p>${{esc(ai.macro_thesis)}}</p></div>`);
          }}
          const tp = renderThinkingPair(ai.first_principles_shift, ai.feynman_summary);
          if (tp) aiBlocks.push(tp);
          const watch = (ai.watch_horizon || []).filter((w) => !isPlaceholderValue(w));
          if (watch.length) {{
            aiBlocks.push(`<div class="period-watch"><h4>下一周期拐点观察</h4><ul class="analysis-list">${{watch.map((w) => `<li>${{esc(w)}}</li>`).join("")}}</ul></div>`);
          }}
          const bars = (p.domain_distribution || []).slice(0, 4).map((d) => {{
            const pct = Math.min(100, Math.max(4, Number(d.pct || 0)));
            return `<div class="period-bar-row"><span>${{esc(d.name)}}</span><div class="period-bar-track"><div class="period-bar-fill" style="width:${{pct}}%"></div></div><em>${{Number(d.pct || 0)}}%</em></div>`;
          }}).join("");
          const heroHTML = `
            <section class="period-hero">
              <div class="period-hero-head">
                <h2>${{esc(p.label)}} · 宏观脉络</h2>
                <span class="period-range-pill">${{esc(p.start_date)}} ~ ${{esc(p.end_date)}} · ${{Number(p.days_count || 0)}} 期</span>
              </div>
              ${{covHTML}}
              <div class="period-stats">
                <div class="period-stat"><b>${{Number(p.total_news || 0)}}</b><span>归档快讯</span></div>
                <div class="period-stat"><b>${{Number(p.total_deep || 0)}}</b><span>深度拆解</span></div>
                <div class="period-stat"><b>${{Number(p.policy_count || 0)}}</b><span>政策与官方</span></div>
                <div class="period-stat"><b>${{Number(p.multi_source_count || 0)}}</b><span>多源证实</span></div>
              </div>
              ${{aiBlocks.join("")}}
              ${{bars ? `<div class="period-bars">${{bars}}</div>` : ""}}
            </section>`;

          const threads = (p.recurring_threads || []).slice(0, 3).map((t) => {{
            const traj = t.trajectory || [];
            const steps = traj.map((st) =>
              `<div class="period-traj-step"><a href="${{HISTORY_PREFIX}}${{esc(st.date)}}.html">${{esc(shortDateLabel(st.date))}}</a><span>${{esc(st.title)}}</span></div>`
            ).join("");
            const trajDrawer = traj.length >= 2
              ? `<details class="period-thread-more"><summary>演变轨迹（${{traj.length}} 个节点）</summary><div class="period-trajectory">${{steps}}</div></details>`
              : "";
            return `<article class="period-thread"><div class="period-thread-top"><strong>${{esc(t.theme)}}</strong><span class="period-thread-meta">跨 ${{Number(t.days_count || 0)}} 天 · ${{Number(t.item_count || 0)}} 条</span></div><div class="period-thread-latest"><a href="${{HISTORY_PREFIX}}${{esc(t.latest_date || "")}}.html">${{esc(shortDateLabel(t.latest_date || ""))}}</a><span>${{esc(t.latest_title || "")}}</span></div>${{trajDrawer}}</article>`;
          }}).join("");
          const threadsHTML = threads
            ? `<section class="period-block"><div class="period-block-head"><h3>核心发酵主线（Top 3）</h3><span>点击节点看跨日演变</span></div><div class="period-thread-list">${{threads}}</div></section>`
            : "";

          const msList = p.milestones || [];
          const ms = msList.map((m) => {{
            const tagCls = m.is_policy ? " is-policy" : "";
            return `<article class="period-ms-compact"><a class="period-ms-date" href="${{HISTORY_PREFIX}}${{esc(m.date)}}.html">${{esc(shortDateLabel(m.date))}}</a><span class="period-ms-tag${{tagCls}}">${{esc(m.tag)}}</span><span class="period-ms-title">${{esc(m.title)}}</span></article>`;
          }}).join("");
          const msHTML = ms
            ? `<details class="period-drawer"><summary><span>重大政策与实质落地大事记</span><small>精选 ${{msList.length}} 条</small></summary><div class="period-drawer-body"><div class="period-milestone-list">${{ms}}</div></div></details>`
            : "";

          const chainList = p.industry_chains || [];
          const totalChains = Math.max(chainList.length, Number(p.total_unique_chains || 0));
          const chainCountLabel = totalChains > chainList.length
            ? `近期 ${{chainList.length}} / 累计 ${{totalChains}} 条`
            : `共 ${{chainList.length}} 条`;
          const chains = chainList.map((c) =>
            `<article class="period-chain-row"><a href="${{HISTORY_PREFIX}}${{esc(c.date)}}.html">${{esc(shortDateLabel(c.date))}}</a><strong>${{esc(c.chain_name)}}</strong><span>${{esc(c.tag || "#商业规律")}}</span></article>`
          ).join("");
          const chainsHTML = chains
            ? `<details class="period-drawer"><summary><span>本周期产业链知识沉淀</span><small>${{chainCountLabel}}</small></summary><div class="period-drawer-body"><div class="period-chain-list">${{chains}}</div></div></details>`
            : "";

          return `<div class="period-panel" data-period-panel="${{esc(p.key)}}"${{active ? "" : " hidden"}}><div class="period-view">${{heroHTML}}${{threadsHTML}}${{msHTML}}${{chainsHTML}}</div></div>`;
        }}).join("");

        return `<div class="period-hub" aria-label="宏观周期复盘"><div class="period-switcher" role="group" aria-label="切换周期视角">${{btns}}</div>${{panels}}</div>`;
      }}

      function renderFollowupsOnly(data) {{
        const followups = data.history_followups || [];
        return followups.length ? `
          <section class="history-section"><h2>今日判断复盘</h2>
          ${{followups.map((item) => {{
            const label = {{hit: "判断命中", miss: "判断偏差", unclear: "证据不足"}}[item.result] || "证据不足";
            return `<article class="history-followup"><strong>${{label}}</strong><p><b>此前判断</b>${{displayValue(item.prior_claim || "")}}</p><p><b>新增事实</b>${{displayValue(item.new_fact || "")}}</p><p><b>复盘说明</b>${{displayValue(item.explanation || "")}}</p></article>`;
          }}).join("")}}</section>` : "";
      }}

      function activateTab(tabName) {{
        const buttons = [...document.querySelectorAll("[data-tab-btn]")];
        const panels = [...document.querySelectorAll("[data-tab-panel]")];
        buttons.forEach((btn) => {{
          const active = btn.dataset.tabBtn === tabName;
          btn.classList.toggle("is-active", active);
          btn.setAttribute("aria-selected", String(active));
        }});
        panels.forEach((panel) => {{
          panel.hidden = panel.dataset.tabPanel !== tabName;
        }});
        window.scrollTo({{ top: 0, behavior: "auto" }});
        if (typeof syncScrollUI === "function") setTimeout(syncScrollUI, 50);
      }}

      function renderBrief(data) {{
        currentData = data;
        if (!IS_HISTORY_PAGE) {{
          saveCachedBrief(data);
        }}
        archiveBrief(data);
        hideLoadError();
        loadReadSet(data.date);
        const sections = data.sections || [];
        const total = sections.reduce((sum, s) => sum + (s.items || []).length, 0);

        document.title = `${{data.date}} · 洞见`;
        document.getElementById("liveStatus").innerHTML =
          `<span class="live-dot"></span>更新于 ${{esc(data.updated_at || "--:--")}}`;
        const allItems = sections.flatMap((s) => s.items || []);
        const focusItems = data.focus_items?.length ? data.focus_items : allItems.slice(0, 5);
        const sigCount = data.top_events?.length || focusItems.length;
        const deepCount = visibleDeepReports(data.deep_reports).length;
        document.getElementById("metaCount").textContent =
          `${{sigCount}} 信号 · ${{deepCount}} 深度 · ${{total}} 快讯`;
        const tabSigEl = document.getElementById("tabCountSignals");
        if (tabSigEl) tabSigEl.textContent = String(sigCount);
        const tabDeepEl = document.getElementById("tabCountDeep");
        if (tabDeepEl) tabDeepEl.textContent = String(deepCount);
        document.getElementById("fullCount").textContent = String(total);
        document.getElementById("signalMount").innerHTML = renderTopEvents(data);
        const chainHTML = renderUnifiedIndustryChain(data.industry_chain);
        document.getElementById("industryMount").innerHTML = chainHTML;
        const chainTabBtn = document.querySelector('[data-tab-btn="chain"]');
        if (chainTabBtn) chainTabBtn.hidden = !chainHTML.trim();
        const periodHTML = renderPeriodDigests(data);
        const periodMount = document.getElementById("periodMount");
        if (periodMount) periodMount.innerHTML = periodHTML;
        const periodTabBtn = document.querySelector('[data-tab-btn="macro"]');
        if (periodTabBtn) periodTabBtn.hidden = !periodHTML.trim();
        document.getElementById("deepReportsMount").innerHTML = renderDeepReports(data);
        document.getElementById("historyFollowupsMount").innerHTML = renderFollowupsOnly(data);
        renderDateSwitcher(data);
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

        const isMultiItem = (it) =>
          it.verification_status === "multi_source" || Number(it.corroboration_count || 0) >= 2 || (it.source_evidence || []).length >= 2;
        const isPolicyItem = (it) =>
          it.news_type === "policy" || it.category_id === "politics_policy" || it.source_tier === "official" || !isPlaceholderValue(it.policy_note);
        const multiTotal = allItems.filter(isMultiItem).length;
        const policyTotal = allItems.filter(isPolicyItem).length;

        const nonEmptySecBtns = sections
          .filter((s) => (s.items || []).length > 0)
          .map((s) => `<button type="button" class="category-filter" data-category-filter="${{esc(s.id)}}" aria-pressed="false">${{esc(SHORT_CATEGORY_LABELS[s.id] || s.name)}} ${{(s.items || []).length}}</button>`)
          .join("");
        const smartBtns = [
          `<button type="button" class="category-filter active" data-category-filter="all" aria-pressed="true">全部 ${{total}}</button>`,
          multiTotal ? `<button type="button" class="category-filter is-smart-multi" data-category-filter="multi" aria-pressed="false">多源证实 ${{multiTotal}}</button>` : "",
          policyTotal ? `<button type="button" class="category-filter is-smart-policy" data-category-filter="policy" aria-pressed="false">政策与官方 ${{policyTotal}}</button>` : ""
        ].filter(Boolean).join("");
        document.getElementById("navMount").innerHTML =
          smartBtns + (nonEmptySecBtns ? `<span class="cat-nav-sep" aria-hidden="true"></span>${{nonEmptySecBtns}}` : "");

        document.getElementById("mainMount").innerHTML = sections.filter((s) => (s.items || []).length > 0).map((s) => `
          <section class="news-section" id="sec-${{esc(s.id)}}">
            <div class="sec-head">
              <h2>${{esc(s.name)}}</h2>
              <span class="sec-count">${{(s.items || []).length}} 条</span>
            </div>
            ${{(s.items || []).map((it, idx) => {{
              const isHigh = it.importance === "high";
              const isOfficial = it.source_tier === "official";
              const isMulti = isMultiItem(it);
              const isPolicy = isPolicyItem(it);
              const evCount = Math.max(Number(it.corroboration_count || 0), (it.source_evidence || []).length, 1);
              let credBadge = `<span class="cred-badge">${{it.source_tier === "mainstream" ? "权威源" : "单源"}}</span>`;
              if (isOfficial) {{
                credBadge = `<span class="cred-badge is-official">官方发布</span>`;
              }} else if (isMulti) {{
                credBadge = `<span class="cred-badge is-multi">多源证实 · ${{evCount}}源</span>`;
              }} else if (it.verification_status === "needs_cross_check") {{
                credBadge = `<span class="cred-badge is-check">单源待核实</span>`;
              }}

              const hasPolicyNote = !isPlaceholderValue(it.policy_note);
              const hasImpact = it.impact && !isPlaceholderValue(it.impact);
              let policyStrip = "";
              let showStandardImpact = hasImpact;
              if (hasPolicyNote) {{
                policyStrip = `<div class="news-policy-strip"><b>政策解读</b><span>${{esc(it.policy_note)}}</span></div>`;
              }} else if (isPolicy && hasImpact) {{
                policyStrip = `<div class="news-policy-strip"><b>政策影响</b><span>${{esc(it.impact)}}</span></div>`;
                showStandardImpact = false;
              }}
              const crossStrip = !isPlaceholderValue(it.cross_check_note)
                ? `<div class="news-cross-strip"><b>口径提示</b><span>${{esc(it.cross_check_note)}}</span></div>`
                : "";

              const directLinks = [];
              const seenDirect = new Set();
              const addDirect = (name, url) => {{
                const norm = normUrl(url);
                if (!norm || seenDirect.has(norm) || directLinks.length >= 3) return;
                seenDirect.add(norm);
                directLinks.push(`<a href="${{esc(url)}}" data-mark-read="${{esc(it.id)}}" rel="noopener noreferrer" target="_blank">${{esc(name || "原文")}} ↗</a>`);
              }};
              addDirect(it.source_name, it.url || it.source_url || "");
              (it.source_evidence || []).forEach((ref) => {{
                if (ref && ref.source_url) addDirect(ref.source_name || "互证源", ref.source_url);
              }});

              const newsStarHTML = renderStarRating(computeNewsStars(it));
              return `
                <article class="news-card ${{isOfficial ? "is-official" : (isHigh ? "is-high" : "")}}" id="${{esc(it.id)}}" data-id="${{esc(it.id)}}" data-is-multi="${{isMulti}}" data-is-policy="${{isPolicy}}">
                  <div class="card-head">
                    <span class="idx">${{String(idx + 1).padStart(2, "0")}}</span>
                    <h3>${{esc(it.title)}}${{isHigh ? '<span class="badge-high">焦点</span>' : ""}}</h3>
                    <button type="button" class="read-btn" data-toggle-read="${{esc(it.id)}}">未读</button>
                  </div>
                  <div class="news-meta">
                    ${{newsStarHTML}}
                    ${{credBadge}}
                    <span>${{esc(it.source_name || "原文")}}</span>
                    <span>·</span>
                    <span>${{esc(it.published_at_label || it.published_at || "发布时间未知")}}</span>
                  </div>
                  <p class="summary">${{esc(it.summary)}}</p>
                  ${{policyStrip}}
                  ${{crossStrip}}
                  ${{showStandardImpact ? `<p class="impact"><strong>为什么值得看：</strong>${{esc(it.impact)}}</p>` : ""}}
                  <div class="card-foot-bar">
                    <details class="card-meta-more">
                      <summary>核验、数字与背景</summary>
                      <div class="card-meta-more-body">
                        ${{renderKeyFacts(it)}}
                        <div class="source-proofs"><span>${{esc(SOURCE_TYPE_LABELS[it.source_type] || SOURCE_TYPE_LABELS.unknown)}}</span><span>${{esc(sourceProofLabel(it))}}</span></div>
                        ${{sourceEvidenceLinks(it)}}
                        ${{it.background ? `<p class="news-background"><b>背景</b> ${{esc(it.background)}}</p>` : ""}}
                        ${{it.scores ? `<div class="score-grid">${{Object.entries(SCORE_LABELS).map(([key, label]) => `<span>${{label}} <b>${{Number(it.scores[key] || 0)}}/10</b></span>`).join("")}}</div>` : ""}}
                        ${{it.score_rationale ? `<p class="score-rationale"><b>评分依据</b> ${{esc(it.score_rationale)}}</p>` : ""}}
                      </div>
                    </details>
                    <div class="card-direct-links">${{directLinks.join("")}}</div>
                  </div>
                </article>`;
            }}).join("")}}
          </section>
        `).join("");

        syncReadUI();
      }}

      function buildPlainText(data) {{
        const lines = [`# ${{data.date}} · 洞见（更新于 ${{data.updated_at}}）`, ""];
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
          if (manual) setTimeout(() => (refreshBtn.textContent = "刷新"), 1600);
        }}
      }}

      document.addEventListener("click", (e) => {{
        const tabBtn = e.target.closest("[data-tab-btn]");
        if (tabBtn) {{
          activateTab(tabBtn.dataset.tabBtn);
          return;
        }}
        const deepFilterBtn = e.target.closest("[data-deep-filter]");
        if (deepFilterBtn) {{
          const selected = deepFilterBtn.dataset.deepFilter;
          document.querySelectorAll("[data-deep-filter]").forEach((btn) => {{
            const active = btn === deepFilterBtn;
            btn.classList.toggle("is-active", active);
            btn.setAttribute("aria-pressed", String(active));
          }});
          document.querySelectorAll(".deep-report[data-deep-track]").forEach((card) => {{
            card.hidden = selected !== "all" && card.dataset.deepTrack !== selected;
          }});
          if (typeof syncScrollUI === "function") setTimeout(syncScrollUI, 50);
          return;
        }}
        const signalFilterBtn = e.target.closest("[data-signal-filter]");
        if (signalFilterBtn) {{
          const selected = signalFilterBtn.dataset.signalFilter;
          document.querySelectorAll("[data-signal-filter]").forEach((btn) => {{
            const active = btn === signalFilterBtn;
            btn.classList.toggle("is-active", active);
            btn.setAttribute("aria-pressed", String(active));
          }});
          document.querySelectorAll(".signal-card[data-signal-tag]").forEach((card) => {{
            card.hidden = selected !== "all" && card.dataset.signalTag !== selected;
          }});
          if (typeof syncScrollUI === "function") setTimeout(syncScrollUI, 50);
          return;
        }}
        const periodBtn = e.target.closest("[data-period-btn]");
        if (periodBtn) {{
          const targetKey = periodBtn.dataset.periodBtn;
          document.querySelectorAll("[data-period-btn]").forEach((btn) => {{
            const active = btn === periodBtn;
            btn.classList.toggle("is-active", active);
            btn.setAttribute("aria-pressed", String(active));
          }});
          document.querySelectorAll("[data-period-panel]").forEach((panel) => {{
            panel.hidden = panel.dataset.periodPanel !== targetKey;
          }});
          if (typeof syncScrollUI === "function") setTimeout(syncScrollUI, 50);
          return;
        }}
        const categoryButton = e.target.closest("[data-category-filter]");
        if (categoryButton) {{
          const selected = categoryButton.dataset.categoryFilter;
          document.querySelectorAll("[data-category-filter]").forEach((button) => {{
            const active = button === categoryButton;
            button.classList.toggle("active", active);
            button.setAttribute("aria-pressed", String(active));
          }});
          document.querySelectorAll(".news-section").forEach((section) => {{
            const cards = [...section.querySelectorAll(".news-card")];
            if (selected === "multi" || selected === "policy") {{
              const attr = selected === "multi" ? "isMulti" : "isPolicy";
              let visibleCount = 0;
              cards.forEach((card) => {{
                const show = card.dataset[attr] === "true";
                card.hidden = !show;
                if (show) visibleCount += 1;
              }});
              section.hidden = visibleCount === 0;
            }} else {{
              cards.forEach((card) => {{ card.hidden = false; }});
              section.hidden = selected !== "all" && section.id !== `sec-${{selected}}`;
            }}
          }});
          if (typeof syncScrollUI === "function") setTimeout(syncScrollUI, 50);
          return;
        }}
        const historyButton = e.target.closest("[data-history-date]");
        if (historyButton) {{
          const archived = loadLocalHistory()[historyButton.dataset.historyDate];
          if (archived) renderArchivedBrief(archived);
          return;
        }}
        const jumpBtn = e.target.closest("[data-jump-deep]");
        if (jumpBtn) {{
          const allDeepBtn = document.querySelector('[data-deep-filter="all"]');
          if (allDeepBtn && !allDeepBtn.classList.contains("is-active")) {{
            allDeepBtn.click();
          }}
          activateTab("deep");
          const target = document.getElementById(jumpBtn.dataset.jumpDeep);
          if (target) {{
            target.open = true;
            setTimeout(() => {{
              target.scrollIntoView({{ behavior: "smooth", block: "start" }});
              target.classList.add("is-highlighted");
              setTimeout(() => target.classList.remove("is-highlighted"), 1600);
            }}, 40);
          }}
          return;
        }}
        const chainNodeBtn = e.target.closest("[data-chain-node]");
        if (chainNodeBtn) {{
          const target = document.getElementById(chainNodeBtn.dataset.chainNode);
          if (target) {{
            target.open = true;
            target.scrollIntoView({{ behavior: "smooth", block: "nearest" }});
          }}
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

      document.addEventListener("toggle", (e) => {{
        const detail = e.target;
        if (!detail || !detail.classList || !detail.open) return;
        if (detail.classList.contains("deep-report")) {{
          document.querySelectorAll("details.deep-report[open]").forEach((other) => {{
            if (other !== detail) other.open = false;
          }});
        }} else if (detail.classList.contains("chain-node")) {{
          document.querySelectorAll("details.chain-node[open]").forEach((other) => {{
            if (other !== detail) other.open = false;
          }});
        }} else {{
          return;
        }}
        if (typeof syncScrollUI === "function") setTimeout(syncScrollUI, 50);
      }}, true);

      document.addEventListener("change", (e) => {{
        const select = e.target.closest("[data-history-select]");
        if (!select) return;
        const val = String(select.value || "");
        if (val.startsWith("url:")) {{
          location.href = val.slice(4);
        }} else if (val.startsWith("local:")) {{
          const archived = loadLocalHistory()[val.slice(6)];
          if (archived) renderArchivedBrief(archived);
        }} else if (val) {{
          location.href = val;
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

      const fontBtn = document.getElementById("fontBtn");
      const applyFontSize = (mode) => {{
        const isLarge = mode === "large";
        if (isLarge) root.setAttribute("data-font", "large");
        else root.removeAttribute("data-font");
        if (fontBtn) {{
          fontBtn.setAttribute("aria-pressed", String(isLarge));
          fontBtn.textContent = isLarge ? "A-" : "A+";
        }}
      }};
      applyFontSize(localStorage.getItem("brief_font") || "normal");
      if (fontBtn) {{
        fontBtn.addEventListener("click", () => {{
          const next = root.getAttribute("data-font") === "large" ? "normal" : "large";
          applyFontSize(next);
          localStorage.setItem("brief_font", next);
        }});
      }}

      const progressBar = document.getElementById("readProgressBar");
      const syncScrollUI = () => {{
        const doc = document.documentElement;
        const maxScroll = Math.max(1, doc.scrollHeight - window.innerHeight);
        if (progressBar) {{
          const pct = Math.min(100, Math.max(0, (window.scrollY / maxScroll) * 100));
          progressBar.style.width = `${{pct.toFixed(1)}}%`;
        }}
      }};
      window.addEventListener("scroll", syncScrollUI, {{ passive: true }});
      window.addEventListener("resize", syncScrollUI, {{ passive: true }});
      setTimeout(syncScrollUI, 120);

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
          navigator.serviceWorker.register(SW_URL).catch(() => {{}});
        }});
      }}

      const cachedData = IS_HISTORY_PAGE ? null : loadCachedBrief();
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
      if (!IS_HISTORY_PAGE) {{
        checkUpdate("background");
      }}
    }})();
  </script>
</body>
</html>"""


def write_history_pages(
    history_dir: Path,
    output_dir: Path,
    *,
    shared_period_digests: dict | None = None,
) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    index_path = history_dir / "index.json"
    index = {"dates": []}
    if index_path.exists():
        index = json.loads(index_path.read_text(encoding="utf-8"))
    for path in history_dir.glob("*.json"):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", path.stem):
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        data["history_index"] = index
        if shared_period_digests:
            data["period_digests"] = shared_period_digests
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
        "trigger_explanation": "围绕算力需求扩张与供给瓶颈，拆解钱流向产业链哪一环。",
        "learning_focus": "算力供不应求时，上游芯片与设备最先拿到确定利润。",
        "first_principles": {
            "core_essence": "大模型训练本质是把电力与先进制程算力转化为智能能力，谁卡住算力供给谁拿走超额利润。",
            "hard_constraint": "先进制程光刻设备与高带宽内存产能扩张周期长，短期无法快速翻倍。"
        },
        "feynman_explanation": "就像淘金热里大家都在抢着挖金子，不管最后哪家淘到金，都要先买铁锹和铲子；能造顶级铲子的厂商极少，所以卖铲子的人最稳先赚钱。所以真正要看的是上游出货量和订单兑现。",
        "self_test_question": "如果AI大模型公司大举扩建算力集群，利润最先落在上游芯片还是下游应用？为什么？",
        "self_test_answer": "最先落在上游芯片与设备商，因为模型公司还没靠应用收回成本前，就必须先付钱买算力硬件。",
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


def find_latest_history_file(history_dir: Path) -> Path:
    candidates = sorted(
        (
            path
            for path in history_dir.glob("*.json")
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", path.stem)
        ),
        key=lambda path: path.stem,
        reverse=True,
    )
    if not candidates:
        raise FileNotFoundError(f"No archived brief JSON found in {history_dir}")
    return candidates[0]


def main():
    parser = argparse.ArgumentParser(description="清洗简报 JSON 并生成支持实时热更新的静态页")
    parser.add_argument("-i", "--input", help="输入的 JSON 文件路径（不传则使用内置示例）")
    parser.add_argument(
        "--from-latest-history",
        action="store_true",
        help="直接读取 history 目录最新一期 JSON 重渲染页面，不重新抓取或调用大模型",
    )
    parser.add_argument("-o", "--output", default="index.html", help="输出的 HTML 文件路径")
    parser.add_argument("--json-out", default="latest.json", help="供前端实时拉取的 JSON 路径")
    parser.add_argument("--history-dir", default="history", help="历史 JSON 文件目录")
    parser.add_argument("--history-out", default="", help="历史网页输出目录")
    parser.add_argument("--verify-https", action="store_true", help="联网探活验证 http 升级 https")
    args = parser.parse_args()

    history_dir = Path(args.history_dir)
    preserve_timestamps = False
    if args.input:
        raw_data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    elif args.from_latest_history:
        latest_history = find_latest_history_file(history_dir)
        raw_data = json.loads(latest_history.read_text(encoding="utf-8"))
        preserve_timestamps = True
    else:
        raw_data = SAMPLE_DATA
    cleaned, warnings = clean_and_validate(
        raw_data,
        verify_https=args.verify_https,
        preserve_timestamps=preserve_timestamps,
    )
    period_digests = None
    if history_dir.exists():
        index_path = history_dir / "index.json"
        if index_path.exists():
            cleaned["history_index"] = json.loads(
                index_path.read_text(encoding="utf-8")
            )
        period_digests = period_digest.build_period_digests(
            history_dir,
            anchor_date=str(cleaned.get("date", "")),
            current_brief=cleaned,
        )
        cleaned["period_digests"] = period_digests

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
        write_history_pages(
            history_dir,
            history_output,
            shared_period_digests=period_digests,
        )

    print(f"[{cleaned['updated_at']}] 已生成 {args.output} & {args.json_out}")
    for w in warnings:
        print("  ", w)


if __name__ == "__main__":
    main()
