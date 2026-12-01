#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Canonical content contracts for the daily intelligence pipeline."""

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
    "industry_chain",
    "winners_losers",
    "business_value",
    "expectation_gap",
    "risks",
    "trends",
    "watch_metrics",
    "independent_judgment",
)


def _valid_http_url(value: str) -> bool:
    parsed = urlparse(str(value or ""))
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def validate_news_item(item: dict) -> list[str]:
    errors: list[str] = []
    if item.get("category_id") not in CATEGORY_BY_ID:
        errors.append("category_id is not canonical")
    if not item.get("title"):
        errors.append("title is required")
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
    return errors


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
    return errors


def validate_deep_report(report: dict) -> list[str]:
    errors: list[str] = []
    for field in DEEP_REPORT_FIELDS:
        if field not in report:
            errors.append(f"{field} is required")

    chain = report.get("industry_chain", {})
    if not isinstance(chain, dict):
        errors.append("industry_chain must be an object")
    else:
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
    return errors


def validate_brief(data: dict) -> list[str]:
    errors: list[str] = []
    news_items = data.get("news_items", [])
    if not isinstance(news_items, list):
        return ["news_items must be a list"]
    if not 20 <= len(news_items) <= 25:
        errors.append("news_items must contain 20-25 items")
    if len({item.get("source_url") for item in news_items}) != len(news_items):
        errors.append("news_items source URLs must be unique")
    for item in news_items:
        errors.extend(
            f"{item.get('id', 'unknown')}: {message}"
            for message in validate_news_item(item)
        )

    deep_reports = data.get("deep_reports", [])
    if not isinstance(deep_reports, list) or len(deep_reports) != 5:
        errors.append("deep_reports must contain exactly 5 items")
    else:
        for report in deep_reports:
            if report.get("status") == "failed":
                continue
            errors.extend(validate_deep_report(report))
    return errors
