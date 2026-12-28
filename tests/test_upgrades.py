import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import ai_analysis
import generate_brief
import news_sources
import notify_wechat


ROOT = Path(__file__).resolve().parents[1]


class SharedStyleAndUxTests(unittest.TestCase):
    def test_shared_stylesheet_linked_and_no_inline_style(self):
        self.assertTrue((ROOT / "assets" / "style.css").exists())
        data = dict(generate_brief.SAMPLE_DATA)
        index_html = generate_brief.render_html(data, json_url="./latest.json")
        history_html = generate_brief.render_html(data, json_url="../latest.json")

        self.assertNotIn("<style>", index_html)
        self.assertIn('href="./style.css?v=', index_html)
        self.assertIn('href="./manifest.webmanifest"', index_html)
        self.assertIn("const IS_HISTORY_PAGE = false;", index_html)

        self.assertNotIn("<style>", history_html)
        self.assertIn('href="../style.css?v=', history_html)
        self.assertIn('href="../manifest.webmanifest"', history_html)
        self.assertIn("const IS_HISTORY_PAGE = true;", history_html)
        self.assertIn('href="../"', history_html)

    def test_history_index_collapses_after_14_items_and_marks_current(self):
        dates = [{"date": f"2026-12-{day:02d}"} for day in range(20, 0, -1)]
        data = {
            "date": "2026-12-20",
            "history_index": {"dates": dates},
        }
        html_index = generate_brief.render_history_index(
            data,
            history_prefix="./history/",
            home_href="",
        )
        self.assertIn("共 20 期", html_index)
        self.assertIn('class="history-pill is-current" aria-current="page">2026-12-20</span>', html_index)
        self.assertIn('<a href="./history/2026-12-19.html">2026-12-19</a>', html_index)
        self.assertIn('<details class="history-more">', html_index)
        self.assertIn("展开更早 6 期历史", html_index)

        html_hist = generate_brief.render_history_index(
            data,
            history_prefix="./",
            home_href="../",
        )
        self.assertIn('<a href="./2026-12-19.html">2026-12-19</a>', html_hist)
        self.assertNotIn("./history/2026-12-19.html", html_hist)
        self.assertIn('href="../">返回今日</a>', html_hist)

    def test_read_progress_hides_zero_pressure_counter(self):
        html = generate_brief.render_html(dict(generate_brief.SAMPLE_DATA))
        self.assertIn("if (readSet.size > 0)", html)
        self.assertIn("已标记 ${readSet.size} 条", html)
        self.assertNotIn("已读 ${readSet.size}/${cards.length}", html)

    def test_render_from_latest_history_copies_style_and_preserves_timestamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp) / "dist"
            hist_dir = ROOT / "history"
            latest = generate_brief.find_latest_history_file(hist_dir)
            raw = json.loads(latest.read_text(encoding="utf-8"))
            cleaned, _ = generate_brief.clean_and_validate(
                dict(raw),
                verify_https=False,
                preserve_timestamps=True,
            )
            self.assertEqual(cleaned["date"], raw["date"])
            self.assertEqual(cleaned["updated_at"], raw["updated_at"])

            generate_brief.write_pwa_assets(dist)
            self.assertTrue((dist / "style.css").exists())
            self.assertIn(".history-more", (dist / "style.css").read_text(encoding="utf-8"))

    def test_deep_report_conclusion_first_audit_collapsed_and_primary_url_deduped(self):
        primary = "https://www.bbc.com/zhongwen/articles/demo"
        extra = "https://www.reuters.com/world/extra"
        data = {
            "deep_reports": [
                {
                    "status": "complete",
                    "title": "芯片出口管制法案推进",
                    "source_name": "BBC中文",
                    "source_url": primary,
                    "source_evidence": [
                        {"source_name": "BBC中文", "source_url": primary},
                        {"source_name": "路透社", "source_url": extra},
                    ],
                    "independent_judgment": "核心判断置顶。",
                    "core_logic": "因果链条。",
                    "risks": ["风险一"],
                    "watch_metrics": ["指标一"],
                    "analysis_sections": [
                        {
                            "title": "政策目标",
                            "content": "内容",
                            "evidence_urls": [primary, extra],
                        }
                    ],
                    "claim_evidence": [
                        {
                            "claim": "主张一",
                            "classification": "verified_fact",
                            "evidence_urls": [primary],
                            "explanation": "说明",
                        }
                    ],
                    "counter_evidence": [],
                    "enterprise_roles": [],
                }
            ]
        }
        html = generate_brief.render_static_deep_reports(data)
        self.assertIn('class="deep-verdict"', html)
        self.assertIn('class="deep-audit"', html)
        self.assertLess(html.index("deep-verdict"), html.index("analysis-section-card"))
        self.assertLess(html.index("analysis-section-card"), html.index("deep-audit"))
        # Primary URL appears only once (in the footer link), not spammed in sub-cards
        self.assertEqual(html.count(primary), 1)
        # Cross-source URL renders with clean source label
        self.assertIn("来源：路透社 ↗", html)

    def test_chip_bill_classified_as_policy_not_technology(self):
        import content_schema

        self.assertEqual(
            content_schema.determine_news_type(
                "finance",
                "特朗普称将让芯片出口管制法案不经签署自动成法",
            ),
            "policy",
        )


class WeChatNotifierTests(unittest.TestCase):
    def test_format_message_and_serverchan_urls(self):
        data = {
            "date": "2026-12-26",
            "updated_at": "08:00",
            "news_items": [{}] * 25,
            "top_events": [
                {
                    "event_title": "芯片出口管制法案推进",
                    "signal_tag": "博弈升温",
                    "delta": "国会通过法案并等待签署",
                    "impact": "国内AI算力供应链采购成本承压",
                }
            ],
            "industry_chain": {
                "chain_name": "先进AI芯片产业链",
                "learning_focus": "利润集中在设计与光刻环节",
            },
        }
        title, body = notify_wechat.format_wechat_message(data)
        self.assertIn("2026-12-26", title)
        self.assertIn("[博弈升温] 芯片出口管制法案推进", body)
        self.assertIn("先进AI芯片产业链", body)
        self.assertIn(notify_wechat.DEFAULT_PAGE_URL, body)

        self.assertEqual(
            notify_wechat.resolve_serverchan_url("SCT12345abc"),
            "https://sctapi.ftqq.com/SCT12345abc.send",
        )
        self.assertEqual(
            notify_wechat.resolve_serverchan_url("sctp9876tXYZ"),
            "https://9876.push.ft07.com/send/sctp9876tXYZ.send",
        )

    def test_notify_from_env_skips_when_unconfigured_and_posts_when_configured(self):
        data = {"date": "2026-12-26", "top_events": [{"event_title": "测试事件"}]}
        skipped = notify_wechat.notify_from_env(data, env={})
        self.assertEqual(skipped["channels"], [])

        captured = []

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return b'{"code": 200, "ok": true}'

        def fake_open(req, timeout=20):
            captured.append((req.full_url, req.data.decode("utf-8")))
            return FakeResp()

        res = notify_wechat.notify_from_env(
            data,
            env={
                "SERVERCHAN_SENDKEY": "SCTdemo",
                "PUSHPLUS_TOKEN": "ppdemo",
                "WXPUSHER_APP_TOKEN": "AT_demo",
                "WXPUSHER_UIDS": "UID_1,UID_2",
            },
            opener=fake_open,
        )
        self.assertEqual(res["channels"], ["serverchan", "pushplus", "wxpusher"])
        self.assertEqual(res["errors"], [])
        self.assertEqual(len(captured), 3)
        self.assertEqual(captured[0][0], "https://sctapi.ftqq.com/SCTdemo.send")
        self.assertEqual(captured[1][0], "https://www.pushplus.plus/send")
        self.assertEqual(captured[2][0], "https://wxpusher.zjiecode.com/api/send/message")


class TopicPriorityAndWorkflowTests(unittest.TestCase):
    def test_rank_news_prefers_core_tech_over_soft_society(self):
        now = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
        tech_item = news_sources.RawNews(
            title="新型AI推理芯片发布",
            summary="AI算力成本下降",
            source_name="机器之心",
            source_url="https://www.jiqizhixin.com/a",
            category_id="tech_ai",
            published_at="2026-12-26T07:00:00+00:00",
            source_tier="vertical",
            source_score=55,
        )
        society_item = news_sources.RawNews(
            title="某地公园举办冬季花展",
            summary="市民前往赏花",
            source_name="中国新闻网-社会",
            source_url="https://www.chinanews.com.cn/s",
            category_id="society",
            published_at="2026-12-26T07:30:00+00:00",
            source_tier="mainstream",
            source_score=75,
        )
        ranked = news_sources.rank_news([society_item, tech_item], limit=2, now=now)
        self.assertEqual(ranked[0].category_id, "tech_ai")

    def test_select_deep_news_boosts_core_domains(self):
        base_scores = {
            "news_importance": 6,
            "reliability": 6,
            "long_term_impact": 6,
            "business_value": 6,
            "follow_up_value": 6,
        }
        items = [
            {
                "id": "soc-1",
                "category_id": "society",
                "title": "地方交通路线调整",
                "event_key": "地方交通路线调整",
                "scores": dict(base_scores),
            },
            {
                "id": "ai-1",
                "category_id": "tech_ai",
                "title": "大模型推理架构突破",
                "event_key": "大模型推理架构突破",
                "scores": dict(base_scores),
            },
        ]
        chosen = ai_analysis.select_deep_news(items, limit=1, min_score=28.0)
        self.assertEqual(chosen[0]["id"], "ai-1")

    def test_workflows_include_redeploy_only_and_wechat_notify(self):
        redeploy = (ROOT / ".github" / "workflows" / "redeploy-pages.yml").read_text(encoding="utf-8")
        daily = (ROOT / ".github" / "workflows" / "daily-brief.yml").read_text(encoding="utf-8")

        self.assertIn('group: "daily-brief-pipeline"', redeploy)
        self.assertIn("--from-latest-history", redeploy)
        self.assertIn("assets/**", redeploy)
        self.assertIn("generate_brief.py", redeploy)

        self.assertIn("notify-wechat:", daily)
        self.assertIn("notify_wechat.py", daily)
        self.assertIn("SERVERCHAN_SENDKEY", daily)
        self.assertIn("PUSHPLUS_TOKEN", daily)
        self.assertIn("WXPUSHER_APP_TOKEN", daily)


if __name__ == "__main__":
    unittest.main()
