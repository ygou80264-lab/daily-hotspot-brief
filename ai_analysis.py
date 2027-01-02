#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DeepSeek prompts and staged JSON analysis for the daily intelligence brief."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import unquote, urlparse

from content_schema import (
    ANALYSIS_FRAMEWORKS,
    CATEGORIES,
    CORE_PRIORITY_CATEGORIES,
    NEWS_TYPES,
    SCORE_FIELDS,
    category_priority_bonus,
    determine_news_type,
    validate_deep_report,
    validate_industry_chain,
)

SIMPLIFIED_TERM_REPLACEMENTS = {
    "晶片": "芯片",
    "行动支付": "移动支付",
    "伺服器": "服务器",
    "软体": "软件",
    "硬体": "硬件",
    "网路": "网络",
    "讯息": "信息",
    "资讯": "信息",
    "影音": "音视频",
    "报导": "报道",
    "连结": "链接",
    "透过": "通过",
    "布署": "部署",
    "单一来源且交叉验证标记为needs_cross_check": "目前只有一个主要来源",
    "交叉验证标记为needs_cross_check": "目前只有一个主要来源",
    "本次素材未提供可核验的具体企业名称": (
        "目前无法核实具体企业，需等待企业公告或监管文件"
    ),
    "本报告判断：": "",
    "本报告认为：": "",
    "总体判断：": "",
    "本报告判断": "",
    "总体判断": "",
    "本次素材未提供": "公开材料未给出",
    "本次素材未披露": "公开材料没有披露",
    "模型未提供进一步说明": "目前无法判断，需观察后续披露",
    "本次素材未说明": "公开材料未说明",
    "素材仅引": "目前仅见",
    "素材显示": "公开材料显示",
    "素材提到": "公开材料提到",
    "素材未提供": "公开材料未给出",
    "素材未披露": "公开材料没有披露",
    "素材未说明": "公开材料未说明",
    "素材": "公开材料",
    "兑现高端收入": "让高端产品实际带来收入",
    "双线爬坡": "两项建设同步推进",
    "政策加码取决于外需": "是否增加政策支持，要看外需",
    "政策加码与否": "会不会增加政策支持",
    "政策加码": "增加政策支持",
    "产能爬坡": "逐步提高产量",
    "管控分歧": "控制分歧",
}


def normalize_simplified_text(value) -> str:
    text = str(value or "")
    for traditional_term, mainland_term in SIMPLIFIED_TERM_REPLACEMENTS.items():
        text = text.replace(traditional_term, mainland_term)
    return text


MEDIA_PREFIX_RE = re.compile(
    r"^(?:BBC中文|德国之声(?:中文)?|联合早报|中国新闻网|中新网|CNBC|TechCrunch|IT之家)"
    r"(?:报道|转述|消息|称|讯)\s*[:：]\s*"
)


def clean_reader_title(value: str) -> str:
    text = normalize_simplified_text(value).strip()
    return MEDIA_PREFIX_RE.sub("", text).strip()


def _normalize_content_tree(value):
    if isinstance(value, str):
        return normalize_simplified_text(value)
    if isinstance(value, list):
        return [_normalize_content_tree(item) for item in value]
    if isinstance(value, dict):
        return {
            key: _normalize_content_tree(item)
            for key, item in value.items()
        }
    return value


class DeepSeekBadRequest(RuntimeError):
    """Raised when the provider rejects a request as invalid."""


class DeepSeekInvalidResponse(RuntimeError):
    """Raised when the provider returns empty or malformed JSON content."""


def parse_json_response(content: str) -> dict:
    text = (content or "").lstrip("\ufeff").strip()
    if text.startswith("```"):
        parts = text.split("\n", 1)
        text = parts[1] if len(parts) > 1 else ""
        if "```" in text:
            text = text.rsplit("```", 1)[0]
        text = text.strip()
    if not text:
        raise DeepSeekInvalidResponse("empty response content")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                raise DeepSeekInvalidResponse(str(exc)) from exc
        else:
            raise DeepSeekInvalidResponse(str(exc)) from exc
    if not isinstance(parsed, dict):
        raise DeepSeekInvalidResponse(
            f"expected JSON object, got {type(parsed).__name__}"
        )
    return parsed


def _http_error_detail(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read().decode("utf-8", errors="replace")
    except Exception:
        raw = ""
    try:
        payload = json.loads(raw)
        detail = (
            payload.get("error", {}).get("message")
            if isinstance(payload, dict)
            else ""
        ) or raw
    except Exception:
        detail = raw
    return re.sub(r"\s+", " ", str(detail or "")).strip()[:1200]


def _is_retryable_status(status_code: int) -> bool:
    return status_code in {408, 409, 425, 429} or status_code >= 500


def call_deepseek_json(
    messages: list[dict],
    *,
    timeout: int = 180,
    retries: int = 2,
    max_tokens: int | None = None,
) -> dict:
    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("DEEPSEEK_API_KEY is not configured")
    base_url = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
    model = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")
    payload = {
        "model": model,
        "temperature": 0.15,
        "max_tokens": max_tokens
        or int(os.environ.get("DEEPSEEK_MAX_TOKENS", "8000")),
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
            choice = (result.get("choices") or [{}])[0]
            content = (choice.get("message") or {}).get("content", "")
            finish_reason = choice.get("finish_reason", "")
            usage = result.get("usage", {})
            if usage:
                print(
                    f"[DeepSeek] prompt={usage.get('prompt_tokens', 0)} "
                    f"completion={usage.get('completion_tokens', 0)} "
                    f"total={usage.get('total_tokens', 0)}"
                )
            try:
                return parse_json_response(content)
            except DeepSeekInvalidResponse as exc:
                print(
                    f"[DeepSeek] invalid JSON response: "
                    f"finish_reason={finish_reason or 'unknown'} "
                    f"content_len={len(str(content or ''))} error={exc}"
                )
                raise
        except urllib.error.HTTPError as exc:
            detail = _http_error_detail(exc)
            message = f"HTTP Error {exc.code}: {exc.reason}"
            if detail:
                message = f"{message}: {detail}"
            error = (
                DeepSeekBadRequest(message)
                if exc.code == 400
                else RuntimeError(message)
            )
            if not _is_retryable_status(exc.code):
                raise error from exc
            last_error = error
            if attempt < retries:
                time.sleep(2 ** attempt)
        except Exception as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(2 ** attempt)
    if isinstance(last_error, DeepSeekInvalidResponse):
        raise DeepSeekInvalidResponse(
            f"DeepSeek request failed: {last_error}"
        ) from last_error
    raise RuntimeError(f"DeepSeek request failed: {last_error}")


def build_news_prompt(item_count: int = 5) -> str:
    category_lines = "\n".join(
        f'{item["id"]} -> {item["name"]}' for item in CATEGORIES
    )
    return f"""# Role
你是一名严谨的新闻编辑和产业研究员。你只能使用用户提供的新闻素材，不得补造事实、数据、日期、订单、公司关系或链接。

# Language
所有面向读者的标题、摘要、分析、标签和判断必须使用简体中文。
新闻标题必须使用简体中文。英文或繁体原标题必须忠实翻译为简体中文，不得直接沿用；
必要的外国公司名、产品名或缩写可在简体中文名称后用括号保留。

# Canonical categories
{category_lines}

# Priority Focus
优先筛选与高分评价以下四大核心领域的高信号事件：
1. AI 与前沿科技（tech_ai）
2. 宏观经济与金融投资（macro / finance）
3. 商业、产业与能源（business_industry / energy）
4. 国际局势与重大政策（world / politics_policy）
社会民生、医疗教育、环境自然等外围领域仅在具备全国性重大影响或直接传导至经济与产业时入选；
优先淘汰每日例行央行逆回购/中间价常规微调、“一图读懂”类宣传软文、消费电子“发布会定档”预热、
娱乐/星座塔罗等低信号碎片花边。

# Tasks
1. 从本次素材中筛选恰好 {item_count} 条不同事件。
2. 每条保留真实标题、来源名称、原始 URL 和发布时间；无发布时间时写“发布时间未知”。
   标题严禁以“BBC中文报道：”“德国之声转述：”“CNBC称：”等媒体名称作为前缀（出处已单独展示）；
   仅在涉及未证实指控或单方争议时在标题内写明涉事主体（如“某方指控/某国称”）。
3. summary 不超过 100 字，严禁换语序复述标题原句！必须直接补充标题未展开的具体数字、核心动因、时间节点或实际后果：
   - 反例（禁止）：标题“中国11月工业利润增速骤降至4.9%”，摘要写“中国11月规上工业企业利润增速大幅回落至4.9%。”
   - 正例（要求）：标题已给出4.9%，摘要直接写“电子制造业利润同比翻倍撑住大盘，但汽车业利润下滑28.5%拖累整体，PPI低迷叠加内需偏弱是主因。”
4. 每条提供 background、key_facts、importance_analysis、impact_scope、outlook。
5. 关键事实必须来自素材。无法核实的内容放入 content_labels.unverified。
6. content_labels 必须区分 facts、inferences、forecasts、unverified。
7. 对每条新闻给出 0 至 10 分的五个评分和 score_rationale，明确说明这只是编辑判断。
8. 不得把所有新闻写成投资机会，不得提供荐股、买卖或收益预测。
9. 控制篇幅：background、importance_analysis、impact_scope、outlook 各不超过 140 字；
   key_facts 最多 3 项；content_labels 每类最多 2 项；score_rationale 不超过 120 字。
10. 每条提供 event_key，格式为主体+核心动作+对象，用来识别同一事件；
    媒体转述、人物反应和不同标题不得改变 event_key。
11. 保留素材中的来源类型（官方公告、官方媒体、原创报道、转载）和交叉来源；
    单一来源不能写成“多源证实”。
12. 标题和正文不得保留整句英文或繁体中文；翻译必须保持原意，不得借翻译加入原文
    没有的事实或判断。
13. 不得在素材之外补充任何新闻。
14. importance_analysis 必须用一句白话回答“为什么值得今天看”：说明可能影响谁、
    为什么重要。少写抽象判断，完整背景仍放在 background。
15. 对指控、争议或单一来源新闻，标题和摘要必须写明“谁提出指控、指控谁”，
    并标明“单方说法”或“尚待独立核实”；不得写成既定事实。
16. 禁止把“素材未提供”“模型未提供”写进面向读者的标题或摘要，统一改为
    “公开材料未给出……”或直接删除无关句子。
17. 每条含数字或百分比的关键事实，必须写明统计时间或统计区间，并在
    source_name、source_url、time_basis 中保留原始出处；无法确认时写“尚未核实”。
18. policy_note（<=65字，非政策/监管/宏观/央行类留空 ""）：对政策文件、监管法案、关税、
    央行货币政策或政府智库分析，一句话点明“谁发布 + 何时生效/推进节点 + 利好或约束谁”，
    绝不复述通稿标题。
19. cross_check_note（<=55字，正常无分歧时留空 ""）：若素材中多家来源存在口径差异，
    或重大事件仅单一来源尚待核实，简要注明分歧点或待核实处。

# Readability
面向没有相关专业背景的学生写作。专业名词可以保留，但要用一句白话说明它影响谁、
为什么重要。不要用术语解释术语。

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
      "source_type": "official_announcement / official_media / original_report / repost",
      "corroboration_count": 1,
      "summary": "事实摘要",
      "background": "事件背景",
      "key_facts": [
        {{
          "text": "事实",
          "evidence_type": "fact",
          "source_name": "素材中的原始来源名称",
          "source_url": "素材 URL",
          "time_basis": "统计时间、统计区间或报道发布日期"
        }}
      ],
      "importance_analysis": "重要性分析",
      "policy_note": "政策/监管/央行类填发布主体+落地节点+实际方向（<=65字），非政策类留空",
      "cross_check_note": "多源口径差异或重大单源待核实提示（<=55字），无则留空",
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
                    f"来源类型: {getattr(item, 'report_type', 'unknown')}",
                    f"交叉来源: {len(getattr(item, 'source_evidence', ()) or ())}",
                    "来源证据: "
                    + " | ".join(
                        f"{ref.source_name} {ref.report_type} {ref.source_url}"
                        for ref in (getattr(item, "source_evidence", ()) or ())
                    ),
                    f"公开正文节选: {getattr(item, 'content_text', '')[:2200]}",
                )
            )
        )
    return "\n\n".join(blocks)


def _url_key(value: str) -> str:
    parsed = urlparse(unquote(str(value or "").strip()))
    path = parsed.path.rstrip("/")
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"


def resolve_source_url(candidate: str, allowed_urls) -> str:
    allowed = [str(url) for url in allowed_urls if url]
    if candidate in allowed:
        return candidate
    candidate_key = _url_key(candidate)
    return next(
        (url for url in allowed if _url_key(url) == candidate_key),
        "",
    )


def generate_structured_news(raw_items, today: str) -> dict:
    items = []
    seen_urls = set()
    batches = [
        list(raw_items[index:index + 8])
        for index in range(0, len(raw_items), 8)
    ]

    def analyze_batch(batch, requested_count=None):
        item_count = min(requested_count or 7, len(batch))
        try:
            result = call_deepseek_json(
                [
                    {
                        "role": "system",
                        "content": build_news_prompt(item_count=item_count),
                    },
                    {
                        "role": "user",
                        "content": (
                            f"日期 {today}\n\n仅根据以下素材生成 JSON，"
                            f"恰好返回 {item_count} 条新闻：\n\n"
                            f"{format_raw_news(batch)}"
                        ),
                    },
                ],
                retries=1,
            )
        except (DeepSeekBadRequest, DeepSeekInvalidResponse, RuntimeError) as exc:
            if len(batch) <= 1:
                sample_title = getattr(batch[0], "title", "") if batch else ""
                print(
                    f"[DeepSeek] 单条素材处理失败，已安全跳过 "
                    f"({sample_title[:40]}): {exc}"
                )
                return {"news_items": []}
            midpoint = len(batch) // 2
            left = batch[:midpoint]
            right = batch[midpoint:]
            print(
                f"[DeepSeek] 批次失败，拆分为 {len(left)} + {len(right)} "
                f"条后重试：{exc}"
            )
            left_result = analyze_batch(left, len(left))
            right_result = analyze_batch(right, len(right))
            result = {
                "news_items": [
                    *left_result.get("news_items", []),
                    *right_result.get("news_items", []),
                ]
            }
        allowed_urls = [
            url
            for item in batch
            for url in [
                item.source_url,
                *[
                    ref.source_url
                    for ref in getattr(item, "source_evidence", ())
                ],
            ]
            if url
        ]
        valid_items = []
        for item in result.get("news_items", []):
            if not isinstance(item, dict):
                continue
            resolved = resolve_source_url(
                item.get("source_url") or item.get("url", ""),
                allowed_urls,
            )
            if not resolved:
                continue
            item = dict(item)
            item["source_url"] = resolved
            facts = []
            for fact in item.get("key_facts", []):
                if not isinstance(fact, dict):
                    continue
                fact = dict(fact)
                fact_url = fact.get("source_url", "")
                if fact_url:
                    fact_url = resolve_source_url(fact_url, allowed_urls)
                    if not fact_url:
                        continue
                    fact["source_url"] = fact_url
                facts.append(fact)
            item["key_facts"] = facts
            for field in (
                "title",
                "summary",
                "background",
                "importance_analysis",
                "policy_note",
                "cross_check_note",
                "impact_scope",
                "outlook",
                "score_rationale",
                "event_key",
            ):
                if field in item:
                    item[field] = (
                        clean_reader_title(item[field])
                        if field == "title"
                        else normalize_simplified_text(item[field])
                    )
            item["key_facts"] = [
                {
                    **fact,
                    "text": normalize_simplified_text(fact.get("text", "")),
                }
                for fact in item["key_facts"]
            ]
            item["content_labels"] = _normalize_content_tree(
                item.get("content_labels", {})
            )
            valid_items.append(item)
        return {"news_items": valid_items}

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


def _event_keys_match(first: str, second: str) -> bool:
    if not first or not second:
        return False
    if first == second:
        return True
    return SequenceMatcher(None, first, second).ratio() >= 0.84


def _event_bigrams(value: str) -> set[str]:
    text = _normalize_event_text(value)
    return {
        text[index:index + 2]
        for index in range(max(0, len(text) - 1))
    }


def _deep_events_related(first: dict, second: dict) -> bool:
    first_key = _normalize_event_text(first.get("event_key", ""))
    second_key = _normalize_event_text(second.get("event_key", ""))
    if _event_keys_match(first_key, second_key):
        return True
    first_bigrams = _event_bigrams(first_key)
    second_bigrams = _event_bigrams(second_key)
    if not first_bigrams or not second_bigrams:
        return False
    shared = len(first_bigrams & second_bigrams)
    overlap = shared / min(len(first_bigrams), len(second_bigrams))
    return shared >= 4 and overlap >= 0.45


def _titles_same_event(first_title: str, second_title: str) -> bool:
    a = _normalize_event_text(first_title)
    b = _normalize_event_text(second_title)
    if not a or not b:
        return False
    if a == b or SequenceMatcher(None, a, b).ratio() >= 0.72:
        return True
    grams_a = _event_bigrams(a)
    grams_b = _event_bigrams(b)
    if not grams_a or not grams_b:
        return False
    shared = len(grams_a & grams_b)
    overlap = shared / min(len(grams_a), len(grams_b))
    return shared >= 4 and overlap >= 0.45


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
        duplicate_index = next(
            (
                index
                for index, existing in enumerate(kept)
                if _event_keys_match(
                    event_key,
                    _normalize_event_text(existing.get("event_key", "")),
                )
                or _deep_events_related(item, existing)
                or _titles_same_event(
                    item.get("title", ""),
                    existing.get("title", ""),
                )
            ),
            None,
        )
        item.setdefault("merged_source_urls", [])
        if duplicate_index is None:
            kept.append(item)
        else:
            existing = kept[duplicate_index]
            source_url = item.get("source_url") or item.get("url")
            primary_url = existing.get("source_url") or existing.get("url")
            if source_url and source_url != primary_url:
                merged = existing.setdefault("merged_source_urls", [])
                if source_url not in merged:
                    merged.append(source_url)
    return kept


def _short_signal_text(value, limit: int) -> str:
    return _trim_reader_text(value, limit)


def _signal_missing(value) -> bool:
    text = re.sub(r"\s+", "", str(value or "")).rstrip("。.!！？")
    return (
        not text
        or text in {"无法判断", "尚未核实", "目前无法判断", "目前无法核实"}
        or text.startswith(("本次素材未提供", "本次素材未说明", "模型未提供"))
    )


def _trim_reader_text(value, limit: int) -> str:
    text = re.sub(
        r"\s+",
        " ",
        normalize_simplified_text(str(value or "")),
    ).strip()
    if len(text) <= limit:
        return text
    head = text[: limit - 1]
    for marks in (("。", "；"), ("，", "、", "："), (" ",)):
        cut = max(head.rfind(mark) for mark in marks)
        if cut >= limit // 2:
            if head[cut] == "。":
                return head[: cut + 1]
            return head[:cut].rstrip("，、；：,;: ") + "…"
    return head.rstrip("，、；：,;: ") + "…"


def _reader_list(value, *, limit: int, item_limit: int) -> list[str]:
    if isinstance(value, list):
        raw_items = [str(item) for item in value if item]
    elif value:
        text = str(value)
        text = re.sub(
            r"(?:^|(?<=[。；;\s]))第[一二三四五六七八九十]+[，,、：:]",
            "\n",
            text,
        )
        text = re.sub(
            r"(?:^|(?<=[。；;\s]))(?:[（(]?[1-9]\d*[)）.、])\s*",
            "\n",
            text,
        )
        raw_items = [part.strip() for part in text.splitlines() if part.strip()]
    else:
        raw_items = []

    cleaned = []
    for item in raw_items:
        normalized = _trim_reader_text(item, item_limit)
        if normalized and normalized not in cleaned:
            cleaned.append(normalized)
        if len(cleaned) >= limit:
            break
    return cleaned


def _bounded_reader_paragraph(
    value,
    *,
    max_sentences: int,
    max_chars: int,
) -> str:
    text = re.sub(
        r"\s+",
        " ",
        normalize_simplified_text(str(value or "")),
    ).strip()
    sentences = [
        part.strip()
        for part in re.findall(r".+?(?:[。！？!?]|$)", text)
        if part.strip()
    ]
    if sentences:
        first = sentences[0].rstrip("。！？!?")
        if len(first) > 35:
            head = first[:35]
            cut = max(head.rfind(mark) for mark in ("，", "、", "；", "："))
            if cut >= 10:
                first = head[:cut]
            else:
                first = head[:34].rstrip("，、；：") + "…"
            sentences[0] = first + "。"
    kept = "".join(sentences[:max_sentences])
    return _trim_reader_text(kept, max_chars)


def normalize_signal_cards(result: dict, news_items: list[dict]) -> dict:
    total = min(len(news_items), 25)
    valid_ids = set(range(1, total + 1))
    allowed_tags = {"实质落地", "博弈升温", "情绪嘴炮"}
    used_ids: set[int] = set()
    used_titles: set[str] = set()
    events = []

    for raw in (result or {}).get("top_events", []):
        if not isinstance(raw, dict):
            continue
        title = _short_signal_text(raw.get("event_title"), 28)
        signal_tag = str(raw.get("signal_tag", "")).strip()
        if not title or signal_tag not in allowed_tags or title in used_titles:
            continue
        source_ids = []
        for value in raw.get("source_ids", []):
            try:
                source_id = int(value)
            except (TypeError, ValueError):
                continue
            if (
                source_id in valid_ids
                and source_id not in used_ids
                and source_id not in source_ids
            ):
                source_ids.append(source_id)
        if not source_ids:
            continue
        event = {
            "event_title": title,
            "signal_tag": signal_tag,
            "source_ids": sorted(source_ids),
            "delta": _short_signal_text(raw.get("delta"), 70),
            "why_it_happened": _short_signal_text(
                raw.get("why_it_happened"),
                60,
            ),
            "impact": _short_signal_text(raw.get("impact"), 76),
            "blindspot": _short_signal_text(raw.get("blindspot"), 80),
            "watch_next": _short_signal_text(raw.get("watch_next"), 60),
        }
        essence = _short_signal_text(raw.get("essence"), 55)
        if essence and not _signal_missing(essence):
            event["essence"] = essence
        if not all(
            not _signal_missing(event[key])
            for key in (
                "delta",
                "why_it_happened",
                "impact",
                "blindspot",
                "watch_next",
            )
        ):
            continue
        used_ids.update(source_ids)
        used_titles.add(title)
        events.append(event)
        if len(events) >= 5:
            break

    return {
        "top_events": events,
        "folded_ids": [
            source_id
            for source_id in range(1, total + 1)
            if source_id not in used_ids
        ],
    }


def generate_signal_cards(news_items: list[dict]) -> dict:
    compact = [
        {
            "id": index,
            "title": item.get("title", ""),
            "summary": item.get("summary", ""),
            "background": item.get("background", ""),
            "importance_analysis": item.get("importance_analysis", ""),
            "source_excerpt": str(item.get("source_excerpt", ""))[:500],
            "source_name": item.get("source_name", ""),
            "source_url": item.get("source_url", ""),
            "key_facts": item.get("key_facts", []),
        }
        for index, item in enumerate(news_items[:25], start=1)
    ]
    if not compact:
        return {"top_events": [], "folded_ids": []}

    prompt = f"""# Role
你是风格犀利、惜字如金的科技与财经简报主编。只能使用下面入围素材（最多 25 条），
不得补造事实、数字、公司关系、时间或来源。

# Tasks
1. 合并报道同一核心事件的素材，并记录原始数字编号。
2. 优先聚焦四大核心领域（AI与前沿科技、宏观经济与金融投资、商业产业与能源、国际局势与重大政策），
   按全球经济、科技产业链、资本市场与重大政策的实际影响力精选 Top 5；
   外围社会/民生类新闻仅在具备系统性重大影响时入选。
3. 为每个事件生成 event_title、signal_tag、source_ids、delta、essence、why_it_happened、
   impact、blindspot、watch_next。

# Signal tags（严格区分，禁止泛滥标“实质落地”）
- 实质落地：仅限已正式生效的法律/政策、法院裁定、正式财报/官方统计数据、或多源交叉证实的真金白银交易与既成行动；
  **单一来源未经交叉核实的单方宣称、口头警告或草案征求意见严禁标为“实质落地”**。
- 博弈升温：法案草案征求意见、听证会、单方宣称重大行动（尚待独立核实）、高层强硬对抗。
- 情绪嘴炮：单纯表态、传闻、无执行机制的口水战。

# Field limits
- event_title：12至22字的完整简体中文标题，必须写出完整主体与动作，严禁在词语中间截断。
- delta：70字内，严禁把 event_title 换语序复述一遍！必须直接补充标题未展开的生效时间、具体数字、核心条款或今天相比昨天新增的实质变量。
- essence：45字内，第一性原理一句话点透：剥离表象后，这件事背后真正的利益账本、供需或规则本质是什么（零术语，不复述 delta）。
- why_it_happened：60字内，用白话说明为什么会发生，不重复 delta。
- impact：76字内，用一句白话说明“和普通人有什么关系”；必须点出具体受影响群体、
  消费/工作场景或成本变化，若属间接影响须明确写出传导路径（无直接影响则写“暂无直接影响”），
  禁止“可能受影响”“需留意波动”“带来不确定性”等空泛套话；不写投资推荐。
- blindspot：80字内，指出公关话术、时间线矛盾或缺失数据。
- watch_next：60字内，只写1至2个具体、可验证的后续节点。

# Writing rules
- 所有字段严禁互相复述同一句话，全文遵守零重复原则。
- 禁止“标志着”“综上所述”“双刃剑”“尚无法量化但可能”等套话。
- 严格基于素材，证据不足就明确写缺失，不脑补。
- 证据缺失统一写“公开材料未给出……”，禁止写“素材未提供”“本次素材未提供”
  或“模型未提供”。
- 对指控或争议事件，必须保留“某方指控/称/否认”的归属，不得改写成确定事实。
- source_ids 必须使用下面素材的 id 数字。
- 只能输出合法 JSON，不要输出 Markdown。

# Material
{json.dumps(compact, ensure_ascii=False)}

# Output JSON
{{
  "top_events": [
    {{
      "event_title": "完整简体中文事件标题",
      "signal_tag": "实质落地",
      "source_ids": [1, 4],
      "delta": "不复述标题的新增时间/数字/实质变量",
      "essence": "一句话第一性本质点透（<=45字）",
      "why_it_happened": "为什么会发生",
      "impact": "具体受影响群体、场景或成本变化",
      "blindspot": "猫腻或盲区",
      "watch_next": "后续验证节点"
    }}
  ]
}}"""

    try:
        result = call_deepseek_json(
            [{"role": "user", "content": prompt}],
            retries=0,
            max_tokens=3000,
        )
    except Exception:
        return {
            "top_events": [],
            "folded_ids": list(range(1, len(compact) + 1)),
        }
    return normalize_signal_cards(result, news_items)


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


def _recent_industry_chain_names(
    history_dir: Path | None,
    *,
    today: str = "",
    days: int = 7,
) -> list[str]:
    if not history_dir:
        return []
    path = Path(history_dir)
    if not path.exists():
        return []
    files = sorted(
        (
            f for f in path.glob("*.json")
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", f.stem) and (not today or f.stem < today)
        ),
        key=lambda f: f.stem,
        reverse=True,
    )[:days]
    seen: set[str] = set()
    names: list[str] = []
    for file_path in files:
        try:
            payload = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        chain = payload.get("industry_chain")
        if isinstance(chain, dict):
            name = str(chain.get("chain_name") or "").strip()
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    return names


def build_industry_chain_prompt(
    news_items: list[dict],
    recent_chains: list[str] | None = None,
) -> str:
    compact = json.dumps(
        [
            {
                "id": item.get("id", ""),
                "title": item.get("title", ""),
                "summary": item.get("summary", ""),
                "source_url": item.get("source_url", ""),
                "source_evidence": item.get("source_evidence", []),
                "key_facts": item.get("key_facts", []),
            }
            for item in news_items
        ],
        ensure_ascii=False,
    )
    avoid_block = ""
    if recent_chains:
        avoid_lines = "、".join(recent_chains[:7])
        avoid_block = (
            f"\n# 7天防重复要求\n"
            f"近 7 天已经讲过的产业链包括：{avoid_lines}。\n"
            f"今天必须换一条不同的细分赛道或产业环节（不要重复讲上述同一条或高度重合的产业链，"
            f"例如近 7 天已讲过“AI算力芯片/大模型算力”就改选当天新闻涉及的医药、汽车、机器人、能源、金融科技、网络安全或消费等其他产业链）。\n"
        )
    return f"""# Role
你是严谨的产业研究员。只根据下面的当日新闻标题和事实摘要选择一条最适合讲清
上下游关系的产业链。不得补造百分比、订单、企业关系或来源。

# Language
所有产业链名称、节点、说明和结论必须使用简体中文。必要的外国公司名、产品名或
缩写可在简体中文名称后用括号保留。{avoid_block}

# Enterprise evidence discipline
企业只有在素材明确提到采购、供货、合作、订单或实际产品时才可写为真实业务关系；
若仅属同一行业但没有业务证据，必须标注为“概念关联（背景知识）”，不得冒充供应商或客户。
允许补充公开常识背景，但必须用括号注明“（背景知识，非本次素材直接支持）”。
没有可核验数据时写“尚未核实”，禁止编造利润率、订单金额、利润分配比例或具体份额。

# Daily learning
每天必须产出一条可供入门读者学习的产业链，即使没有直接业务订单也不能跳过，需按证据区分模式：
- news_driven（热点直接驱动的产业链深挖）：仅当新闻存在清晰的采购、供货、合作、产品落地或订单关系时使用，
  background_note 留空，围绕新闻直接涉及的上下游环节拆解利润池与催化逻辑。
- background（延伸科普小课）：当新闻没有直接业务订单、仅适合借热点学习相关产业上下游常识时使用，
  background_note 写“背景知识，非本次素材直接支持”，trigger_explanation 自然说明从哪条热点延伸出该科普背景，
  严禁硬凑因果或把行业常识写成新闻中的真实订单。

# 底层逻辑与通俗解读（运用第一性原理与费曼式清晰表达，但严禁在正文出现方法论术语）
1. first_principles（底层逻辑拆解）：剥离新闻热度和概念炒作，回到物理规律、供需成本或不可替代的资源约束：
   - core_essence（<=60字）：从物理/经济/供需底层讲清“这条产业链本质上是在把什么变成什么、为什么利润会天然流向某一环”。
   - hard_constraint（<=60字）：整条链最难绕开、决定天花板或议价权的硬约束（如物理能耗、良率、算力供给、资质壁垒）。
2. feynman_explanation（通俗解读，<=130字）：用克制平实的成年人日常汉语，零术语把上中下游分工和谁最先赚到钱讲明白。
   严禁强行套用“就像班里学霸/开奶茶店/做菜/盖房子”这类幼稚或生硬的比喻，只在极其贴切时才用自然克制的现实对照，
   最后自然点明看这条链最核心该盯住什么。
3. self_test_question + self_test_answer：出一道有启发性的延伸思考题，
   并在 self_test_answer 中给 1 至 2 句简明参考思路（<=85字）。

# Readability
目标读者是没有相关专业背景的学生，确保没有相关专业背景的学生也能看懂。
专业结构必须保留，但关键判断旁边要有一句白话解释，说明谁更容易赚钱、为什么重要。
不要用术语解释术语。
白话解释只能压缩已支持的含义，不能新增订单、份额、利润率或企业关系。
无法可靠解释时写“尚未核实”，不要为了凑格式硬写。
profit_pool、profit_pool_plain 和节点议价权判断必须先给出有依据的结论，
再把数据缺口放句尾；不要用“素材未披露”“尚未核实”作为整句开头。

# News
{compact}

# Output JSON
{{
  "industry_chain": {{
    "chain_name": "根据新闻主体精准命名",
    "knowledge_mode": "news_driven 或 background",
    "background_note": "news_driven 时为空；background 时必须明确标注",
    "trigger_explanation": "今天为什么学这条链，和哪条新闻有关，一句白话",
    "learning_focus": "今天只学一个上下游或利润分配关系，一句白话",
    "first_principles": {{
      "core_essence": "这条产业链最底层的物理/供需/利润本质（<=60字）",
      "hard_constraint": "整条链不可绕开的硬约束或卡脖子环节（<=60字）"
    }},
    "feynman_explanation": "平实克制的通俗解读：零术语讲清上中下游分工与赚钱逻辑，不强行打幼稚比喻，末尾点明最该看什么（<=130字）",
    "self_test_question": "一道有启发性的延伸思考题",
    "self_test_answer": "自测题的简明参考思路（1至2句白话，<=85字）",
    "macro_overview": {{
      "nature": "驱动力与阶段定性",
      "profit_pool": "超额利润集中在哪一环及原因",
      "profit_pool_plain": "用一句白话说明哪一环更能赚钱及原因，不加“简单说”前缀",
      "key_kpi": "1至2个核心量化指标",
      "key_kpi_plain": "用一句白话说明普通人该看这些指标判断什么，不加“简单说”前缀",
      "expectation_gap": "大众反应与底层逻辑的预期差"
    }},
    "core_nodes": [
      {{
        "stage": "上游",
        "node_title": "节点名称",
        "summary": "一句话定位",
        "plain_explanation": "用一句白话说明这个节点做什么、为什么重要，不加“简单说”前缀",
        "business_model": "盈利模式与商业属性",
        "moat_and_power": "壁垒卡点与议价权",
        "representative_players": "1至2个确定主体",
        "business_evidence": "企业真实业务关系与公开依据，或概念关联说明",
        "evidence_urls": ["素材中的来源链接"],
        "news_catalyst": "【实质订单驱动】或【技术验证/远期催化】及具体因果"
      }},
      {{
        "stage": "中游",
        "node_title": "节点名称",
        "summary": "一句话定位",
        "plain_explanation": "用一句白话说明这个节点做什么、为什么重要，不加“简单说”前缀",
        "business_model": "盈利模式与商业属性",
        "moat_and_power": "壁垒卡点与议价权",
        "representative_players": "1至2个确定主体",
        "business_evidence": "企业真实业务关系与公开依据，或概念关联说明",
        "evidence_urls": ["素材中的来源链接"],
        "news_catalyst": "【实质订单驱动】或【技术验证/远期催化】及具体因果"
      }},
      {{
        "stage": "下游",
        "node_title": "节点名称",
        "summary": "一句话定位",
        "plain_explanation": "用一句白话说明这个节点做什么、为什么重要，不加“简单说”前缀",
        "business_model": "盈利模式与商业属性",
        "moat_and_power": "壁垒卡点与议价权",
        "representative_players": "1至2个确定主体",
        "business_evidence": "企业真实业务关系与公开依据，或概念关联说明",
        "evidence_urls": ["素材中的来源链接"],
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


def should_generate_industry_chain(news_items: list[dict]) -> bool:
    """快速判断当日是否存在适合做利润池拆解的新闻。"""
    compact = [
        {
            "id": item.get("id"),
            "title": item.get("title"),
            "summary": item.get("summary"),
            "business_value": item.get("scores", {}).get("business_value", 0),
            "category": item.get("category_id"),
        }
        for item in news_items
        if item.get("scores", {}).get("business_value", 0) >= 6
        or item.get("category_id") in ("tech_ai", "business_industry", "energy")
    ]
    if not compact:
        return False

    prompt = f"""判断以下新闻中，是否存在一条最适合做「上下游利润池拆解」的产业链新闻。
只回答 JSON：{{"worth_doing": true/false, "reason": "一句话原因", "best_news_id": "id或空"}}

要求：
- 必须有清晰的上下游关系或利润分配逻辑才算 worth_doing=true
- 纯政策、纯外交、纯社会新闻通常不适合
- 只有概念关联、没有实际业务证据的也不适合

新闻：
{json.dumps(compact, ensure_ascii=False)}"""

    try:
        result = call_deepseek_json(
            [{"role": "user", "content": prompt}],
            max_tokens=300,
            retries=1,
        )
        return bool(result.get("worth_doing"))
    except Exception:
        return False


def generate_industry_chain(
    news_items: list[dict],
    *,
    history_dir: Path | None = None,
    today: str = "",
) -> dict:
    recent_chains = _recent_industry_chain_names(
        history_dir,
        today=today,
        days=7,
    )
    allowed_urls = {
        str(url)
        for item in news_items
        for url in [
            item.get("source_url", ""),
            *[
                ref.get("source_url", "")
                for ref in item.get("source_evidence", [])
                if isinstance(ref, dict)
            ],
        ]
        if url
    }
    for _ in range(2):
        try:
            result = call_deepseek_json(
                [
                    {
                        "role": "system",
                        "content": build_industry_chain_prompt(
                            news_items,
                            recent_chains=recent_chains,
                        ),
                    },
                    {"role": "user", "content": "生成产业链 JSON。"},
                ],
                retries=0,
                max_tokens=4000,
            )
            chain = result.get("industry_chain", {})
            if (
                isinstance(chain, dict)
                and chain.get("chain_name")
                and not validate_industry_chain(chain, allowed_urls)
            ):
                chain = _normalize_content_tree(chain)
                fp = _normalize_first_principles(chain.get("first_principles"))
                if fp:
                    chain["first_principles"] = fp
                feynman = _normalize_feynman_text(chain.get("feynman_explanation"), limit=160)
                if feynman:
                    chain["feynman_explanation"] = feynman
                answer = _normalize_feynman_text(chain.get("self_test_answer"), limit=110)
                if answer:
                    chain["self_test_answer"] = answer
                return chain
        except Exception:
            continue
    return {}


def _recent_deep_report_titles(
    history_dir: Path | None,
    *,
    today: str = "",
    days: int = 2,
) -> list[str]:
    if not history_dir:
        return []
    path = Path(history_dir)
    if not path.exists():
        return []
    files = sorted(
        (
            f for f in path.glob("*.json")
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", f.stem) and (not today or f.stem < today)
        ),
        key=lambda f: f.stem,
        reverse=True,
    )[:days]
    titles: list[str] = []
    for file_path in files:
        try:
            payload = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for report in payload.get("deep_reports", []):
            if isinstance(report, dict) and report.get("title"):
                titles.append(str(report["title"]))
    return titles


SHARED_TOPIC_ANCHORS = (
    "国补",
    "以旧换新",
    "芯片出口管制",
    "涉华芯片",
    "芯片出口法案",
    "网联汽车",
    "联网汽车",
    "外卖补贴",
    "人工智能法",
    "AI安全法",
    "AI法草案",
    "恒大",
    "碧桂园",
    "美联储利率",
    "美联储降息",
    "美联储加息",
    "对华关税",
    "关税加征",
    "稀土出口管制",
    "数据跨境",
)

COMPOSITE_TOPIC_PAIRS = (
    (("芯片", "半导体", "光刻机"), ("法案", "出口管制", "禁令", "反制", "制裁")),
    (("美联储", "央行"), ("降息", "加息", "利率决议", "缩表", "维持利率", "会议纪要")),
    (("关税", "贸易战"), ("加征", "反制", "豁免", "听证")),
    (("伊朗", "美以", "以色列"), ("空袭", "打击", "遭袭", "袭击", "轰炸", "伤亡", "战况", "导弹", "核设施", "报复")),
    (("俄乌", "乌克兰", "俄罗斯"), ("空袭", "停火", "和谈", "导弹", "前线", "制裁")),
    (("人工智能", "AI"), ("安全法", "监管法案", "草案", "立法")),
    (("补贴", "消费券"), ("退出", "扩围", "目录", "新规")),
)

DOMESTIC_POLICY_MARKERS = (
    "中国政府网",
    "国务院",
    "全国人大",
    "发改委",
    "财政部",
    "工信部",
    "证监会",
    "银保监",
    "金管局",
    "国家金融监督管理总局",
    "医保局",
    "人社部",
    "市监总局",
    "市场监管总局",
    "网信办",
    "国补",
    "以旧换新",
    "中国ai法",
    "中国人工智能法",
    "十四五",
    "十五五",
    "行政法规",
    "地方债",
    "两会",
    "国内",
    "中国央行",
    "人民银行",
    "央行宣布",
)

GLOBAL_POLICY_MARKERS = (
    "美联储",
    "federal reserve",
    "白宫",
    "特朗普",
    "美国国会",
    "参议院",
    "众议院",
    "美国政府",
    "美方",
    "美国",
    "欧盟",
    "欧洲央行",
    "日本央行",
    "英国央行",
    "涉华",
    "对华",
    "g7",
    "wto",
    "imf",
    "世界银行",
    "北约",
    "荷兰",
    "英国",
    "德国",
    "法国",
    "日本",
    "韩国",
    "联合国",
)

POLICY_CANDIDATE_MARKERS = (
    "法案",
    "草案",
    "征求意见",
    "行政法规",
    "国务院",
    "立法",
    "修例",
    "新规",
    "条例",
    "监管",
    "出口管制",
    "禁令",
    "制裁",
    "关税",
    "补贴",
    "国补",
    "以旧换新",
    "美联储",
    "央行",
    "降息",
    "加息",
    "利率决议",
    "财政",
    "税改",
    "反倾销",
    "反垄断",
    "商务部",
    "发改委",
    "工信部",
    "证监会",
    "网信办",
    "欧盟委员会",
)


def _share_policy_topic(first_title: str, second_title: str) -> bool:
    a = str(first_title or "")
    b = str(second_title or "")
    if any(anchor in a and anchor in b for anchor in SHARED_TOPIC_ANCHORS):
        return True
    al = a.lower()
    bl = b.lower()
    for subj_group, act_group in COMPOSITE_TOPIC_PAIRS:
        a_hit = any(s.lower() in al for s in subj_group) and any(act.lower() in al for act in act_group)
        b_hit = any(s.lower() in bl for s in subj_group) and any(act.lower() in bl for act in act_group)
        if a_hit and b_hit:
            return True
    return False


def _item_all_urls(item: dict) -> set[str]:
    urls: set[str] = set()
    for raw in (
        item.get("source_url"),
        item.get("url"),
        *(item.get("merged_source_urls") or []),
        *(
            ref.get("source_url")
            for ref in (item.get("source_evidence") or [])
            if isinstance(ref, dict)
        ),
    ):
        clean = str(raw or "").strip().rstrip("/")
        if clean:
            urls.add(clean)
    return urls


def _is_duplicate_deep_item(candidate: dict, chosen_items: list[dict]) -> bool:
    cand_id = str(candidate.get("id") or "").strip()
    cand_urls = _item_all_urls(candidate)
    cand_title = str(candidate.get("title") or "")
    for chosen in chosen_items:
        chosen_id = str(chosen.get("id") or "").strip()
        if cand_id and chosen_id and cand_id == chosen_id:
            return True
        if cand_urls and (cand_urls & _item_all_urls(chosen)):
            return True
        chosen_title = str(chosen.get("title") or "")
        if (
            _deep_events_related(candidate, chosen)
            or _titles_same_event(cand_title, chosen_title)
            or _share_policy_topic(cand_title, chosen_title)
        ):
            return True
    return False


def is_policy_deep_candidate(item: dict) -> bool:
    title = str(item.get("title") or "")
    summary = str(item.get("summary") or "")
    if any(m in title for m in ("新年贺词", "贺词", "座谈", "走访", "逆回购", "中间价", "图集", "一图读懂")):
        return False
    if item.get("source_tier") == "official":
        return True
    if item.get("news_type") == "policy" or item.get("category_id") == "politics_policy":
        return True
    if str(item.get("policy_note") or "").strip():
        return True
    combined = f"{title} {summary}"
    return any(marker in combined for marker in POLICY_CANDIDATE_MARKERS)


def classify_policy_scope(item: dict) -> str:
    source_name = str(item.get("source_name") or "").lower()
    source_url = str(item.get("source_url") or item.get("url") or "").lower()
    title = str(item.get("title") or "").lower()
    summary = str(item.get("summary") or "").lower()
    if "gov.cn" in source_url or "中国政府网" in source_name:
        return "domestic"
    if "federalreserve.gov" in source_url or "美联储" in source_name:
        return "global"
    has_global_title = any(m in title for m in GLOBAL_POLICY_MARKERS)
    has_domestic_title = any(m in title for m in DOMESTIC_POLICY_MARKERS)
    if has_global_title and not any(
        m in title for m in ("国务院", "全国人大", "发改委", "财政部", "工信部", "国补", "以旧换新", "中国ai法", "中国人工智能法", "行政法规")
    ):
        return "global"
    if has_domestic_title:
        return "domestic"
    if any(m in summary for m in GLOBAL_POLICY_MARKERS):
        return "global"
    if any(m in summary for m in DOMESTIC_POLICY_MARKERS) or "中国" in title:
        return "domestic"
    return "global"


def select_deep_news(
    news_items: list[dict],
    limit: int = 3,
    min_score: float = 28.0,
    *,
    policy_limit: int = 0,
    history_dir: Path | None = None,
    today: str = "",
    top_events: list[dict] | None = None,
) -> list[dict]:
    low_value_markers = (
        "图集",
        "图片",
        "视频",
        "直播",
        "花絮",
        "开幕",
        "圆满举行",
        "座谈",
        "走访",
        "招聘",
        "征稿",
        "节气",
        "一图读懂",
        "发布会定档",
        "逆回购",
        "中间价",
        "塔罗牌",
    )
    verbal_blurb_markers = ("称将", "誓言", "宣称", "放话", "表态", "无意允许")
    derivative_reaction_markers = ("商会反对", "发文反对", "呼吁暂停", "批评", "驳斥", "回应称")
    recent_titles = _recent_deep_report_titles(history_dir, today=today, days=2)

    # Map Top 5 signal items so deep analysis stays tightly aligned with today's top signals
    top_event_bonus_by_idx: dict[int, float] = {}
    for event in (top_events or []):
        if not isinstance(event, dict):
            continue
        tag = str(event.get("signal_tag", ""))
        bonus = 12.0 if tag in {"实质落地", "博弈升温"} else 3.0
        for sid in event.get("source_ids", []):
            try:
                idx = int(sid) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= idx < len(news_items):
                top_event_bonus_by_idx[idx] = max(
                    top_event_bonus_by_idx.get(idx, 0.0),
                    bonus,
                )
    index_by_id = {
        id(item): idx for idx, item in enumerate(news_items)
    }

    def priority(item):
        scores = item.get("scores", {})
        weighted = (
            scores.get("news_importance", 0) * 1.3
            + scores.get("reliability", 0) * 0.8
            + scores.get("long_term_impact", 0) * 1.6
            + scores.get("business_value", 0) * 1.4
            + scores.get("follow_up_value", 0)
        )
        weighted += top_event_bonus_by_idx.get(index_by_id.get(id(item), -1), 0.0)
        if item.get("verification_status") == "multi_source":
            weighted += 5
        category_id = item.get("category_id", "")
        if category_id in CORE_PRIORITY_CATEGORIES:
            weighted += 4.0
        elif category_priority_bonus(category_id) < 0:
            weighted -= 6.0

        # Information-density gate: reward rich factual material, penalize thin blurbs
        excerpt = str(item.get("source_excerpt", "") or "")
        key_facts = item.get("key_facts") or []
        title = str(item.get("title", ""))
        summary = str(item.get("summary", ""))
        if len(excerpt) >= 600:
            weighted += 5.0
        elif 0 < len(excerpt) < 240 and len(key_facts) < 2:
            weighted -= 10.0
        if len(key_facts) >= 2:
            weighted += 3.0
        if (
            item.get("verification_status") != "multi_source"
            and any(marker in title for marker in verbal_blurb_markers)
            and not re.search(r"\d", title + summary)
        ):
            weighted -= 9.0
        if any(marker in title for marker in derivative_reaction_markers):
            weighted -= 10.0

        # 48-hour cross-day anti-repeat penalty
        if recent_titles and any(
            _titles_same_event(title, prev_title)
            or _share_policy_topic(title, prev_title)
            for prev_title in recent_titles
        ):
            weighted -= 18.0

        if any(marker in title for marker in low_value_markers):
            weighted -= 80
        return weighted

    def is_recent_repeat(item: dict) -> bool:
        if not recent_titles:
            return False
        title = str(item.get("title", ""))
        return any(
            _titles_same_event(title, prev_title)
            or _share_policy_topic(title, prev_title)
            for prev_title in recent_titles
        )

    def policy_priority(item: dict) -> float:
        score = priority(item)
        if item.get("source_tier") == "official":
            score += 8.0
        if str(item.get("policy_note") or "").strip():
            score += 3.5
        if item.get("news_type") == "policy" or item.get("category_id") == "politics_policy":
            score += 3.0
        if is_recent_repeat(item):
            score -= 6.0
        return score

    policy_selected: list[dict] = []
    if policy_limit > 0:
        policy_pool = [
            item for item in news_items
            if is_policy_deep_candidate(item) and policy_priority(item) >= min_score
        ]
        policy_pool.sort(key=policy_priority, reverse=True)
        milestone_markers = ("生效", "正式", "签署", "发布", "通过", "实施", "落地", "裁定", "公布")

        def pick_policy_for_scope(target_scope: str | None, *, allow_recent: bool) -> dict | None:
            for item in policy_pool:
                if _is_duplicate_deep_item(item, policy_selected):
                    continue
                scope = classify_policy_scope(item)
                if target_scope and scope != target_scope:
                    continue
                if not allow_recent and is_recent_repeat(item):
                    continue
                if allow_recent and is_recent_repeat(item):
                    title_sum = str(item.get("title", "")) + str(item.get("summary", ""))
                    if not any(m in title_sum for m in milestone_markers):
                        continue
                tagged = dict(item)
                tagged["deep_track"] = "policy"
                tagged["policy_scope"] = scope
                return tagged
            return None

        for desired_scope in ("domestic", "global"):
            if len(policy_selected) >= policy_limit:
                break
            picked = pick_policy_for_scope(desired_scope, allow_recent=False)
            if picked is None:
                picked = pick_policy_for_scope(desired_scope, allow_recent=True)
            if picked is not None:
                policy_selected.append(picked)

        for allow_recent in (False, True):
            while len(policy_selected) < policy_limit:
                picked = pick_policy_for_scope(None, allow_recent=allow_recent)
                if picked is None:
                    break
                policy_selected.append(picked)

    ranked = sorted(news_items, key=priority, reverse=True)
    general_selected: list[dict] = []
    category_counts: dict[str, int] = {}
    for item in ranked:
        score = priority(item)
        if score < min_score:
            continue
        if _is_duplicate_deep_item(item, policy_selected + general_selected):
            continue
        category = item.get("category_id", "")
        if category_counts.get(category, 0) >= 2:
            continue
        tagged = dict(item)
        tagged.setdefault("deep_track", "general")
        tagged.setdefault("policy_scope", "")
        general_selected.append(tagged)
        category_counts[category] = category_counts.get(category, 0) + 1
        if len(general_selected) >= limit:
            break
    return general_selected + policy_selected


def build_deep_report_prompt(news_item: dict, related_context: str = "") -> str:
    is_policy_deep = news_item.get("deep_track") == "policy"
    policy_scope = str(news_item.get("policy_scope") or "")
    scope_label = {
        "domestic": "国内政策 / 产业法规",
        "global": "海外政策 / 央行 / 国际规则",
    }.get(policy_scope, "重大政策与监管")
    news_type = (
        "policy"
        if is_policy_deep
        else (
            news_item.get("news_type")
            or determine_news_type(
                news_item.get("category_id", ""),
                news_item.get("title", ""),
                news_item.get("summary", ""),
            )
        )
    )
    framework = "、".join(ANALYSIS_FRAMEWORKS[news_type])
    role_desc = (
        f"你是资深政策与产业研究员（专攻{scope_label}拆解）。只使用当前新闻及其公开素材，禁止补造未披露条款、生效日期、百分比、订单或企业关系。"
        if is_policy_deep
        else "你是严谨的产业研究员。只使用当前新闻及其公开素材，禁止补造事实、百分比、订单、公司关系或来源。"
    )
    policy_guidance = (
        f"""
# 政策专解专属字段（policy_breakdown，核心必写，零复述）
当前为【{scope_label}】专解，请额外输出 policy_breakdown 对象，帮助读者一眼看透政策真意图与落地节奏：
- policy_action（<=55字）：发布主体、文件/法案名与核心动作一句话定位。
- real_intent（<=65字）：政策表面表述背后，真正要解决的现实痛点或战略意图。
- rule_change（<=75字）：规则具体动了哪一刀（相比旧规收紧/放宽/新增了什么，素材未披露细则请明确标注）。
- execution_timeline（<=70字）：生效节点、配套细则进度以及最容易卡住的执行阻力。
- who_affected（<=75字）：直接受益与承压的行业或群体，以及对企业/普通人的实际传导。
"""
        if is_policy_deep
        else ""
    )
    policy_schema_snippet = (
        """  "policy_breakdown": {
    "policy_action": "发布主体、法案/文件与核心动作定位（<=55字）",
    "real_intent": "背后真正要解决的痛点或战略意图（<=65字）",
    "rule_change": "规则具体改了哪一刀（<=75字）",
    "execution_timeline": "生效节点与落地执行卡点（<=70字）",
    "who_affected": "直接受益/承压对象及切身传导（<=75字）"
  },
"""
        if is_policy_deep
        else ""
    )
    return f"""# Role
{role_desc}

# Language
所有面向读者的字段必须使用简体中文。必要的外国公司名、产品名或缩写可在简体中文
名称后用括号保留，但不得使用英文或繁体句子作为标题、解释或结论。

# News
新闻类型: {NEWS_TYPES[news_type]}
分析框架: {framework}
标题: {news_item.get("title", "")}
来源: {news_item.get("source_name", "")}
时间: {news_item.get("published_at", "发布时间未知")}
链接: {news_item.get("source_url", "")}
摘要: {news_item.get("summary", "")}
背景: {news_item.get("background", "")}
关键事实: {json.dumps(news_item.get("key_facts", []), ensure_ascii=False)}
来源类型: {news_item.get("source_type", "unknown")}
交叉验证: {news_item.get("verification_status", "single_source")}
来源证据: {json.dumps(news_item.get("source_evidence", []), ensure_ascii=False)}
公开正文节选: {news_item.get("source_excerpt", "")}
相关历史: {related_context or "暂无相关历史记录"}

以下 key_facts、background、scores 已经过初步提取，请在此基础上做逻辑推演和风险分析，
不要重复叙述事实。新闻摘要只用于定位事件，深度报告应补充因果链、约束条件、预期差、
反证与后续观察变量。

# 输出原则（按优先级）
1. independent_judgment 和 watch_metrics 是最高优先级，必须认真写。
   independent_judgment 第一句不超过 35 字，直接给判断；后面最多 3 条短理由，
   全文不超过 220 字。禁止用“本报告判断”“总体判断”开头。
   risks 最多 3 条，watch_metrics 最多 3 条；每条只讲一个变量，风险尽量不超过
   60 字、观察指标不超过 48 字。
   说人话：禁止“产能与技术双线爬坡”“政策加码”“兑现高端收入”等压缩行话；
   如果必须保留专业概念，紧跟一句“也就是说……”解释它意味着什么。
2. 风险分析必须具体，避免“存在不确定性”之类空泛表述。
3. 证据不足时，优先写清“目前无法判断的原因 + 需要观察的关键变量”，不要强行填充。
   面向读者的缺口说明统一写“公开材料未给出具体……”，禁止使用“素材未提供”
   “本次素材未提供”“模型未提供”或“交叉验证标记为needs_cross_check”。
4. 允许基于公开常识做合理推断，但必须在 claim_evidence 中标注为
   reasonable_inference，并说明推理依据和仍需核验之处。
5. 单一来源的重大政治、外交、企业或个人指控必须写明“单一来源、尚待独立核实”，
   并列出争议点，不得改写成已经证实的事实。

# 底层逻辑与通俗解读（运用第一性原理与费曼式清晰表达，但严禁在正文出现方法论术语）
- first_principles（底层逻辑拆解）：剥离情绪、立场口号和表面新闻热词，直接还原到最底层的物理规律、供需成本、资金账本或制度激励：
  - core_essence（<=55字）：这件事剥掉表面包装后，最底层的本质矛盾是什么？
  - hard_constraint（<=55字）：决定它能不能落地、不可绕开的硬约束/底线是什么？
  严禁直接照抄 independent_judgment 或 core_logic 原句。
- feynman_explanation（通俗解读，<=120字）：用克制、自然、成熟的日常汉语把这件事的来龙去脉和真实影响讲明白，
  不堆砌专业术语，严禁强行套用“就像班里学霸/做菜/买菜/开店”这类幼稚或生硬的比喻，末尾自然收束到真正要看什么。

{policy_guidance}# 字段边界与分工（严格零复述，控制篇幅）
- independent_judgment：先给不超过 35 字的一句话核心结论，再用“理由：一是…；二是…；三是…”列出 2 至 3 条最硬理由（全文<=200字）。
- core_logic（<=100字）：只拆解驱动事件演化的底层因果链与核心制约，严禁照抄 independent_judgment 的理由原句。
- expectation_gap（<=85字）：直接按“市场容易误以为……，但实际约束在于……”点破认知误区。
- business_value（<=85字）：只写谁受益、谁承压，以及对企业盈利或普通人成本/体验的直接影响。
- event_explanation（<=75字）：1 句简明交代时间、主体与核心动作。
- background（<=75字）：1 句交代历史脉络或行业前提，不重复 event_explanation。
- analysis_sections：从上面分析框架（{framework}）中只精选 2 至 3 个素材真正有干货支撑的维度深挖（每段<=120字），严禁复述前面字段；**素材未涉及的维度直接跳过，严禁为了凑框架写“公开材料未给出某某信息”的水段落**。
- trends：short_term / medium_term / long_term 每期 judgment 不超过 45 字、evidence 和 uncertainty 各不超过 35 字，给出真正随时间递进的推演，不重复上文。
只有企业商业新闻或科技突破新闻确实存在清晰上下游关系时，才可附加 industry_chain；
其他类型不得为了凑格式强行分析产业链。

# Enterprise & Evidence rules
企业只有在素材明确提到采购、供货、合作、订单时才可写为真实业务关系（actual_business）；
若只有行业关联，必须标注为 concept_only 并注明“概念关联（背景知识）”。
补充公开常识背景必须用括号注明“（背景知识，非本次素材直接支持）”。
claim_evidence 至少 3 项，classification 只能使用 verified_fact、public_support、
reasonable_inference、unverified；verified_fact 和 public_support 必须给出素材中的
evidence_urls，单一来源不得称为多源证实。
counter_evidence 必须列出相反事实、替代解释或“暂未发现相反证据”。
enterprise_roles 仅限真实商业企业或产业链参与公司；严禁把政府部门、监管机构、立法机构、
法院、军队、国家领导人或仅接受媒体采访的专家/研究机构填入 enterprise_roles 并标为 actual_business；
若新闻为纯政治、外交、安全或监管政策新闻且未涉及具体商业企业，enterprise_roles 请直接输出空数组 []。
financial_data 只能抄录素材中可直接核验的数字和统计时间，没有可核验数字时 financial_data 写“尚未核实”、
financial_status 写 not_available。
同一条缺失信息说明（例如“公开材料未给出具体条款”）在整份报告中最多提及 1 至 2 次，严禁在每个小节重复粘贴。
每项带数字的事实必须给出对应证据链接；没有证据就删除数字。禁止编造财务数字、利润率、订单金额或份额。
短中长期趋势（trends）必须给出依据和不确定性。区分事实、推断与预测，不得给买入、卖出、目标价或收益预测。

# Output JSON Schema
{{
  "event_explanation": "简明事件交代",
  "background": "背景脉络",
  "core_logic": "核心因果链与约束条件",
  "business_value": "实际商业或现实影响",
  "expectation_gap": "市场预期差",
  "independent_judgment": "不超过35字的首句核心判断。随后最多3条短理由，全文<=220字。",
  "first_principles": {{
    "core_essence": "剥离情绪表象后，这件事最底层的物理/经济/博弈本质（<=55字）",
    "hard_constraint": "决定走向、不可绕开的硬约束或底线（<=55字）"
  }},
  "feynman_explanation": "平实克制的通俗解读：零术语讲清核心机制与真实影响，不硬套幼稚比喻，末尾点明真正要看什么（<=120字）",
{policy_schema_snippet}  "risks": ["具体风险1（<=60字）", "具体风险2"],
  "watch_metrics": ["具体可验证指标1（<=48字）", "具体指标2"],
  "trends": {{
    "short_term": {{"judgment": "短期判断", "evidence": "依据", "uncertainty": "不确定性"}},
    "medium_term": {{"judgment": "中期判断", "evidence": "依据", "uncertainty": "不确定性"}},
    "long_term": {{"judgment": "长期判断", "evidence": "依据", "uncertainty": "不确定性"}}
  }},
  "analysis_sections": [
    {{"title": "精选框架维度1（素材有实料支撑）", "content": "不复述前面字段的深入拆解（<=120字）", "evidence_urls": ["来源链接"]}},
    {{"title": "精选框架维度2（素材有实料支撑）", "content": "深入拆解（<=120字）", "evidence_urls": ["来源链接"]}}
  ],
  "claim_evidence": [
    {{"claim": "核心论断", "classification": "verified_fact", "evidence_urls": ["来源链接"], "explanation": "依据说明"}}
  ],
  "counter_evidence": [
    {{"claim": "相反事实或替代解释", "explanation": "说明", "evidence_urls": []}}
  ],
  "enterprise_roles": [
    {{"company": "企业或机构名", "role": "链条位置", "relationship": "actual_business", "public_evidence": "公开依据", "financial_data": "尚未核实", "financial_status": "not_available", "evidence_urls": ["来源链接"]}}
  ]
}}

仅输出合法 JSON，不要输出 Markdown。"""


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
                max_tokens=7000,
            )
            report = normalize_deep_report(report, news_item)
            allowed_urls = {
                str(url)
                for url in [
                    news_item.get("source_url", ""),
                    *[
                        ref.get("source_url", "")
                        for ref in news_item.get("source_evidence", [])
                        if isinstance(ref, dict)
                    ],
                ]
                if url
            }
            errors = validate_deep_report(report, allowed_urls)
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


def _claim_classification(value) -> str:
    text = str(value or "").strip().lower()
    if text in {"verified_fact", "public_support", "reasonable_inference", "unverified"}:
        return text
    if any(marker in text for marker in ("已证实", "确认事实", "verified", "fact")):
        return "verified_fact"
    if any(marker in text for marker in ("公开", "支持", "public", "supported")):
        return "public_support"
    if any(marker in text for marker in ("推测", "推断", "inference")):
        return "reasonable_inference"
    return "unverified"


def _relationship_type(value) -> str:
    text = str(value or "").strip().lower()
    if text in {"actual_business", "concept_only", "unclear"}:
        return text
    if any(marker in text for marker in ("真实业务", "实际业务", "供应商", "客户", "订单", "actual")):
        return "actual_business"
    if any(marker in text for marker in ("概念", "关联", "concept")):
        return "concept_only"
    return "unclear"


def _string_list(value) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if item]
    if value:
        return [str(value)]
    return []


def _normalize_first_principles(value) -> dict:
    if isinstance(value, dict):
        essence = _trim_reader_text(
            value.get("core_essence")
            or value.get("essence")
            or value.get("root_cause")
            or "",
            75,
        )
        constraint = _trim_reader_text(
            value.get("hard_constraint")
            or value.get("constraint")
            or value.get("bottleneck")
            or "",
            75,
        )
        if essence or constraint:
            return {
                "core_essence": essence,
                "hard_constraint": constraint,
            }
        return {}
    if isinstance(value, str) and value.strip():
        return {
            "core_essence": _trim_reader_text(value, 110),
            "hard_constraint": "",
        }
    return {}


def _normalize_policy_breakdown(value) -> dict:
    if not isinstance(value, dict):
        return {}
    fields = (
        ("policy_action", 75),
        ("real_intent", 85),
        ("rule_change", 95),
        ("execution_timeline", 90),
        ("who_affected", 95),
    )
    cleaned: dict[str, str] = {}
    for key, limit in fields:
        text = _trim_reader_text(value.get(key), limit)
        if text:
            cleaned[key] = text
    return cleaned


def _normalize_feynman_text(value, *, limit: int = 150) -> str:
    if not isinstance(value, str):
        return ""
    text = _trim_reader_text(value, limit)
    return text


def normalize_deep_report(report: dict, news_item: dict) -> dict:
    normalized = dict(report)
    primary_url = str(news_item.get("source_url", ""))
    allowed_urls = [
        primary_url,
        *[
            str(ref.get("source_url", ""))
            for ref in news_item.get("source_evidence", [])
            if isinstance(ref, dict)
        ],
    ]
    default_urls = [url for url in allowed_urls if url][:1]

    claims = normalized.get("claim_evidence", [])
    if isinstance(claims, dict):
        claims = list(claims.values())
    normalized_claims = []
    for item in claims if isinstance(claims, list) else []:
        if isinstance(item, str):
            item = {"claim": item}
        if not isinstance(item, dict):
            continue
        claim = item.get("claim") or item.get("statement") or item.get("text")
        classification = _claim_classification(
            item.get("classification")
            or item.get("type")
            or item.get("evidence_type")
        )
        evidence_urls = _string_list(
            item.get("evidence_urls")
            or item.get("evidence_links")
            or item.get("urls")
            or item.get("source_urls")
        )
        if (
            classification in {"verified_fact", "public_support"}
            and not evidence_urls
        ):
            evidence_urls = list(default_urls)
        normalized_claims.append(
            {
                "claim": str(claim or "未提供结论"),
                "classification": classification,
                "evidence_urls": evidence_urls,
                "explanation": str(
                    item.get("explanation")
                    or item.get("reason")
                    or "尚未核实"
                ),
            }
        )
    normalized["claim_evidence"] = normalized_claims

    counters = normalized.get("counter_evidence", [])
    if isinstance(counters, dict):
        counters = [counters]
    normalized_counters = []
    for item in counters if isinstance(counters, list) else []:
        if isinstance(item, str):
            item = {"claim": item}
        if not isinstance(item, dict):
            continue
        normalized_counters.append(
            {
                "claim": str(
                    item.get("claim")
                    or item.get("counterpoint")
                    or item.get("point")
                    or "相反证据"
                ),
                "explanation": str(
                    item.get("explanation")
                    or item.get("reason")
                    or "尚未核实"
                ),
                "evidence_urls": _string_list(
                    item.get("evidence_urls")
                    or item.get("evidence_links")
                    or item.get("urls")
                    or item.get("source_urls")
                ),
            }
        )
    normalized["counter_evidence"] = normalized_counters

    winners = normalized.get("winners_losers", [])
    if isinstance(winners, list):
        normalized_winners = []
        for item in winners:
            if not isinstance(item, dict):
                continue
            row = dict(item)
            row["evidence_urls"] = _string_list(
                item.get("evidence_urls")
                or item.get("evidence_links")
                or item.get("urls")
                or item.get("source_urls")
            )
            if row.get("driven_by") == "actual_order" and not row["evidence_urls"]:
                row["evidence_urls"] = list(default_urls)
            normalized_winners.append(row)
        normalized["winners_losers"] = normalized_winners

    roles = normalized.get("enterprise_roles", [])
    if isinstance(roles, dict):
        roles = [roles]
    normalized_roles = []
    for item in roles if isinstance(roles, list) else []:
        if not isinstance(item, dict):
            continue
        company = (
            item.get("company")
            or item.get("name")
            or item.get("entity")
            or item.get("company_name")
            or item.get("organization")
            or item.get("institution")
            or item.get("company_or_institution")
            or item.get("subject")
        )
        if not company:
            continue
        relationship = _relationship_type(
            item.get("relationship")
            or item.get("relation")
            or item.get("business_relation")
            or item.get("business_relationship")
            or item.get("relationship_type")
        )
        evidence_urls = _string_list(
            item.get("evidence_urls")
            or item.get("evidence_links")
            or item.get("urls")
            or item.get("source_urls")
        )
        if relationship == "actual_business" and not evidence_urls:
            evidence_urls = list(default_urls)
        financial_data = str(
            item.get("financial_data")
            or item.get("public_financial_data")
            or item.get("financial_information")
            or item.get("financials")
            or item.get("financials_note")
            or "尚未核实"
        )
        financial_status = item.get("financial_status") or item.get("financial_verification")
        if financial_status not in {"supported", "not_available"}:
            financial_status = (
                "supported"
                if any(marker in financial_data for marker in ("亿元", "万元", "%", "％"))
                and evidence_urls
                else "not_available"
            )
        public_evidence = str(
            item.get("public_evidence")
            or item.get("business_evidence")
            or item.get("evidence")
            or item.get("business_relation")
            or item.get("public_basis")
            or item.get("basis")
            or "尚未核实"
        )
        if relationship == "concept_only" and "概念关联" not in public_evidence:
            public_evidence = f"概念关联（背景知识）：{public_evidence}"
        normalized_roles.append(
            {
                "company": str(company),
                "role": str(item.get("role") or item.get("position") or "链条位置未说明"),
                "relationship": relationship,
                "public_evidence": public_evidence,
                "financial_data": financial_data,
                "financial_status": financial_status,
                "evidence_urls": evidence_urls,
            }
        )
    normalized["enterprise_roles"] = normalized_roles
    def _is_filler_section(sec: dict) -> bool:
        t = str(sec.get("title", "")).strip()
        c = str(sec.get("content", "")).strip()
        if any(m in t for m in ("公开材料未给出", "未给出", "信息不足")):
            return True
        return c.startswith(("公开材料未给出", "公开材料没有披露", "目前无法判断", "尚未核实"))

    sections = normalized.get("analysis_sections", [])
    normalized_sections = []
    if isinstance(sections, list):
        for section in sections:
            if not isinstance(section, dict):
                continue
            normalized_sections.append(
                {
                    "title": normalize_simplified_text(section.get("title", "分析")),
                    "content": normalize_simplified_text(
                        section.get("content", "尚未核实")
                    ),
                    "evidence_urls": _string_list(
                        section.get("evidence_urls")
                        or section.get("source_urls")
                    ),
                }
            )
    substantive_sections = [
        sec for sec in normalized_sections if not _is_filler_section(sec)
    ]
    if len(substantive_sections) >= 2:
        normalized_sections = substantive_sections[:4]
    elif len(normalized_sections) < 2:
        news_type = news_item.get("news_type", "society")
        framework = ANALYSIS_FRAMEWORKS.get(news_type, ANALYSIS_FRAMEWORKS["society"])
        candidates = [
            normalized.get("core_logic", ""),
            normalized.get("business_value", ""),
            normalized.get("expectation_gap", ""),
            normalized.get("independent_judgment", ""),
            normalized.get("event_explanation", ""),
        ]
        for index, title in enumerate(framework[:2]):
            if len(normalized_sections) >= 2:
                break
            content = str(candidates[index] or "尚未核实")
            normalized_sections.append(
                {
                    "title": f"{title}：{content[:30]}",
                    "content": content,
                    "evidence_urls": list(default_urls),
                }
            )
    normalized["analysis_sections"] = normalized_sections[:4]

    for field in (
        "event_explanation",
        "background",
        "core_logic",
        "business_value",
        "expectation_gap",
    ):
        if field in normalized:
            normalized[field] = normalize_simplified_text(
                normalized.get(field, "")
            )
    normalized["independent_judgment"] = _bounded_reader_paragraph(
        normalized.get("independent_judgment", ""),
        max_sentences=4,
        max_chars=220,
    )
    normalized["risks"] = _reader_list(
        normalized.get("risks", []),
        limit=3,
        item_limit=60,
    )
    normalized["watch_metrics"] = _reader_list(
        normalized.get("watch_metrics", []),
        limit=3,
        item_limit=48,
    )
    fp = _normalize_first_principles(normalized.get("first_principles"))
    if fp:
        normalized["first_principles"] = fp
    elif "first_principles" in normalized:
        normalized.pop("first_principles", None)
    feynman = _normalize_feynman_text(
        normalized.get("feynman_explanation"),
        limit=150,
    )
    if feynman:
        normalized["feynman_explanation"] = feynman
    elif "feynman_explanation" in normalized:
        normalized.pop("feynman_explanation", None)
    policy_bd = _normalize_policy_breakdown(normalized.get("policy_breakdown"))
    if policy_bd:
        normalized["policy_breakdown"] = policy_bd
    elif "policy_breakdown" in normalized:
        normalized.pop("policy_breakdown", None)
    return _normalize_content_tree(normalized)


def generate_period_review(period_key: str, period_summary: dict) -> dict:
    label = period_summary.get("label", period_key)
    compact = {
        "period": label,
        "start_date": period_summary.get("start_date", ""),
        "end_date": period_summary.get("end_date", ""),
        "days_count": period_summary.get("days_count", 0),
        "domain_distribution": period_summary.get("domain_distribution", [])[:5],
        "recurring_threads": [
            {
                "theme": t.get("theme"),
                "days": t.get("days_count"),
                "trajectory": t.get("trajectory", []),
            }
            for t in (period_summary.get("recurring_threads") or [])[:5]
        ],
        "milestones": [
            {"date": m.get("date"), "tag": m.get("tag"), "title": m.get("title"), "delta": m.get("delta")}
            for m in (period_summary.get("milestones") or [])[:10]
        ],
    }
    prompt = f"""你是宏观策略研究员，请基于下面真实归档的【{label}】热点与政策轨迹，提炼一份帮助普通人建立周期感与宏观思维的复盘 JSON。
严禁编造未出现的事实、数字或政策文件，只基于下面归档记录做结构性提炼。

# 核心要求
1. macro_thesis（<=65字）：一句话点破这一周期（{label}）真正的主线基调，而非零散新闻罗列。
2. first_principles_shift（底层结构视角，运用第一性原理但正文不提术语）：
   - core_essence（<=60字）：跳出每天波动，这个周期背后底层供需、政策或技术范式在发生什么结构变化？
   - hard_constraint（<=60字）：制约这一主线演化的不可绕开硬约束是什么？
3. feynman_summary（通俗解读，<=130字）：用克制平实的成年人日常汉语把这一周期的宏观主线和传导逻辑讲清楚，零行话堆砌，严禁强行套用“就像班里学霸/发新文具/做菜”这类幼稚生硬的比喻，末尾自然落到下一阶段最该盯住的变量。
4. watch_horizon：2 至 3 条下一周期最值得跟踪的拐点信号（每条<=45字）。

# 周期归档素材
{json.dumps(compact, ensure_ascii=False)}

# Output JSON
{{
  "macro_thesis": "一句话周期主线总判断（<=65字）",
  "first_principles_shift": {{
    "core_essence": "底层结构变化（<=60字）",
    "hard_constraint": "关键硬约束（<=60字）"
  }},
  "feynman_summary": "平实克制的通俗周期总结，不硬套幼稚比喻（<=130字）",
  "watch_horizon": ["下一周期拐点信号1", "下一周期拐点信号2"]
}}

仅输出合法 JSON，不要输出 Markdown。"""
    result = call_deepseek_json(
        [{"role": "user", "content": prompt}],
        retries=0,
        max_tokens=1200,
    )
    if not isinstance(result, dict) or not result.get("macro_thesis"):
        return {}
    return _normalize_content_tree(
        {
            "macro_thesis": _trim_reader_text(result.get("macro_thesis"), 80),
            "first_principles_shift": _normalize_first_principles(
                result.get("first_principles_shift")
            ),
            "feynman_summary": _normalize_feynman_text(
                result.get("feynman_summary"),
                limit=160,
            ),
            "watch_horizon": _reader_list(
                result.get("watch_horizon", []),
                limit=3,
                item_limit=55,
            ),
        }
    )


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
