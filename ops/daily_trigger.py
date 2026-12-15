#!/usr/bin/env python3
"""Decide whether a scheduled daily-brief build is still needed."""

from __future__ import annotations

import argparse
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timedelta, timezone


SHANGHAI_TZ = timezone(timedelta(hours=8))
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def fetch_live_date(
    live_url: str,
    *,
    opener=urllib.request.urlopen,
    attempts: int = 3,
    timeout: int = 15,
    retry_delay: float = 2.0,
) -> str:
    """Return the live brief date, or an empty string when it cannot be verified."""
    separator = "&" if "?" in live_url else "?"
    for attempt in range(max(1, attempts)):
        request = urllib.request.Request(
            f"{live_url}{separator}verify={int(time.time() * 1000)}-{attempt}",
            headers={
                "Cache-Control": "no-cache",
                "User-Agent": "daily-brief-trigger",
            },
        )
        try:
            with opener(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            live_date = str(payload.get("date", "")).strip()
            if DATE_PATTERN.fullmatch(live_date):
                return live_date
            print(f"线上日期无效：{live_date or '空值'}")
        except Exception as exc:
            print(f"读取线上日期失败 attempt={attempt + 1}：{exc}")
        if attempt + 1 < attempts and retry_delay > 0:
            time.sleep(retry_delay)
    return ""


def should_dispatch(today: str, live_date: str) -> bool:
    """Dispatch only when the live brief is missing or older than today."""
    if not DATE_PATTERN.fullmatch(today):
        raise ValueError(f"invalid today date: {today!r}")
    if not DATE_PATTERN.fullmatch(live_date or ""):
        return True
    return live_date < today


def write_github_output(path: str, needs_update: bool) -> None:
    with open(path, "a", encoding="utf-8") as output:
        value = "true" if needs_update else "false"
        output.write(f"needs_update={value}\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--live-url",
        default=os.environ.get(
            "LIVE_BRIEF_URL",
            "https://ygou80264-lab.github.io/daily-hotspot-brief/latest.json",
        ),
    )
    parser.add_argument("--today")
    parser.add_argument("--github-output")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    today = args.today or datetime.now(SHANGHAI_TZ).date().isoformat()
    live_date = fetch_live_date(args.live_url)
    needs_update = args.force or should_dispatch(today, live_date)
    print(
        f"today={today} live={live_date or 'unknown'} "
        f"needs_update={str(needs_update).lower()}"
    )
    if args.github_output:
        write_github_output(args.github_output, needs_update)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
