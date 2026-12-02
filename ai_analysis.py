#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DeepSeek prompts and staged JSON analysis for the daily intelligence brief."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from content_schema import CATEGORIES, SCORE_FIELDS, validate_deep_report


def parse_json_response(content: str) -> dict:
    text = (content or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    return json.loads(text)


def call_deepseek_json(
    messages: list[dict],
    *,
    timeout: int = 180,
    retries: int = 2,
) -> dict:
    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("DEEPSEEK_API_KEY is not configured")
    base_url = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
    model = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")
    payload = {
        "model": model,
        "temperature": 0.15,
        "max_tokens": int(os.environ.get("DEEPSEEK_MAX_TOKENS", "16000")),
        "response_format": {"type": "json_object"},
        "messages": messages,
    }

    last_error = None
    for attempt in range(retries + 1):
        request = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
            return parse_json_response(
                result["choices"][0]["message"]["content"]
            )
        except Exception as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"DeepSeek request failed: {last_error}")


def build_news_prompt(item_count: int = 5) -> str:
    category_lines = "\n".join(
        f'{item["id"]} -> {item["name"]}' for item in CATEGORIES
    )
    return f"""# Role
你是一名严谨的新闻编辑和产业研究员。你只能使用用户提供的新闻素材，不得补造事实、数据、日期、订单、公司关系或链接。

# Canonical categories
{category_lines}

# Tasks
1. 从本次素材中筛选恰好 {item_count} 条不同事件。
2. 每条保留真实标题、来源名称、原始 URL 和发布时间；无发布时间时写“发布时间未知”。
3. summary 不超过 100 字，只写事实摘要。
4. 每条提供 background、key_facts、importance_analysis、impact_scope、outlook。
5. 关键事实必须来自素材。无法核实的内容放入 content_labels.unverified。
6. content_labels 必须区分 facts、inferences、forecasts、unverified。
7. 对每条新闻给出 0 至 10 分的五个评分和 score_rationale，明确说明这只是编辑判断。
8. 不得把所有新闻写成投资机会，不得提供荐股、买卖或收益预测。
9. 控制篇幅：background、importance_analysis、impact_scope、outlook 各不超过 140 字；
   key_facts 最多 3 项；content_labels 每类最多 2 项；score_rationale 不超过 120 字。
10. 每条提供 event_key，格式为主体+核心动作+对象，用来识别同一事件；
    媒体转述、人物反应和不同标题不得改变 event_key。
11. 不得在素材之外补充任何新闻。

# Output JSON
{{
  "date": "YYYY-MM-DD",
  "news_items": [
    {{
      "id": "category-01",
      "category_id": "canonical-id",
      "category_name": "canonical-name",
      "title": "标题",
      "source_name": "来源",
      "source_url": "素材 URL",
      "published_at": "ISO时间或发布时间未知",
      "event_key": "主体+核心动作+对象",
      "summary": "事实摘要",
      "background": "事件背景",
      "key_facts": [
        {{
          "text": "事实",
          "evidence_type": "fact",
          "source_url": "素材 URL"
        }}
      ],
      "importance_analysis": "重要性分析",
      "impact_scope": "影响范围",
      "outlook": "后续方向",
      "scores": {{
        "news_importance": 0,
        "reliability": 0,
        "long_term_impact": 0,
        "business_value": 0,
        "follow_up_value": 0
      }},
      "score_rationale": "评分依据",
      "content_labels": {{
        "facts": [],
        "inferences": [],
        "forecasts": [],
        "unverified": []
      }}
    }}
  ]
}}"""


def format_raw_news(raw_items) -> str:
    blocks = []
    for item in raw_items:
        blocks.append(
            "\n".join(
                (
                    f"ID候选: {getattr(item, 'category_id', '')}",
                    f"标题: {getattr(item, 'title', '')}",
                    f"来源: {getattr(item, 'source_name', '')}",
                    f"时间: {getattr(item, 'published_at', '发布时间未知')}",
                    f"链接: {getattr(item, 'source_url', '')}",
                    f"摘要: {getattr(item, 'summary', '')}",
                    f"公开正文节选: {getattr(item, 'content_text', '')[:4000]}",
                )
            )
        )
    return "\n\n".join(blocks)


def generate_structured_news(raw_items, today: str) -> dict:
    items = []
    seen_urls = set()
    batches = [
        list(raw_items[index:index + 8])
        for index in range(0, len(raw_items), 8)
    ]

    def analyze_batch(batch):
        return call_deepseek_json(
            [
                {"role": "system", "content": build_news_prompt(item_count=6)},
                {
                    "role": "user",
                    "content": (
                        f"日期 {today}\n\n仅根据以下素材生成 JSON，"
                        f"恰好返回 6 条新闻：\n\n{format_raw_news(batch)}"
                    ),
                },
            ]
        )

    with ThreadPoolExecutor(max_workers=min(3, len(batches))) as executor:
        batch_results = list(executor.map(analyze_batch, batches))

    for result in batch_results:
        for item in result.get("news_items", []):
            if not isinstance(item, dict):
                continue
            source_url = item.get("source_url") or item.get("url")
            if not source_url or source_url in seen_urls:
                continue
            seen_urls.add(source_url)
            items.append(item)
    return {
        "date": today,
        "news_items": deduplicate_structured_news(items)[:25],
    }


def _normalize_event_text(value: str) -> str:
    return re.sub(r"[\W_]+", "", value or "").lower()


def deduplicate_structured_news(items: list[dict]) -> list[dict]:
    def score(item):
        return sum(
            value
            for field in SCORE_FIELDS
            if isinstance((value := item.get("scores", {}).get(field)), int)
        )

    kept = []
    for item in sorted(items, key=score, reverse=True):
        event_key = _normalize_event_text(item.get("event_key", ""))
        duplicate = any(
            event_key
            and event_key == _normalize_event_text(existing.get("event_key", ""))
            for existing in kept
        )
        if not duplicate:
            kept.append(item)
    return kept


def derive_top_3(news_items: list[dict]) -> list[dict]:
    ranked = sorted(
        news_items,
        key=lambda item: sum(
            value
            for field in SCORE_FIELDS
            if isinstance((value := item.get("scores", {}).get(field)), int)
        ),
        reverse=True,
    )
    return [
        {
            "ref_id": item.get("id", ""),
            "headline": item.get("title", ""),
        }
        for item in ranked[:5]
        if item.get("id") and item.get("title")
    ]


def build_industry_chain_prompt(news_items: list[dict]) -> str:
    compact = json.dumps(
        [
            {
                "id": item.get("id", ""),
                "title": item.get("title", ""),
                "summary": item.get("summary", ""),
            }
            for item in news_items
        ],
        ensure_ascii=False,
    )
    return f"""# Role
你是严谨的产业研究员。只根据下面的当日新闻标题和事实摘要选择一条最适合讲清
上下游关系的产业链。不得补造百分比、订单、企业关系或来源。

# News
{compact}

# Output JSON
{{
  "industry_chain": {{
    "chain_name": "根据新闻主体精准命名",
    "macro_overview": {{
      "nature": "驱动力与阶段定性",
      "profit_pool": "超额利润集中在哪一环及原因",
      "key_kpi": "1至2个核心量化指标",
      "expectation_gap": "大众反应与底层逻辑的预期差"
    }},
    "core_nodes": [
      {{
        "stage": "上游",
        "node_title": "节点名称",
        "summary": "一句话定位",
        "business_model": "盈利模式与商业属性",
        "moat_and_power": "壁垒卡点与议价权",
        "representative_players": "1至2个确定主体",
        "news_catalyst": "【实质订单驱动】或【技术验证/远期催化】及具体因果"
      }},
      {{
        "stage": "中游",
        "node_title": "节点名称",
        "summary": "一句话定位",
        "business_model": "盈利模式与商业属性",
        "moat_and_power": "壁垒卡点与议价权",
        "representative_players": "1至2个确定主体",
        "news_catalyst": "【实质订单驱动】或【技术验证/远期催化】及具体因果"
      }},
      {{
        "stage": "下游",
        "node_title": "节点名称",
        "summary": "一句话定位",
        "business_model": "盈利模式与商业属性",
        "moat_and_power": "壁垒卡点与议价权",
        "representative_players": "1至2个确定主体",
        "news_catalyst": "【实质订单驱动】或【技术验证/远期催化】及具体因果"
      }}
    ],
    "cognitive_takeaway": {{
      "tag": "#商业规律",
      "insight": "可迁移到其他行业的底层规律"
    }}
  }}
}}

只能输出合法 JSON。"""


def generate_industry_chain(news_items: list[dict]) -> dict:
    try:
        result = call_deepseek_json(
            [
                {
                    "role": "system",
                    "content": build_industry_chain_prompt(news_items),
                },
                {"role": "user", "content": "生成产业链 JSON。"},
            ]
        )
        chain = result.get("industry_chain", {})
        if isinstance(chain, dict) and chain.get("chain_name"):
            return chain
    except Exception:
        pass
    return {}


def select_deep_news(news_items: list[dict], limit: int = 5) -> list[dict]:
    def total_score(item):
        scores = item.get("scores", {})
        return sum(
            scores.get(field, 0)
            for field in SCORE_FIELDS
            if isinstance(scores.get(field), int)
        )

    return sorted(news_items, key=total_score, reverse=True)[:limit]


def build_deep_report_prompt(news_item: dict, related_context: str = "") -> str:
    return f"""# Role
你是严谨的产业研究员。只使用当前新闻及其公开素材，禁止补造事实、百分比、订单、公司关系或来源。

# News
标题: {news_item.get("title", "")}
来源: {news_item.get("source_name", "")}
时间: {news_item.get("published_at", "发布时间未知")}
链接: {news_item.get("source_url", "")}
摘要: {news_item.get("summary", "")}
背景: {news_item.get("background", "")}
关键事实: {json.dumps(news_item.get("key_facts", []), ensure_ascii=False)}
相关历史: {related_context or "暂无相关历史记录"}

# Required JSON fields
event_explanation, background, core_logic, industry_chain (upstream/midstream/downstream),
winners_losers (each driven_by one of actual_order, potential_opportunity, concept_related, pressure),
business_value, expectation_gap, risks, trends (short_term/medium_term/long_term, each with judgment/evidence/uncertainty),
watch_metrics, independent_judgment.

无法判断时明确写“无法判断”。短中长期趋势必须给出依据和不确定性。
区分事实、推断与预测。不得给买入、卖出、目标价或收益预测。
仅输出合法 JSON。"""


def generate_deep_report(news_item: dict, related_context: str = "") -> dict:
    attempts = 0
    last_error = None
    while attempts < 2:
        attempts += 1
        try:
            report = call_deepseek_json(
                [
                    {
                        "role": "system",
                        "content": build_deep_report_prompt(
                            news_item,
                            related_context,
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"为新闻 {news_item.get('id', '')} 生成深度报告 JSON。",
                    },
                ],
                retries=0,
            )
            errors = validate_deep_report(report)
            if errors:
                raise ValueError("; ".join(errors))
            report["news_id"] = news_item.get("id", "")
            report["status"] = "complete"
            return report
        except Exception as exc:
            last_error = exc
    return {
        "news_id": news_item.get("id", ""),
        "status": "failed",
        "error": str(last_error),
    }


def generate_history_followup(previous: dict, current_news: dict) -> dict:
    prompt = f"""比较此前判断和当前新增事实，只输出 JSON。
此前判断：{json.dumps(previous, ensure_ascii=False)}
当前新闻：{json.dumps(current_news, ensure_ascii=False)}

字段必须为 prior_claim、new_fact、result、explanation、next_watch。
result 只能是 hit、miss、unclear。证据不足时必须使用 unclear，不得补造。
"""
    try:
        return call_deepseek_json(
            [
                {"role": "system", "content": prompt},
                {"role": "user", "content": "生成历史判断复盘 JSON。"},
            ]
        )
    except Exception as exc:
        return {
            "prior_claim": previous.get("independent_judgment", ""),
            "new_fact": current_news.get("summary", ""),
            "result": "unclear",
            "explanation": f"复盘生成失败：{exc}",
            "next_watch": [],
        }
