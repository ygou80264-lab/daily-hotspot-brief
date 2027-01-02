#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Daily intelligence pipeline: collect, structure, analyze, and archive."""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import ai_analysis
import history_store
import news_sources
import period_digest
from content_schema import (
    ANALYSIS_FRAMEWORKS,
    CATEGORIES,
    CATEGORY_BY_ID,
    NEWS_TYPES,
    determine_news_type,
    validate_brief,
    validate_news_provenance,
)


SHANGHAI_TZ = timezone(timedelta(hours=8))


def normalize_news_items(data: dict, trusted_items=None) -> list[dict]:
    trusted_by_url = (
        {item.source_url: item for item in trusted_items}
        if trusted_items
        else {}
    )
    items = []
    for index, raw in enumerate(data.get("news_items", []), start=1):
        if not isinstance(raw, dict):
            continue
        category = CATEGORY_BY_ID.get(raw.get("category_id"), CATEGORIES[-1])
        source_url = raw.get("source_url") or raw.get("url", "")
        trusted = trusted_by_url.get(source_url)
        item = dict(raw)
        item["category_id"] = category["id"]
        item["category_name"] = category["name"]
        item["id"] = (
            news_sources.stable_news_id(trusted)
            if trusted
            else item.get("id") or f"{category['id']}-{index:02d}"
        )
        item["source_url"] = source_url
        if trusted:
            item["source_name"] = trusted.source_name
            item["published_at"] = trusted.published_at
            item["source_tier"] = trusted.source_tier
            evidence_refs = list(trusted.source_evidence or ())
            seen_evidence_urls = {ref.source_url for ref in evidence_refs}
            for merged_url in raw.get("merged_source_urls", []):
                merged_item = trusted_by_url.get(merged_url)
                if merged_item is None:
                    continue
                for ref in merged_item.source_evidence or ():
                    if ref.source_url in seen_evidence_urls:
                        continue
                    evidence_refs.append(ref)
                    seen_evidence_urls.add(ref.source_url)
            source_evidence = tuple(evidence_refs)
            evidence_payload = [asdict(ref) for ref in source_evidence]
            item["source_evidence"] = evidence_payload
            item["source_type"] = trusted.report_type
            item["feed_url"] = trusted.feed_url
            item["corroboration_count"] = max(1, len(evidence_payload))
            item["verification_status"] = (
                "multi_source"
                if len(
                    {
                        news_sources.source_family(ref["source_name"])
                        for ref in evidence_payload
                    }
                ) >= 2
                else "single_source"
            )
            item["source_excerpt"] = trusted.content_text[:6000]
        else:
            item["published_at"] = item.get("published_at") or "发布时间未知"
            item.setdefault("source_evidence", [])
            item.setdefault("source_type", "unknown")
            item.setdefault("corroboration_count", 1)
            item.setdefault("verification_status", "single_source")
            item.setdefault("source_excerpt", "")
        item["published_at_label"] = _published_label(item["published_at"])
        item["url"] = source_url
        item["impact"] = item.get("impact") or item.get("importance_analysis", "")
        news_type = determine_news_type(
            item["category_id"],
            item.get("title", ""),
            item.get("summary", ""),
        )
        item["news_type"] = news_type
        item["news_type_label"] = NEWS_TYPES[news_type]
        item["analysis_framework"] = list(ANALYSIS_FRAMEWORKS[news_type])
        major = int(item.get("scores", {}).get("news_importance", 0)) >= 8
        if major and item.get("verification_status") == "single_source":
            item["verification_status"] = "needs_cross_check"
        tier_score = {
            "official": 9,
            "mainstream": 7,
            "vertical": 5,
            "unknown": 3,
        }.get(item.get("source_tier", "unknown"), 3)
        completeness_fields = (
            item.get("summary"),
            item.get("background"),
            item.get("key_facts"),
            item.get("importance_analysis"),
            item.get("impact_scope"),
            item.get("outlook"),
        )
        completeness = min(
            10,
            2 + sum(bool(value) for value in completeness_fields),
        )
        verification = (
            9 if item.get("verification_status") == "multi_source"
            else 6 if item.get("verification_status") == "single_source"
            else 4
        )
        analysis_value = round(
            (
                int(item.get("scores", {}).get("long_term_impact", 0))
                + int(item.get("scores", {}).get("business_value", 0))
                + int(item.get("scores", {}).get("follow_up_value", 0))
            ) / 3
        )
        item["quality_scores"] = {
            "source_reliability": tier_score,
            "information_completeness": completeness,
            "fact_verification": verification,
            "analysis_value": analysis_value,
        }
        normalized_facts = []
        for raw_fact in item.get("key_facts", []):
            if not isinstance(raw_fact, dict):
                continue
            fact = dict(raw_fact)
            fact_url = str(fact.get("source_url") or source_url)
            fact_trusted = trusted_by_url.get(fact_url)
            source_item = fact_trusted or trusted
            fact["source_url"] = fact_url
            if source_item:
                fact["source_name"] = source_item.source_name
                fact["published_at"] = source_item.published_at
                fact["published_at_label"] = _published_label(
                    source_item.published_at
                )
            else:
                fact["source_name"] = fact.get("source_name") or item.get(
                    "source_name",
                    "",
                )
                fact["published_at_label"] = item.get(
                    "published_at_label",
                    "发布时间未知",
                )
            time_basis = str(fact.get("time_basis", "")).strip()
            if not time_basis or time_basis in {"尚未核实", "发布时间未知"}:
                time_basis = fact["published_at_label"]
            fact["time_basis"] = time_basis
            normalized_facts.append(fact)
        item["key_facts"] = normalized_facts
        item.setdefault(
            "content_labels",
            {"facts": [], "inferences": [], "forecasts": [], "unverified": []},
        )
        items.append(item)
    return items


def _published_label(value: str) -> str:
    if not value or value == "发布时间未知":
        return "发布时间未知"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return value


def attach_link_health(news_items: list[dict]) -> list[dict]:
    if not news_items:
        return []

    def check(item):
        checked = dict(item)
        checked["link_health"] = news_sources.probe_link(
            str(item.get("source_url", ""))
        )
        return checked

    with ThreadPoolExecutor(max_workers=min(8, len(news_items))) as executor:
        return list(executor.map(check, news_items))


def compatibility_sections(news_items: list[dict]) -> list[dict]:
    sections = []
    for category in CATEGORIES:
        items = [
            item for item in news_items
            if item.get("category_id") == category["id"]
        ]
        if items:
            sections.append(
                {
                    "id": category["id"],
                    "name": category["name"],
                    "items": items,
                }
            )
    return sections


def build_history_context(
    history_dir: Path,
    deep_reports: list[dict],
) -> list[dict]:
    followups = []
    for report in deep_reports:
        if report.get("status") == "failed":
            continue
        current = {
            "title": report.get("title", ""),
            "source_url": report.get("source_url", ""),
            "summary": report.get("event_explanation", ""),
        }
        previous = history_store.find_related_previous_news(
            history_dir,
            current,
        )
        for old in previous:
            followups.append(
                ai_analysis.generate_history_followup(old, current)
            )
    return followups


def run_pipeline(
    output: Path,
    history_dir: Path,
    *,
    enrich: bool = True,
) -> dict:
    now = datetime.now(SHANGHAI_TZ)
    collection = news_sources.collect_news(
        enrich=False,
        limit_per_feed=8,
    )
    if not collection.items:
        raise RuntimeError("all news feeds failed")
    ranked = news_sources.rank_news(collection.items, limit=32)
    if enrich:
        ranked = news_sources.enrich_news_items(ranked)
    structured = ai_analysis.generate_structured_news(
        ranked,
        now.strftime("%Y-%m-%d"),
    )
    normalized_all = normalize_news_items(structured, ranked)

    def _final_priority(item: dict) -> float:
        scores = item.get("scores") or {}
        base = sum(
            float(v) for v in scores.values() if isinstance(v, (int, float))
        )
        if item.get("source_tier") == "official":
            base += 6.0
        if item.get("verification_status") == "multi_source":
            base += 5.0
        return base

    normalized_all.sort(key=_final_priority, reverse=True)
    news_items = normalized_all[:15]
    if len(news_items) < 10:
        raise RuntimeError(
            f"structured news count must be at least 10, got {len(news_items)}"
        )
    if len(news_items) < 15:
        print(
            f"[WARN] structured news count is {len(news_items)} (< 15); "
            f"continuing with {len(news_items)} items."
        )
    allowed_source_urls = {
        url
        for item in ranked
        for url in [
            item.source_url,
            *[ref.source_url for ref in item.source_evidence],
        ]
        if url
    }
    provenance_errors = validate_news_provenance(
        news_items,
        allowed_source_urls,
    )
    if provenance_errors:
        raise RuntimeError("; ".join(provenance_errors[:20]))
    news_items = attach_link_health(news_items)
    signal_cards = ai_analysis.generate_signal_cards(news_items)
    today_str = now.strftime("%Y-%m-%d")
    industry_chain = ai_analysis.generate_industry_chain(
        news_items,
        history_dir=history_dir,
        today=today_str,
    )

    selected = ai_analysis.select_deep_news(
        news_items,
        limit=3,
        policy_limit=2,
        min_score=28.0,
        history_dir=history_dir,
        today=today_str,
        top_events=signal_cards.get("top_events", []),
    )

    def analyze_item(item):
        related = history_store.find_related_previous_news(history_dir, item)
        report = ai_analysis.generate_deep_report(
            item,
            json.dumps(related, ensure_ascii=False),
        )
        is_policy_track = item.get("deep_track") == "policy"
        report.update(
            {
                "title": item.get("title", ""),
                "source_name": item.get("source_name", ""),
                "source_url": item.get("source_url", ""),
                "source_evidence": item.get("source_evidence", []),
                "news_type": "policy" if is_policy_track else item.get("news_type", "society"),
                "news_type_label": (
                    "政策专解"
                    if is_policy_track
                    else item.get("news_type_label", "社会民生新闻")
                ),
                "deep_track": item.get("deep_track", "general"),
                "policy_scope": item.get("policy_scope", ""),
                "verification_status": item.get("verification_status", "single_source"),
            }
        )
        return report

    with ThreadPoolExecutor(max_workers=min(5, max(1, len(selected)))) as executor:
        raw_deep_reports = list(executor.map(analyze_item, selected))
    complete_reports = [r for r in raw_deep_reports if isinstance(r, dict) and r.get("status") != "failed"]
    deep_reports = complete_reports if complete_reports else raw_deep_reports

    for item in news_items:
        item.pop("source_excerpt", None)

    history_followups = build_history_context(history_dir, deep_reports)
    focus_items = selected
    data = {
        "date": now.strftime("%Y-%m-%d"),
        "timezone": "Asia/Shanghai",
        "generated_at": now.isoformat(),
        "updated_at": now.strftime("%H:%M"),
        "version": int(now.timestamp()),
        "news_items": news_items,
        "sections": compatibility_sections(news_items),
        "focus_items": focus_items,
        "top_3": ai_analysis.derive_top_3(news_items),
        "top_events": signal_cards.get("top_events", []),
        "folded_ids": signal_cards.get("folded_ids", []),
        "deep_reports": deep_reports,
        "history_followups": history_followups,
        "industry_chain": industry_chain,
        "pipeline_health": {
            "source_attempts": collection.source_attempts,
            "source_failures": collection.source_failures,
            "deep_report_failures": sum(
                1 for report in deep_reports
                if report.get("status") == "failed"
            ),
        },
    }
    errors = validate_brief(data)
    if errors:
        raise RuntimeError("; ".join(errors[:20]))

    history_store.save_daily_history(history_dir, data["date"], data)
    try:
        period_digest.maybe_refresh_period_reviews(
            history_dir,
            today_str=data["date"],
            generate_fn=ai_analysis.generate_period_review,
            current_brief=data,
        )
    except Exception as exc:
        print(f"[WARN] period reviews refresh skipped: {exc}")
    data["period_digests"] = period_digest.build_period_digests(
        history_dir,
        anchor_date=data["date"],
        current_brief=data,
    )
    output.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return data


def build_dry_run_data() -> dict:
    now = datetime.now(SHANGHAI_TZ)
    news_items = []
    for index in range(25):
        category = CATEGORIES[index % len(CATEGORIES)]
        news_items.append(
            {
                "id": f"{category['id']}-{index + 1:02d}",
                "category_id": category["id"],
                "category_name": category["name"],
                "title": f"测试新闻 {index + 1}",
                "source_name": "测试来源",
                "source_url": f"https://example.com/news/{index + 1}",
                "published_at": "2026-12-01T08:00:00+08:00",
                "published_at_label": "2026-12-01 08:00",
                "summary": "这是用于验证页面结构的测试摘要，不代表真实新闻。",
                "background": "测试背景",
                "key_facts": [],
                "importance_analysis": "测试重要性",
                "impact_scope": "测试范围",
                "outlook": "测试后续方向",
                "scores": {
                    "news_importance": 5,
                    "reliability": 5,
                    "long_term_impact": 5,
                    "business_value": 5,
                    "follow_up_value": 5,
                },
                "score_rationale": "测试数据，不代表真实编辑评分。",
                "content_labels": {
                    "facts": [],
                    "inferences": [],
                    "forecasts": [],
                    "unverified": ["全部内容均为测试数据"],
                },
                "source_evidence": [],
                "source_type": "unknown",
                "corroboration_count": 1,
                "verification_status": "single_source",
                "source_excerpt": "",
            }
        )

    trend = {
        "judgment": "测试判断",
        "evidence": "测试依据",
        "uncertainty": "测试不确定性",
    }
    deep_reports = [
        {
            "status": "complete",
            "news_id": f"test-{index + 1}",
            "title": f"测试重点新闻 {index + 1}",
            "source_name": "测试来源",
            "source_url": f"https://example.com/deep/{index + 1}",
            "event_explanation": "测试事件解读",
            "background": "测试背景",
            "core_logic": "测试核心逻辑",
            "industry_chain": {
                "upstream": "测试上游",
                "midstream": "测试中游",
                "downstream": "测试下游",
            },
            "winners_losers": [],
            "business_value": "测试商业价值",
            "expectation_gap": "无法判断",
            "risks": [],
            "trends": {
                "short_term": dict(trend),
                "medium_term": dict(trend),
                "long_term": dict(trend),
            },
            "watch_metrics": [],
            "independent_judgment": "测试独立判断",
            "analysis_sections": [
                {
                    "title": f"测试分析 {section_index}",
                    "content": "测试内容",
                    "evidence_urls": [],
                }
                for section_index in range(3)
            ],
            "claim_evidence": [
                {
                    "claim": "全部内容均为测试数据",
                    "classification": "unverified",
                    "evidence_urls": [],
                    "explanation": "用于验证页面结构。",
                }
            ],
            "counter_evidence": [],
            "enterprise_roles": [],
        }
        for index in range(4)
    ]
    data = {
        "date": now.strftime("%Y-%m-%d"),
        "timezone": "Asia/Shanghai",
        "generated_at": now.isoformat(),
        "updated_at": now.strftime("%H:%M"),
        "version": int(now.timestamp()),
        "news_items": news_items,
        "sections": compatibility_sections(news_items),
        "focus_items": news_items[:5],
        "top_3": [],
        "deep_reports": deep_reports,
        "history_followups": [],
        "industry_chain": {},
        "pipeline_health": {
            "source_attempts": 0,
            "source_failures": [],
            "deep_report_failures": 0,
            "dry_run": True,
        },
    }
    errors = validate_brief(data)
    if errors:
        raise RuntimeError("; ".join(errors))
    return data


def main():
    parser = argparse.ArgumentParser(
        description="Collect and analyze the daily intelligence brief"
    )
    parser.add_argument("-o", "--output", default="brief.json")
    parser.add_argument("--history-dir", default="history")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="use local test data without network or AI calls",
    )
    parser.add_argument(
        "--no-enrich",
        action="store_true",
        help="skip public article-body enrichment",
    )
    args = parser.parse_args()

    if args.dry_run:
        data = build_dry_run_data()
        Path(args.output).write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    else:
        data = run_pipeline(
            Path(args.output),
            Path(args.history_dir),
            enrich=not args.no_enrich,
        )
    print(
        f"[{data['updated_at']}] generated {len(data['news_items'])} news, "
        f"{len(data['deep_reports'])} deep reports"
    )


if __name__ == "__main__":
    main()
