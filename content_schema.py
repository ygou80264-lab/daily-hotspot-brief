#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Canonical content contracts for the daily intelligence pipeline."""

import re
from urllib.parse import urlparse


CATEGORIES = (
    {"id": "politics_policy", "name": "国内政治与政策"},
    {"id": "world", "name": "国际局势"},
    {"id": "macro", "name": "宏观经济"},
    {"id": "finance", "name": "财经与金融"},
    {"id": "tech_ai", "name": "科技与人工智能"},
    {"id": "business_industry", "name": "商业与产业"},
    {"id": "energy", "name": "能源与新能源"},
    {"id": "space_defense", "name": "航天与国防科技"},
    {"id": "society", "name": "社会民生"},
    {"id": "health_education", "name": "医疗与教育"},
    {"id": "environment", "name": "环境与自然"},
)

CATEGORY_BY_ID = {item["id"]: item for item in CATEGORIES}

CORE_PRIORITY_CATEGORIES = {
    "tech_ai",
    "macro",
    "finance",
    "business_industry",
    "energy",
    "world",
    "politics_policy",
}

CATEGORY_PRIORITY_BONUS = {
    "tech_ai": 15,
    "macro": 14,
    "finance": 14,
    "business_industry": 13,
    "energy": 12,
    "world": 12,
    "politics_policy": 12,
    "space_defense": 0,
    "society": -10,
    "health_education": -10,
    "environment": -10,
}


def category_priority_bonus(category_id: str) -> int:
    return CATEGORY_PRIORITY_BONUS.get(str(category_id or ""), 0)

NEWS_TYPES = {
    "policy": "政策新闻",
    "business": "企业商业新闻",
    "technology": "科技突破新闻",
    "international": "国际政治新闻",
    "finance": "财经金融新闻",
    "society": "社会民生新闻",
}

ANALYSIS_FRAMEWORKS = {
    "policy": ("政策目标", "执行机制", "资金来源", "落地进度", "约束与偏差"),
    "business": ("商业模式", "订单与客户", "财务质量", "竞争格局", "经营风险"),
    "technology": ("技术原理", "成熟度", "性能瓶颈", "商业化路径", "替代与风险"),
    "international": ("各方利益", "谈判筹码", "约束条件", "升级风险", "外交影响"),
    "finance": ("价格与资金", "宏观驱动", "市场结构", "传导路径", "金融风险"),
    "society": ("受影响群体", "公共服务", "执行成本", "公平性", "现实约束"),
}

SCORE_FIELDS = (
    "news_importance",
    "reliability",
    "long_term_impact",
    "business_value",
    "follow_up_value",
)

DEEP_REPORT_FIELDS = (
    "event_explanation",
    "background",
    "core_logic",
    "business_value",
    "expectation_gap",
    "risks",
    "trends",
    "watch_metrics",
    "independent_judgment",
    "analysis_sections",
    "claim_evidence",
    "counter_evidence",
    "enterprise_roles",
)

CLAIM_CLASSIFICATIONS = {
    "verified_fact",
    "public_support",
    "reasonable_inference",
    "unverified",
}

ENTERPRISE_RELATIONSHIPS = {
    "actual_business",
    "concept_only",
    "unclear",
}

FINANCIAL_STATUSES = {"supported", "not_available"}


def _valid_http_url(value: str) -> bool:
    parsed = urlparse(str(value or ""))
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def validate_news_item(item: dict) -> list[str]:
    errors: list[str] = []
    if item.get("category_id") not in CATEGORY_BY_ID:
        errors.append("category_id is not canonical")
    if not item.get("title"):
        errors.append("title is required")
    elif len(re.findall(r"[\u4e00-\u9fff]", str(item.get("title", "")))) < 2:
        errors.append("title must be Simplified Chinese")
    if not item.get("source_name"):
        errors.append("source_name is required")
    if not _valid_http_url(item.get("source_url", "")):
        errors.append("source_url must be an http(s) URL")
    if not item.get("summary"):
        errors.append("summary is required")

    scores = item.get("scores", {})
    for field in SCORE_FIELDS:
        value = scores.get(field)
        if not isinstance(value, int) or not 0 <= value <= 10:
            errors.append(f"{field} must be integer 0-10")

    if not isinstance(item.get("key_facts", []), list):
        errors.append("key_facts must be a list")
    labels = item.get("content_labels", {})
    if not isinstance(labels, dict):
        errors.append("content_labels must be an object")
    for field in ("facts", "inferences", "forecasts", "unverified"):
        if not isinstance(labels.get(field, []), list):
            errors.append(f"content_labels.{field} must be a list")
    if not isinstance(item.get("source_evidence", []), list):
        errors.append("source_evidence must be a list")
    if item.get("verification_status", "single_source") not in {
        "single_source",
        "multi_source",
        "needs_cross_check",
    }:
        errors.append("verification_status is invalid")
    return errors


def _match_news_type_keywords(text: str) -> str | None:
    lowered = (text or "").lower()
    if any(
        marker in lowered
        for marker in (
            "国务院",
            "政策",
            "监管",
            "通知",
            "意见",
            "条例",
            "规划",
            "法案",
            "立法",
            "草案",
            "征求意见",
            "安全法",
            "禁令",
            "出口管制",
            "管制",
            "关税",
            "修例",
            "强制通报",
            "新年贺词",
            "贺词",
            "呼吁暂停",
            "国补",
            "以旧换新",
            "补贴新规",
        )
    ):
        return "policy"
    if any(
        marker in lowered
        for marker in (
            "巴菲特",
            "股价",
            "股市",
            "基金",
            "债券",
            "收益率",
            "利率",
            "估值",
            "投资界",
        )
    ):
        return "finance"
    if any(
        marker in lowered
        for marker in (
            "财报",
            "营收",
            "订单",
            "客户",
            "合作",
            "并购",
            "利润",
            "央企",
            "集团",
        )
    ):
        return "business"
    if any(
        marker in lowered
        for marker in (
            "模型",
            "芯片",
            "半导体",
            "操作系统",
            "卫星",
            "火箭",
            "算法",
            "机器人",
            "人工智能",
            "技术",
            "试验",
        )
    ):
        return "technology"
    if any(
        marker in lowered
        for marker in ("外交", "制裁", "战争", "会谈", "峰会", "军事", "使馆")
    ):
        return "international"
    return None


def determine_news_type(
    category_id: str,
    title: str = "",
    summary: str = "",
) -> str:
    by_title = _match_news_type_keywords(title)
    if by_title:
        return by_title
    by_category = {
        "politics_policy": "policy",
        "world": "international",
        "macro": "finance",
        "finance": "finance",
        "tech_ai": "technology",
        "business_industry": "business",
        "energy": "business",
        "space_defense": "technology",
        "society": "society",
        "health_education": "society",
        "environment": "society",
    }.get(category_id)
    if by_category:
        return by_category
    return _match_news_type_keywords(summary) or "society"
    




def validate_news_provenance(
    news_items: list[dict],
    allowed_source_urls: set[str],
) -> list[str]:
    """Reject model output that points outside the collected source set."""
    errors: list[str] = []
    seen_ids: set[str] = set()
    for item in news_items:
        item_id = str(item.get("id", "unknown"))
        if item_id in seen_ids:
            errors.append(f"{item_id}: duplicate news id")
        seen_ids.add(item_id)

        source_url = str(item.get("source_url", ""))
        if source_url not in allowed_source_urls:
            errors.append(
                f"{item_id}: source_url is not present in collected sources"
            )

        for fact in item.get("key_facts", []):
            if not isinstance(fact, dict):
                continue
            fact_url = str(fact.get("source_url", ""))
            if fact_url and fact_url not in allowed_source_urls:
                errors.append(
                    f"{item_id}: key fact source_url is not present in collected sources"
                )
        for ref in item.get("source_evidence", []):
            if not isinstance(ref, dict):
                continue
            evidence_url = str(ref.get("source_url", ""))
            if evidence_url and evidence_url not in allowed_source_urls:
                errors.append(
                    f"{item_id}: source evidence URL is not present in collected sources"
                )
    return errors


def validate_deep_report(
    report: dict,
    allowed_source_urls: set[str] | None = None,
) -> list[str]:
    errors: list[str] = []
    for field in DEEP_REPORT_FIELDS:
        if field not in report:
            errors.append(f"{field} is required")

    chain = report.get("industry_chain", {})
    if chain and not isinstance(chain, dict):
        errors.append("industry_chain must be an object")
    elif isinstance(chain, dict) and chain:
        for field in ("upstream", "midstream", "downstream"):
            if not chain.get(field):
                errors.append(f"industry_chain.{field} is required")

    trends = report.get("trends", {})
    if not isinstance(trends, dict):
        errors.append("trends must be an object")
    else:
        for field in ("short_term", "medium_term", "long_term"):
            trend = trends.get(field, {})
            if not isinstance(trend, dict):
                errors.append(f"trends.{field} must be an object")
                continue
            if not trend.get("judgment"):
                errors.append(f"{field.replace('_', '-')} judgment is required")
            if not trend.get("evidence"):
                errors.append(f"{field.replace('_', '-')} evidence is required")
            if not trend.get("uncertainty"):
                errors.append(
                    f"{field.replace('_', '-')} uncertainty is required"
                )

    claims = report.get("claim_evidence", [])
    if not isinstance(claims, list) or not claims:
        errors.append("claim_evidence must be a non-empty list")
    else:
        for index, claim in enumerate(claims):
            if not isinstance(claim, dict):
                errors.append(f"claim_evidence[{index}] must be an object")
                continue
            if not claim.get("claim"):
                errors.append(f"claim_evidence[{index}].claim is required")
            classification = claim.get("classification")
            if classification not in CLAIM_CLASSIFICATIONS:
                errors.append(
                    f"claim_evidence[{index}].classification is invalid"
                )
            evidence_urls = claim.get("evidence_urls", [])
            if not isinstance(evidence_urls, list):
                errors.append(
                    f"claim_evidence[{index}].evidence_urls must be a list"
                )
                evidence_urls = []
            if classification in {"verified_fact", "public_support"} and not evidence_urls:
                errors.append(
                    f"claim_evidence[{index}] requires evidence_urls"
                )
            errors.extend(
                f"claim_evidence[{index}] evidence URL is not present in collected sources: {url}"
                for url in evidence_urls
                if allowed_source_urls is not None and str(url) not in allowed_source_urls
            )

    sections = report.get("analysis_sections", [])
    if not isinstance(sections, list) or len(sections) < 2:
        errors.append("analysis_sections must contain at least 2 items")
    else:
        for index, section in enumerate(sections):
            if not isinstance(section, dict):
                errors.append(f"analysis_sections[{index}] must be an object")
                continue
            if not section.get("title"):
                errors.append(f"analysis_sections[{index}].title is required")
            if not section.get("content"):
                errors.append(f"analysis_sections[{index}].content is required")
            urls = section.get("evidence_urls", [])
            if not isinstance(urls, list):
                errors.append(
                    f"analysis_sections[{index}].evidence_urls must be a list"
                )
                urls = []
            if re.search(r"\d", str(section.get("content", ""))) and not urls:
                errors.append(
                    f"analysis_sections[{index}] numeric claim requires evidence_urls"
                )
            errors.extend(
                f"analysis section evidence URL is not present in collected sources: {url}"
                for url in urls
                if allowed_source_urls is not None and str(url) not in allowed_source_urls
            )

    counter_evidence = report.get("counter_evidence", [])
    if not isinstance(counter_evidence, list):
        errors.append("counter_evidence must be a list")
    else:
        for index, item in enumerate(counter_evidence):
            if not isinstance(item, dict):
                errors.append(f"counter_evidence[{index}] must be an object")
                continue
            if not item.get("claim"):
                errors.append(f"counter_evidence[{index}].claim is required")
            if not item.get("explanation"):
                errors.append(
                    f"counter_evidence[{index}].explanation is required"
                )
            evidence_urls = item.get("evidence_urls", [])
            if not isinstance(evidence_urls, list):
                errors.append(
                    f"counter_evidence[{index}].evidence_urls must be a list"
                )
                evidence_urls = []
            errors.extend(
                f"counter_evidence[{index}] evidence URL is not present in collected sources: {url}"
                for url in evidence_urls
                if allowed_source_urls is not None and str(url) not in allowed_source_urls
            )

    winners = report.get("winners_losers", [])
    if isinstance(winners, list):
        for index, item in enumerate(winners):
            if not isinstance(item, dict):
                errors.append(f"winners_losers[{index}] must be an object")
                continue
            evidence_urls = item.get("evidence_urls", [])
            if not isinstance(evidence_urls, list):
                errors.append(
                    f"winners_losers[{index}].evidence_urls must be a list"
                )
                evidence_urls = []
            errors.extend(
                f"winner evidence URL is not present in collected sources: {url}"
                for url in evidence_urls
                if allowed_source_urls is not None and str(url) not in allowed_source_urls
            )

    roles = report.get("enterprise_roles", [])
    if not isinstance(roles, list):
        errors.append("enterprise_roles must be a list")
    else:
        for index, role in enumerate(roles):
            if not isinstance(role, dict):
                errors.append(f"enterprise_roles[{index}] must be an object")
                continue
            if not role.get("company"):
                errors.append(f"enterprise_roles[{index}].company is required")
            if role.get("relationship") not in ENTERPRISE_RELATIONSHIPS:
                errors.append(
                    f"enterprise_roles[{index}].relationship is invalid"
                )
            if role.get("financial_status") not in FINANCIAL_STATUSES:
                errors.append(
                    f"enterprise_roles[{index}].financial_status is invalid"
                )
            evidence_urls = role.get("evidence_urls", [])
            if not isinstance(evidence_urls, list):
                errors.append(
                    f"enterprise_roles[{index}].evidence_urls must be a list"
                )
                evidence_urls = []
            if role.get("relationship") == "actual_business" and not evidence_urls:
                errors.append(
                    f"enterprise_roles[{index}] actual_business requires evidence_urls"
                )
            errors.extend(
                f"enterprise_roles[{index}] evidence URL is not present in collected sources: {url}"
                for url in evidence_urls
                if allowed_source_urls is not None and str(url) not in allowed_source_urls
            )
    fp = report.get("first_principles")
    if fp is not None and not isinstance(fp, (dict, str)):
        errors.append("first_principles must be an object or string")
    feynman = report.get("feynman_explanation")
    if feynman is not None and not isinstance(feynman, str):
        errors.append("feynman_explanation must be a string")
    return errors


def validate_industry_chain(
    chain: dict,
    allowed_source_urls: set[str] | None = None,
) -> list[str]:
    errors: list[str] = []
    if not isinstance(chain, dict) or not chain:
        return errors
    if not chain.get("chain_name"):
        errors.append("industry_chain.chain_name is required")
    nodes = chain.get("core_nodes", [])
    if not isinstance(nodes, list) or not nodes:
        errors.append("industry_chain.core_nodes must be non-empty")
        return errors
    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            errors.append(f"industry_chain.core_nodes[{index}] must be an object")
            continue
        if not node.get("business_evidence"):
            errors.append(
                f"industry_chain.core_nodes[{index}].business_evidence is required"
            )
        urls = node.get("evidence_urls", [])
        if not isinstance(urls, list):
            errors.append(
                f"industry_chain.core_nodes[{index}].evidence_urls must be a list"
            )
            continue
        errors.extend(
            f"industry_chain.core_nodes[{index}] evidence URL is not present in collected sources: {url}"
            for url in urls
            if allowed_source_urls is not None and str(url) not in allowed_source_urls
        )
    fp = chain.get("first_principles")
    if fp is not None and not isinstance(fp, (dict, str)):
        errors.append("industry_chain.first_principles must be an object or string")
    feynman = chain.get("feynman_explanation")
    if feynman is not None and not isinstance(feynman, str):
        errors.append("industry_chain.feynman_explanation must be a string")
    answer = chain.get("self_test_answer")
    if answer is not None and not isinstance(answer, str):
        errors.append("industry_chain.self_test_answer must be a string")
    return errors


def validate_brief(data: dict) -> list[str]:
    errors: list[str] = []
    if data.get("timezone") != "Asia/Shanghai":
        errors.append("timezone must be Asia/Shanghai")
    news_items = data.get("news_items", [])
    if not isinstance(news_items, list):
        return ["news_items must be a list"]
    if not (10 <= len(news_items) <= 25):
        errors.append("news_items must contain between 10 and 25 items")
    if len({item.get("source_url") for item in news_items}) != len(news_items):
        errors.append("news_items source URLs must be unique")
    if len({item.get("id") for item in news_items}) != len(news_items):
        errors.append("news item ids must be unique")
    for item in news_items:
        errors.extend(
            f"{item.get('id', 'unknown')}: {message}"
            for message in validate_news_item(item)
        )

    sections = data.get("sections", [])
    if not isinstance(sections, list):
        errors.append("sections must be a list")
    else:
        section_items = []
        for section in sections:
            if not isinstance(section, dict):
                errors.append("each section must be an object")
                continue
            if section.get("id") not in CATEGORY_BY_ID:
                errors.append("section id is not canonical")
            items = section.get("items", [])
            if not isinstance(items, list):
                errors.append("section items must be a list")
                continue
            section_items.extend(items)
        if len(section_items) != len(news_items):
            errors.append("section item count must match news_items")

    allowed_by_news_id: dict[str, set[str]] = {}
    all_allowed_urls: set[str] = set()
    for item in news_items:
        urls = {
            str(item.get("source_url", "")),
            *[
                str(ref.get("source_url", ""))
                for ref in item.get("source_evidence", [])
                if isinstance(ref, dict)
            ],
            *[
                str(fact.get("source_url", ""))
                for fact in item.get("key_facts", [])
                if isinstance(fact, dict)
            ],
        }
        allowed_by_news_id[str(item.get("id", ""))] = {
            url for url in urls if url
        }
        all_allowed_urls.update(urls)

    chain_errors = validate_industry_chain(
        data.get("industry_chain", {}),
        all_allowed_urls,
    )
    errors.extend(chain_errors)

    deep_reports = data.get("deep_reports", [])
    if not isinstance(deep_reports, list) or len(deep_reports) > 5:
        errors.append("deep_reports must contain at most 5 items")
    else:
        for report in deep_reports:
            if report.get("status") == "failed":
                continue
            allowed = allowed_by_news_id.get(
                str(report.get("news_id", "")),
                set(),
            )
            errors.extend(validate_deep_report(report, allowed))
    return errors
