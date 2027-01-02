#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WeChat daily brief notifier supporting ServerChan, PushPlus, and WxPusher."""

from __future__ import annotations

import argparse
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


DEFAULT_PAGE_URL = "https://ygou80264-lab.github.io/daily-hotspot-brief/"


def load_brief_data(
    *,
    input_path: str = "",
    live_url: str = "",
    history_dir: str = "history",
    timeout: int = 20,
) -> dict:
    if input_path:
        return json.loads(Path(input_path).read_text(encoding="utf-8"))
    if live_url:
        req = urllib.request.Request(
            live_url,
            headers={
                "User-Agent": "DailyHotspotBriefNotifier/1.0",
                "Cache-Control": "no-cache",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    hist = Path(history_dir)
    candidates = sorted(
        (p for p in hist.glob("*.json") if p.name != "index.json"),
        key=lambda p: p.stem,
        reverse=True,
    )
    if not candidates:
        raise FileNotFoundError(f"No brief JSON found in {history_dir}")
    return json.loads(candidates[0].read_text(encoding="utf-8"))


def format_wechat_message(
    data: dict,
    page_url: str = DEFAULT_PAGE_URL,
) -> tuple[str, str]:
    date = str(data.get("date", "")).strip() or "今日"
    updated_at = str(data.get("updated_at", "")).strip()
    top_events = [
        event for event in (data.get("top_events") or [])
        if isinstance(event, dict) and event.get("event_title")
    ][:5]
    focus_items = [
        item for item in (data.get("focus_items") or [])
        if isinstance(item, dict) and item.get("title")
    ][:5]
    total = len(data.get("news_items") or []) or sum(
        len(sec.get("items") or []) for sec in (data.get("sections") or [])
    )

    if top_events:
        title = f"洞见 · {date}（Top {len(top_events)}）"
    else:
        title = f"洞见 · {date}"

    header_parts = [f"更新于 {updated_at}" if updated_at else "每日更新"]
    if total:
        header_parts.append(f"共 {total} 条")
    lines = [
        f"## 洞见 · {date}",
        f"> {' · '.join(header_parts)}",
        "",
    ]

    if top_events:
        lines.append("### 今日 Top 5 信号")
        for idx, event in enumerate(top_events, start=1):
            tag = str(event.get("signal_tag", "")).strip()
            tag_prefix = f"[{tag}] " if tag else ""
            base_stars = {"实质落地": 4, "博弈升温": 3, "情绪嘴炮": 2}.get(tag, 3)
            src_ids = event.get("source_ids") or []
            if tag == "实质落地" and (idx <= 2 or len(src_ids) >= 2):
                base_stars = 5
            elif tag == "博弈升温" and len(src_ids) >= 2:
                base_stars = 4
            stars = "★" * base_stars
            lines.append(f"**{idx}. {stars} {tag_prefix}{event['event_title']}**")
            delta = str(event.get("delta", "")).strip()
            impact = str(event.get("impact", "")).strip()
            if delta:
                lines.append(f"- 变化：{delta}")
            if impact:
                lines.append(f"- 影响：{impact}")
            lines.append("")
    elif focus_items:
        lines.append("### 今日重点")
        for idx, item in enumerate(focus_items, start=1):
            lines.append(f"**{idx}. {item['title']}**")
            summary = str(item.get("summary", "")).strip()
            if summary:
                lines.append(f"- {summary}")
            lines.append("")

    deep_reports = [
        report for report in (data.get("deep_reports") or [])
        if isinstance(report, dict)
        and report.get("status") != "failed"
        and report.get("independent_judgment")
    ][:5]
    if deep_reports:
        lines.append("### 今日深度一句看")
        for idx, report in enumerate(deep_reports, start=1):
            r_title = str(report.get("title") or "重点事件").strip()
            if len(r_title) > 22:
                r_title = r_title[:21].rstrip("，、：: ") + "…"
            scope_prefix = ""
            if report.get("deep_track") == "policy":
                scope = str(report.get("policy_scope") or "")
                scope_prefix = (
                    "[国内政策] "
                    if scope == "domestic"
                    else ("[海外政策] " if scope == "global" else "[政策专解] ")
                )
            judgment = re.sub(r"\s+", " ", str(report.get("independent_judgment", ""))).strip()
            lead = re.split(r"(?<=[。！？])", judgment, maxsplit=1)[0].strip()
            lines.append(f"{idx}. **{scope_prefix}{r_title}**：{lead}")
        lines.append("")

    chain = data.get("industry_chain")
    if isinstance(chain, dict) and chain.get("chain_name"):
        lines.append(f"### 今日产业链小课：{chain['chain_name']}")
        focus = str(chain.get("learning_focus") or "").strip()
        if focus:
            lines.append(f"- {focus}")
        lines.append("")

    clean_url = (page_url or DEFAULT_PAGE_URL).strip()
    lines.append(f"👉 [打开网页查看完整简报、深度分析与往期归档]({clean_url})")
    return title, "\n".join(lines).strip()


def resolve_serverchan_url(sendkey: str) -> str:
    key = sendkey.strip()
    match = re.match(r"^sctp(\d+)t", key, flags=re.IGNORECASE)
    if match:
        return f"https://{match.group(1)}.push.ft07.com/send/{key}.send"
    return f"https://sctapi.ftqq.com/{key}.send"


def _post_request(
    url: str,
    body: bytes,
    content_type: str,
    *,
    timeout: int = 20,
    opener=None,
) -> dict:
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": content_type,
            "User-Agent": "DailyHotspotBriefNotifier/1.0",
        },
        method="POST",
    )
    open_fn = opener or urllib.request.urlopen
    with open_fn(request, timeout=timeout) as response:
        raw = response.read().decode("utf-8", errors="replace")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"raw": raw}


def send_serverchan(
    sendkey: str,
    title: str,
    content: str,
    *,
    opener=None,
) -> dict:
    url = resolve_serverchan_url(sendkey)
    payload = urllib.parse.urlencode(
        {
            "title": title[:32],
            "desp": content,
        }
    ).encode("utf-8")
    return _post_request(
        url,
        payload,
        "application/x-www-form-urlencoded; charset=utf-8",
        opener=opener,
    )


def send_pushplus(
    token: str,
    title: str,
    content: str,
    *,
    topic: str = "",
    opener=None,
) -> dict:
    payload = {
        "token": token.strip(),
        "title": title,
        "content": content,
        "template": "markdown",
    }
    if topic.strip():
        payload["topic"] = topic.strip()
    return _post_request(
        "https://www.pushplus.plus/send",
        json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        "application/json; charset=utf-8",
        opener=opener,
    )


def send_wxpusher(
    app_token: str,
    title: str,
    content: str,
    *,
    uids: list[str] | None = None,
    topic_ids: list[int] | None = None,
    page_url: str = DEFAULT_PAGE_URL,
    opener=None,
) -> dict:
    payload: dict = {
        "appToken": app_token.strip(),
        "content": content,
        "summary": title[:100],
        "contentType": 3,
        "url": page_url,
    }
    if uids:
        payload["uids"] = uids
    if topic_ids:
        payload["topicIds"] = topic_ids
    return _post_request(
        "https://wxpusher.zjiecode.com/api/send/message",
        json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        "application/json; charset=utf-8",
        opener=opener,
    )


def _split_csv(value: str) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def _dispatch_message(
    title: str,
    content: str,
    *,
    page_url: str = DEFAULT_PAGE_URL,
    env: dict | None = None,
    dry_run: bool = False,
    opener=None,
) -> dict:
    environ = env if env is not None else os.environ

    serverchan_key = str(environ.get("SERVERCHAN_SENDKEY", "")).strip()
    pushplus_token = str(environ.get("PUSHPLUS_TOKEN", "")).strip()
    pushplus_topic = str(environ.get("PUSHPLUS_TOPIC", "")).strip()
    wxpusher_token = str(environ.get("WXPUSHER_APP_TOKEN", "")).strip()
    wxpusher_uids = _split_csv(str(environ.get("WXPUSHER_UIDS", "")))
    wxpusher_topics = [
        int(item)
        for item in _split_csv(str(environ.get("WXPUSHER_TOPIC_IDS", "")))
        if item.isdigit()
    ]

    channels = []
    if serverchan_key:
        channels.append("serverchan")
    if pushplus_token:
        channels.append("pushplus")
    if wxpusher_token and (wxpusher_uids or wxpusher_topics):
        channels.append("wxpusher")

    if dry_run:
        return {
            "dry_run": True,
            "channels": channels,
            "title": title,
            "content": content,
            "results": {},
        }

    if not channels:
        print(
            "[notify] 未配置微信推送密钥（SERVERCHAN_SENDKEY / PUSHPLUS_TOKEN / "
            "WXPUSHER_APP_TOKEN+WXPUSHER_UIDS），跳过推送。"
        )
        return {"dry_run": False, "channels": [], "results": {}, "errors": []}

    results: dict = {}
    errors: list[str] = []
    if serverchan_key:
        try:
            results["serverchan"] = send_serverchan(
                serverchan_key,
                title,
                content,
                opener=opener,
            )
            print("[notify] Server酱推送已发送")
        except Exception as exc:
            errors.append(f"serverchan: {exc}")
            print(f"[notify] Server酱推送失败：{exc}")

    if pushplus_token:
        try:
            results["pushplus"] = send_pushplus(
                pushplus_token,
                title,
                content,
                topic=pushplus_topic,
                opener=opener,
            )
            print("[notify] PushPlus 推送已发送")
        except Exception as exc:
            errors.append(f"pushplus: {exc}")
            print(f"[notify] PushPlus 推送失败：{exc}")

    if wxpusher_token and (wxpusher_uids or wxpusher_topics):
        try:
            results["wxpusher"] = send_wxpusher(
                wxpusher_token,
                title,
                content,
                uids=wxpusher_uids,
                topic_ids=wxpusher_topics,
                page_url=page_url,
                opener=opener,
            )
            print("[notify] WxPusher 推送已发送")
        except Exception as exc:
            errors.append(f"wxpusher: {exc}")
            print(f"[notify] WxPusher 推送失败：{exc}")

    return {
        "dry_run": False,
        "channels": channels,
        "results": results,
        "errors": errors,
    }


def notify_from_env(
    data: dict,
    *,
    page_url: str = DEFAULT_PAGE_URL,
    env: dict | None = None,
    dry_run: bool = False,
    opener=None,
) -> dict:
    title, content = format_wechat_message(data, page_url=page_url)
    return _dispatch_message(
        title,
        content,
        page_url=page_url,
        env=env,
        dry_run=dry_run,
        opener=opener,
    )


def notify_alert_from_env(
    title: str,
    body: str,
    *,
    page_url: str = DEFAULT_PAGE_URL,
    env: dict | None = None,
    dry_run: bool = False,
    opener=None,
) -> dict:
    return _dispatch_message(
        title,
        body,
        page_url=page_url,
        env=env,
        dry_run=dry_run,
        opener=opener,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="推送每日热点简报 Top 5 到微信")
    parser.add_argument("-i", "--input", default="", help="本地简报 JSON 路径")
    parser.add_argument("--url", default="", help="线上 latest.json 地址")
    parser.add_argument("--history-dir", default="history", help="历史 JSON 目录兜底")
    parser.add_argument("--page-url", default=DEFAULT_PAGE_URL, help="简报主页地址")
    parser.add_argument("--alert-title", default="", help="直接发送告警消息标题")
    parser.add_argument("--alert-body", default="", help="直接发送告警消息正文")
    parser.add_argument("--dry-run", action="store_true", help="仅打印消息内容不发送")
    args = parser.parse_args()

    if args.alert_title:
        outcome = notify_alert_from_env(
            args.alert_title,
            args.alert_body or args.alert_title,
            page_url=args.page_url,
            dry_run=args.dry_run,
        )
    else:
        data = load_brief_data(
            input_path=args.input,
            live_url=args.url,
            history_dir=args.history_dir,
        )
        outcome = notify_from_env(
            data,
            page_url=args.page_url,
            dry_run=args.dry_run,
        )
    if args.dry_run:
        print(f"=== TITLE ===\n{outcome['title']}\n\n=== CONTENT ===\n{outcome['content']}")
    elif outcome.get("errors") and len(outcome["errors"]) == len(outcome["channels"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
