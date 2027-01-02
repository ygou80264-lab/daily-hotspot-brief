#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Multi-horizon macro digests (week / month / quarter / year) built from daily history."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable

PERIOD_SPECS = (
    ("week", "周度复盘", "近 7 天", 7, 3, 7),
    ("month", "月度复盘", "近 30 天", 30, 10, 30),
    ("quarter", "季度复盘", "近 90 天", 90, 14, 90),
    ("year", "年度脉络", "近 365 天", 365, 20, 180),
)

SHORT_DOMAIN_NAMES = {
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

MACRO_THEMES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "AI 监管立法与大模型算力竞赛",
        (
            "人工智能法", "ai安全", "raise法案", "大模型", "grok", "claude",
            "openai", "智能体", "算力", "智算", "ai模型", "ai芯片", "英伟达",
            "nvidia", "deepseek", "anthropic",
        ),
    ),
    (
        "中美科技管制、关税与贸易博弈",
        (
            "关税", "出口管制", "芯片管制", "网联汽车", "联网汽车", "贸易摩擦",
            "制裁", "反制", "301", "美加", "中美", "禁令", "脱钩",
        ),
    ),
    (
        "中国宏观政策、内需与产业补贴",
        (
            "国补", "以旧换新", "国务院", "发改委", "财政", "医保", "医疗保障法",
            "央行", "降息", "降准", "消费", "经济工作", "工业利润", "gdp",
            "cpi", "pmi", "六张网", "行政法规",
        ),
    ),
    (
        "房地产出清与头部企业债务处置",
        (
            "恒大", "碧桂园", "破产", "外债", "房企", "房地产", "烂尾楼",
            "债务重组", "涉房贷款", "万科", "违约",
        ),
    ),
    (
        "美联储利率、美债与全球资本重定价",
        (
            "美联储", "鲍威尔", "美债", "利率", "通胀", "科技股", "市值",
            "估值", "华尔街", "财政赤字", "国会", "预算", "etf",
        ),
    ),
    (
        "地缘冲突与全球能源供应链安全",
        (
            "伊朗", "空袭", "中东", "俄乌", "停火", "古巴", "委内瑞拉",
            "油价", "石油", "能源资产", "台海", "南海", "北约", "红海",
        ),
    ),
    (
        "新能源车、人形机器人与硬科技制造",
        (
            "新能源汽车", "电动车", "小米汽车", "比亚迪", "特斯拉", "擎天柱",
            "optimus", "机器人", "具身智能", "长安汽车", "华为", "鸿蒙",
            "半导体", "光刻机", "台积电", "储能", "光伏",
        ),
    ),
)

REVIEWS_FILENAME = "period_reviews.json"


def _parse_iso_date(value: str) -> date | None:
    try:
        return datetime.strptime(str(value or "").strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _norm_key(text: str) -> str:
    return re.sub(r"[\W_]+", "", str(text or "")).lower()


MILESTONE_TOPIC_ANCHORS = (
    ("网联汽车", "联网汽车"),
    ("国补", "以旧换新"),
    ("恒大",),
    ("碧桂园",),
    ("raise法案", "纽约州ai安全法"),
    ("医疗保障法",),
    ("人工智能法",),
    ("芯片出口管制", "芯片管制"),
)


def _titles_similar(a: str, b: str) -> bool:
    na, nb = _norm_key(a), _norm_key(b)
    if not na or not nb:
        return False
    if na == nb or SequenceMatcher(None, na, nb).ratio() >= 0.72:
        return True
    la, lb = str(a or "").lower(), str(b or "").lower()
    for group in MILESTONE_TOPIC_ANCHORS:
        if any(tok in la for tok in group) and any(tok in lb for tok in group):
            return True
    ga = {na[i : i + 2] for i in range(max(0, len(na) - 1))}
    gb = {nb[i : i + 2] for i in range(max(0, len(nb) - 1))}
    if not ga or not gb:
        return False
    shared = len(ga & gb)
    return shared >= 4 and (shared / min(len(ga), len(gb))) >= 0.5


def _match_macro_themes(text: str) -> list[str]:
    lowered = str(text or "").lower()
    matched = []
    for theme_name, keywords in MACRO_THEMES:
        if any(kw in lowered for kw in keywords):
            matched.append(theme_name)
    return matched


def load_history_records(
    history_dir: Path,
    *,
    anchor_date: str = "",
    current_brief: dict | None = None,
) -> list[tuple[date, dict]]:
    records_by_date: dict[date, dict] = {}
    anchor = _parse_iso_date(anchor_date)
    if history_dir and history_dir.exists():
        for path in sorted(history_dir.glob("*.json")):
            if path.name in {"index.json", REVIEWS_FILENAME}:
                continue
            d = _parse_iso_date(path.stem)
            if d is None:
                continue
            if anchor and d > anchor:
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(payload, dict):
                records_by_date[d] = payload

    if isinstance(current_brief, dict):
        cd = _parse_iso_date(str(current_brief.get("date", "")))
        if cd is not None and (anchor is None or cd <= anchor):
            records_by_date[cd] = current_brief

    return sorted(records_by_date.items(), key=lambda pair: pair[0])


def load_period_reviews(history_dir: Path) -> dict:
    if not history_dir:
        return {}
    path = Path(history_dir) / REVIEWS_FILENAME
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_period_reviews(history_dir: Path, reviews: dict) -> None:
    if not history_dir:
        return
    path = Path(history_dir)
    path.mkdir(parents=True, exist_ok=True)
    (path / REVIEWS_FILENAME).write_text(
        json.dumps(reviews, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _extract_news_items(brief: dict) -> list[dict]:
    items = brief.get("news_items")
    if isinstance(items, list) and items:
        return [it for it in items if isinstance(it, dict)]
    return [
        it
        for sec in (brief.get("sections") or [])
        if isinstance(sec, dict)
        for it in (sec.get("items") or [])
        if isinstance(it, dict)
    ]


def _aggregate_window(
    key: str,
    label: str,
    range_label: str,
    window_records: list[tuple[date, dict]],
    ai_review: dict | None = None,
) -> dict:
    if not window_records:
        return {
            "key": key,
            "label": label,
            "range_label": range_label,
            "days_count": 0,
            "start_date": "",
            "end_date": "",
            "total_news": 0,
            "total_deep": 0,
            "multi_source_count": 0,
            "policy_count": 0,
            "domain_distribution": [],
            "recurring_threads": [],
            "milestones": [],
            "industry_chains": [],
            "ai_review": ai_review or {},
        }

    start_date = window_records[0][0].isoformat()
    end_date = window_records[-1][0].isoformat()
    total_news = 0
    total_deep = 0
    multi_source_count = 0
    policy_count = 0
    domain_counts: dict[str, int] = {}

    theme_hits: dict[str, list[dict]] = {}
    raw_milestones: list[dict] = []
    chains_by_name: dict[str, dict] = {}

    for rec_date, brief in window_records:
        d_str = rec_date.isoformat()
        items = _extract_news_items(brief)
        total_news += len(items)
        deep_reports = [
            r for r in (brief.get("deep_reports") or [])
            if isinstance(r, dict) and r.get("status") != "failed"
        ]
        total_deep += len(deep_reports)

        for it in items:
            cat_id = str(it.get("category_id") or "society")
            domain_counts[cat_id] = domain_counts.get(cat_id, 0) + 1
            if (
                it.get("verification_status") == "multi_source"
                or int(it.get("corroboration_count") or 0) >= 2
            ):
                multi_source_count += 1
            is_pol = (
                it.get("news_type") == "policy"
                or cat_id == "politics_policy"
                or it.get("source_tier") == "official"
            )
            if is_pol:
                policy_count += 1

            title = str(it.get("title") or "").strip()
            summary = str(it.get("summary") or "").strip()
            impact = str(it.get("impact") or it.get("importance_analysis") or "").strip()
            for theme in _match_macro_themes(f"{title} {summary}"):
                theme_hits.setdefault(theme, []).append(
                    {
                        "date": d_str,
                        "title": title,
                        "impact": impact or summary,
                        "score": sum(
                            int(v)
                            for v in (it.get("scores") or {}).values()
                            if isinstance(v, (int, float))
                        ),
                    }
                )

            # High-authority policy/official items also qualify as milestones
            if is_pol and (
                it.get("source_tier") == "official"
                or int((it.get("scores") or {}).get("news_importance") or 0) >= 8
            ):
                raw_milestones.append(
                    {
                        "date": d_str,
                        "title": title,
                        "tag": "官方政策" if it.get("source_tier") == "official" else "政策动向",
                        "domain": SHORT_DOMAIN_NAMES.get(cat_id, "政策法规"),
                        "delta": str(it.get("policy_note") or summary)[:90],
                        "is_policy": True,
                        "priority": 95 if it.get("source_tier") == "official" else 78,
                    }
                )

        for ev in (brief.get("top_events") or []):
            if not isinstance(ev, dict):
                continue
            tag = str(ev.get("signal_tag") or "")
            title = str(ev.get("event_title") or "").strip()
            delta = str(ev.get("delta") or "").strip()
            impact = str(ev.get("impact") or "").strip()
            if not title:
                continue
            for theme in _match_macro_themes(f"{title} {delta}"):
                theme_hits.setdefault(theme, []).append(
                    {
                        "date": d_str,
                        "title": title,
                        "impact": impact or delta,
                        "score": 55 if tag == "实质落地" else 42,
                    }
                )
            if tag in {"实质落地", "博弈升温"}:
                is_pol_ev = any(
                    kw in f"{title} {delta}"
                    for kw in ("法", "法案", "禁令", "关税", "政策", "国务院", "央行", "美联储", "国补", "草案")
                )
                raw_milestones.append(
                    {
                        "date": d_str,
                        "title": title,
                        "tag": tag,
                        "domain": "政策法规" if is_pol_ev else "重大信号",
                        "delta": delta[:95],
                        "is_policy": is_pol_ev,
                        "priority": (90 if tag == "实质落地" else 70) + (8 if is_pol_ev else 0),
                    }
                )

        chain = brief.get("industry_chain")
        if isinstance(chain, dict):
            cname = str(chain.get("chain_name") or "").strip()
            if cname:
                focus = str(
                    chain.get("learning_focus")
                    or (chain.get("cognitive_takeaway") or {}).get("insight")
                    or ""
                ).strip()
                tag_txt = str((chain.get("cognitive_takeaway") or {}).get("tag") or "#商业规律")
                chains_by_name[cname] = {
                    "date": d_str,
                    "chain_name": cname,
                    "learning_focus": focus[:95],
                    "tag": tag_txt,
                }

    # Domain distribution top 4 (fixed cap so long horizons never bloat)
    total_domain = sum(domain_counts.values()) or 1
    domain_dist = [
        {
            "id": cat_id,
            "name": SHORT_DOMAIN_NAMES.get(cat_id, cat_id),
            "count": count,
            "pct": round((count / total_domain) * 100),
        }
        for cat_id, count in sorted(
            domain_counts.items(),
            key=lambda kv: kv[1],
            reverse=True,
        )[:4]
    ]

    # Recurring multi-day macro threads
    threads: list[dict] = []
    min_days = 2 if len(window_records) >= 3 else 1
    for theme_name, hits in theme_hits.items():
        distinct_days = sorted({h["date"] for h in hits})
        if len(distinct_days) < min_days:
            continue
        # Pick 1 representative hit per day (highest score)
        best_by_day: dict[str, dict] = {}
        for h in hits:
            d = h["date"]
            if d not in best_by_day or h["score"] > best_by_day[d]["score"]:
                best_by_day[d] = h
        ordered_days = [best_by_day[d] for d in distinct_days]
        latest = ordered_days[-1]
        # Keep up to 3 trajectory checkpoints (first, middle if >=3, latest)
        if len(ordered_days) <= 3:
            checkpoints = ordered_days
        else:
            checkpoints = [ordered_days[0], ordered_days[len(ordered_days) // 2], ordered_days[-1]]
        threads.append(
            {
                "theme": theme_name,
                "days_count": len(distinct_days),
                "item_count": len(hits),
                "first_date": distinct_days[0],
                "last_date": distinct_days[-1],
                "latest_title": latest["title"],
                "latest_date": latest["date"],
                "latest_impact": latest["impact"][:90],
                "trajectory": [
                    {"date": c["date"], "title": c["title"]}
                    for c in checkpoints
                ],
            }
        )
    threads.sort(key=lambda t: (t["days_count"], t["item_count"]), reverse=True)

    # Deduplicated milestone timeline with strict fixed caps so height never grows with time
    milestone_limit = {"week": 5, "month": 6, "quarter": 8, "year": 8}.get(key, 6)
    per_day_cap = 2 if key == "week" else 1
    raw_milestones.sort(key=lambda m: (m["priority"], m["date"]), reverse=True)
    dedup_milestones: list[dict] = []
    date_counts: dict[str, int] = {}
    for enforce_day_cap in (True, False):
        for m in raw_milestones:
            if len(dedup_milestones) >= milestone_limit:
                break
            if any(_titles_similar(m["title"], ex["title"]) for ex in dedup_milestones):
                continue
            if enforce_day_cap and date_counts.get(m["date"], 0) >= per_day_cap:
                continue
            dedup_milestones.append(m)
            date_counts[m["date"]] = date_counts.get(m["date"], 0) + 1
    dedup_milestones.sort(key=lambda m: m["date"], reverse=True)

    # Deduplicated industry chains strictly capped (full archive stays accessible via header date switcher)
    chain_limit = {"week": 5, "month": 6, "quarter": 8, "year": 8}.get(key, 6)
    chains_list = sorted(
        chains_by_name.values(),
        key=lambda c: c["date"],
        reverse=True,
    )[:chain_limit]
    total_unique_chains = len(chains_by_name)

    expected_days = {"week": 7, "month": 30, "quarter": 90, "year": 365}.get(key, 7)
    days_count = len(window_records)
    coverage_note = (
        f"已归档 {days_count} 天（自 {start_date} 起），随每日自动运行持续累积至完整{label[:2]}视角"
        if days_count < expected_days and key in {"quarter", "year"}
        else ""
    )

    return {
        "key": key,
        "label": label,
        "range_label": range_label,
        "days_count": days_count,
        "start_date": start_date,
        "end_date": end_date,
        "coverage_note": coverage_note,
        "total_news": total_news,
        "total_deep": total_deep,
        "multi_source_count": multi_source_count,
        "policy_count": policy_count,
        "total_unique_chains": total_unique_chains,
        "domain_distribution": domain_dist,
        "recurring_threads": threads[:3],
        "milestones": dedup_milestones,
        "industry_chains": chains_list,
        "ai_review": ai_review or {},
    }


def build_period_digests(
    history_dir: Path,
    *,
    anchor_date: str = "",
    current_brief: dict | None = None,
) -> dict:
    records = load_history_records(
        history_dir,
        anchor_date=anchor_date,
        current_brief=current_brief,
    )
    if not records:
        return {"anchor_date": anchor_date, "periods": []}

    anchor = _parse_iso_date(anchor_date) or records[-1][0]
    stored_reviews = load_period_reviews(history_dir)
    periods = []
    for key, label, range_label, lookback_days, _min_days, _cadence in PERIOD_SPECS:
        cutoff = anchor - timedelta(days=lookback_days - 1)
        subset = [(d, b) for d, b in records if cutoff <= d <= anchor]
        review = stored_reviews.get(key) if isinstance(stored_reviews.get(key), dict) else {}
        periods.append(
            _aggregate_window(key, label, range_label, subset, ai_review=review)
        )
    return {
        "anchor_date": anchor.isoformat(),
        "periods": periods,
    }


def _should_refresh_review(
    key: str,
    today: date,
    existing: dict | None,
    days_count: int,
    min_days: int,
    cadence_days: int,
) -> bool:
    if days_count < min_days:
        return False
    if not isinstance(existing, dict) or not existing.get("macro_thesis"):
        return True
    prev = _parse_iso_date(str(existing.get("generated_date", "")))
    if prev is None:
        return True
    elapsed = (today - prev).days
    if elapsed >= cadence_days:
        return True
    if key == "week" and today.weekday() == 6 and elapsed >= 3:
        return True
    if key == "month" and today.day == 1 and elapsed >= 14:
        return True
    if key == "quarter" and today.month in {1, 4, 7, 10} and today.day <= 2 and elapsed >= 30:
        return True
    if key == "year" and today.month == 1 and today.day <= 2 and elapsed >= 90:
        return True
    return False


def maybe_refresh_period_reviews(
    history_dir: Path,
    *,
    today_str: str,
    generate_fn: Callable[[str, dict], dict],
    current_brief: dict | None = None,
) -> dict:
    """Refresh AI macro reviews on schedule (week/month/quarter/year) and persist in history/."""
    today = _parse_iso_date(today_str) or date.today()
    digests = build_period_digests(
        history_dir,
        anchor_date=today.isoformat(),
        current_brief=current_brief,
    )
    reviews = load_period_reviews(history_dir)
    updated = False
    spec_by_key = {spec[0]: spec for spec in PERIOD_SPECS}

    for period in digests.get("periods", []):
        key = period["key"]
        _, _label, _range, _lookback, min_days, cadence_days = spec_by_key[key]
        existing = reviews.get(key)
        if not _should_refresh_review(
            key,
            today,
            existing,
            int(period.get("days_count") or 0),
            min_days,
            cadence_days,
        ):
            continue
        try:
            generated = generate_fn(key, period)
        except Exception as exc:
            print(f"[period_digest] {key} AI review skipped: {exc}")
            continue
        if isinstance(generated, dict) and generated.get("macro_thesis"):
            generated = dict(generated)
            generated["generated_date"] = today.isoformat()
            generated["start_date"] = period.get("start_date", "")
            generated["end_date"] = period.get("end_date", "")
            reviews[key] = generated
            updated = True

    if updated:
        save_period_reviews(history_dir, reviews)
    return reviews
