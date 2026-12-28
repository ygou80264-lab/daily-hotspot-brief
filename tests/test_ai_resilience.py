import io
import json
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

import ai_analysis


ROOT = Path(__file__).resolve().parents[1]


class DeepSeekResilienceTests(unittest.TestCase):
    def test_http_400_reports_provider_detail_without_repeating_the_request(self):
        provider_body = json.dumps(
            {
                "error": {
                    "message": "maximum context length exceeded",
                    "type": "invalid_request_error",
                }
            }
        ).encode("utf-8")
        calls = 0

        def fake_urlopen(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            raise HTTPError(
                "https://api.deepseek.com/chat/completions",
                400,
                "Bad Request",
                {},
                io.BytesIO(provider_body),
            )

        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}):
            with patch.object(
                ai_analysis.urllib.request,
                "urlopen",
                side_effect=fake_urlopen,
            ):
                with patch.object(ai_analysis.time, "sleep"):
                    with self.assertRaises(Exception) as raised:
                        ai_analysis.call_deepseek_json(
                            [{"role": "user", "content": "test"}],
                            retries=2,
                        )

        self.assertEqual(calls, 1)
        self.assertIn("maximum context length exceeded", str(raised.exception))

    def test_structured_news_splits_a_rejected_batch(self):
        bad_request = getattr(ai_analysis, "DeepSeekBadRequest", RuntimeError)
        raw_items = [
            SimpleNamespace(
                title=f"素材 {index}",
                source_name="测试来源",
                published_at="2026-12-15T08:00:00+08:00",
                source_url=f"https://example.com/raw/{index}",
                summary="素材摘要",
                content_text="正文",
                category_id="tech_ai",
                source_evidence=(),
                report_type="original",
            )
            for index in range(8)
        ]
        calls = []

        def fake_call(messages, **_kwargs):
            user_prompt = messages[1]["content"]
            calls.append(user_prompt)
            source_urls = re.findall(r"https://example\.com/raw/\d+", user_prompt)
            if len(source_urls) > 4:
                raise bad_request("batch is too large")
            requested = int(re.search(r"恰好返回 (\d+) 条新闻", user_prompt).group(1))
            return {
                "news_items": [
                    {
                        "source_url": source_url,
                        "title": f"新闻 {source_url.rsplit('/', 1)[-1]}",
                    }
                    for source_url in source_urls[:requested]
                ]
            }

        with patch.object(
            ai_analysis,
            "call_deepseek_json",
            side_effect=fake_call,
        ):
            try:
                result = ai_analysis.generate_structured_news(raw_items, "2026-12-15")
            except Exception as exc:
                self.fail(f"rejected batch was not split: {exc}")

        self.assertEqual(len(result["news_items"]), 8)
        self.assertEqual(len(calls), 3)
        self.assertIn("恰好返回 4 条新闻", calls[1])
        self.assertIn("恰好返回 4 条新闻", calls[2])

    def test_parse_json_response_handles_prose_and_rejects_empty(self):
        parsed = ai_analysis.parse_json_response(
            '\ufeff下面是结果：\n{"news_items": [{"title": "测试"}]}\n以上。'
        )
        self.assertEqual(parsed["news_items"][0]["title"], "测试")

        with self.assertRaises(ai_analysis.DeepSeekInvalidResponse):
            ai_analysis.parse_json_response("   \n\t  ")

    def test_structured_news_splits_empty_json_batch_and_skips_poisoned_item(self):
        raw_items = [
            SimpleNamespace(
                title=f"素材 {index}",
                source_name="测试来源",
                published_at="2026-12-27T08:00:00+08:00",
                source_url=f"https://example.com/raw/{index}",
                summary="素材摘要",
                content_text="正文",
                category_id="tech_ai",
                source_evidence=(),
                report_type="original",
            )
            for index in range(8)
        ]

        def fake_call(messages, **_kwargs):
            user_prompt = messages[1]["content"]
            source_urls = re.findall(r"https://example\.com/raw/\d+", user_prompt)
            if "https://example.com/raw/3" in source_urls:
                raise ai_analysis.DeepSeekInvalidResponse("empty response content")
            requested = int(re.search(r"恰好返回 (\d+) 条新闻", user_prompt).group(1))
            return {
                "news_items": [
                    {
                        "source_url": source_url,
                        "title": f"新闻 {source_url.rsplit('/', 1)[-1]}",
                    }
                    for source_url in source_urls[:requested]
                ]
            }

        with patch.object(
            ai_analysis,
            "call_deepseek_json",
            side_effect=fake_call,
        ):
            result = ai_analysis.generate_structured_news(raw_items, "2026-12-27")

        kept_urls = {item["source_url"] for item in result["news_items"]}
        self.assertEqual(len(kept_urls), 7)
        self.assertNotIn("https://example.com/raw/3", kept_urls)

    def test_failure_notice_includes_repo_flag_and_wechat_alert(self):
        workflow = (ROOT / ".github" / "workflows" / "daily-brief.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn('--repo "${{ github.repository }}"', workflow)
        self.assertIn("--alert-title", workflow)


if __name__ == "__main__":
    unittest.main()
