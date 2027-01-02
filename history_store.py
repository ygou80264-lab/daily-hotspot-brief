#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Repository-backed history storage and related-news lookup."""

from __future__ import annotations

import json
import re
from difflib import SequenceMatcher
from pathlib import Path


def _write_json(path: Path, data: dict) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def save_daily_history(history_dir: Path, date: str, data: dict) -> Path:
    history_dir.mkdir(parents=True, exist_ok=True)
    path = history_dir / f"{date}.json"
    _write_json(path, data)
    rebuild_history_index(history_dir)
    return path


def merge_history_index(index: dict, date: str, data: dict) -> dict:
    dates = [
        entry for entry in index.get("dates", [])
        if entry.get("date") != date
    ]
    dates.append(
        {
            "date": date,
            "news_count": len(data.get("news_items", [])),
            "deep_report_count": len(data.get("deep_reports", [])),
            "categories": sorted(
                {
                    item.get("category_id")
                    for item in data.get("news_items", [])
                    if isinstance(item, dict) and item.get("category_id")
                }
            ),
        }
    )
    dates.sort(key=lambda entry: entry["date"], reverse=True)
    return {"dates": dates}


def rebuild_history_index(history_dir: Path) -> dict:
    history_dir.mkdir(parents=True, exist_ok=True)
    index = {"dates": []}
    for path in sorted(history_dir.glob("*.json"), reverse=True):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", path.stem):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        date = data.get("date") or path.stem
        index = merge_history_index(index, date, data)
    _write_json(history_dir / "index.json", index)
    return index


def normalize_title(value: str) -> str:
    return re.sub(r"[\W_]+", "", value or "").lower()


def _bigrams(value: str) -> set[str]:
    if len(value) < 2:
        return {value} if value else set()
    return {value[index:index + 2] for index in range(len(value) - 1)}


def find_related_previous_news(
    history_dir: Path,
    news_item: dict,
    limit: int = 3,
) -> list[dict]:
    title = news_item.get("title", "")
    normalized = normalize_title(title)
    grams = _bigrams(normalized)
    candidates: list[tuple[float, dict]] = []
    for path in history_dir.glob("*.json"):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", path.stem):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for previous in data.get("deep_reports", []):
            previous_title = previous.get("title", "")
            previous_normalized = normalize_title(previous_title)
            if (
                news_item.get("source_url")
                and news_item.get("source_url") == previous.get("source_url")
            ):
                score = 1.0
            elif normalized and normalized == previous_normalized:
                score = 1.0
            else:
                previous_grams = _bigrams(previous_normalized)
                overlap = len(grams & previous_grams) / max(
                    1,
                    min(len(grams), len(previous_grams)),
                )
                sequence = SequenceMatcher(
                    None,
                    normalized,
                    previous_normalized,
                ).ratio()
                score = max(overlap, sequence)
            if score >= 0.55:
                candidates.append((score, previous))
    candidates.sort(key=lambda item: item[0], reverse=True)
    return [item for _, item in candidates[:limit]]
