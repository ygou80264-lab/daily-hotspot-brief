import unittest
from types import SimpleNamespace

import ai_analysis
import fetch_and_summarize
import generate_brief


def scored_item(item_id, category, title, event_key, score=9):
    return {
        "id": item_id,
        "category_id": category,
        "title": title,
        "event_key": event_key,
        "scores": {
            "news_importance": score,
            "reliability": score,
            "long_term_impact": score,
            "business_value": score,
            "follow_up_value": score,
        },
    }


class ContentQualityRoundTwoTests(unittest.TestCase):
    def test_deep_news_selection_keeps_only_one_article_for_the_same_event(self):
        items = [
            scored_item(
                "world-a",
                "world",
                "习特在G20峰会关税立场相左",
                "习近平与特朗普+在G20峰会就关税政策交锋",
                10,
            ),
            scored_item(
                "world-b",
                "world",
                "特朗普与习近平今年第四度会晤",
                "特朗普与习近平在G20峰会期间会晤",
                10,
            ),
            scored_item("macro-a", "macro", "中国11月经济数据放缓", "中国发布11月经济数据"),
            scored_item("tech-a", "tech_ai", "LG投资AI芯片基板", "LG+投资+芯片基板"),
            scored_item("energy-a", "energy", "全国用电量增长", "全国用电量+增长"),
        ]

        selected = ai_analysis.select_deep_news(items, limit=4, min_score=0)

        selected_ids = {item["id"] for item in selected}
        self.assertEqual(len(selected), 4)
        self.assertIn("world-a", selected_ids)
        self.assertNotIn("world-b", selected_ids)
        self.assertIn("energy-a", selected_ids)

    def test_signal_title_is_not_cut_in_the_middle_of_a_company_name_or_product(self):
        news_items = [
            {
                "id": "tech-01",
                "title": "LG Innotek扩产",
                "summary": "摘要",
                "source_name": "来源",
                "source_url": "https://example.com/news",
            }
        ]
        result = {
            "top_events": [
                {
                    "event_title": "LG Innotek投3万亿韩元扩产半导体基板",
                    "signal_tag": "实质落地",
                    "source_ids": [1],
                    "delta": "公司宣布新的扩产计划。",
                    "why_it_happened": "高端芯片封装需求增加。",
                    "impact": "上游材料和设备需求可能增加。",
                    "blindspot": "公开材料未给出客户名单。",
                    "watch_next": "关注工厂开工时间。",
                }
            ]
        }

        normalized = ai_analysis.normalize_signal_cards(result, news_items)

        self.assertEqual(
            normalized["top_events"][0]["event_title"],
            "LG Innotek投3万亿韩元扩产半导体基板",
        )

    def test_research_jargon_is_translated_into_plain_reader_language(self):
        raw = "这是产能与技术双线爬坡，政策加码与否要看外需，短期难兑现高端收入。"

        actual = ai_analysis.normalize_simplified_text(raw)

        self.assertNotIn("双线爬坡", actual)
        self.assertNotIn("政策加码", actual)
        self.assertNotIn("兑现高端收入", actual)
        self.assertIn("两项建设同步推进", actual)
        self.assertIn("增加政策支持", actual)
        self.assertIn("让高端产品实际带来收入", actual)

    def test_conditional_policy_jargon_becomes_a_complete_plain_sentence(self):
        actual = ai_analysis.normalize_simplified_text("政策加码取决于外需。")

        self.assertEqual(actual, "是否增加政策支持，要看外需。")

    def test_numeric_key_facts_receive_source_and_date_metadata(self):
        url = "https://example.com/metrics"
        trusted = SimpleNamespace(
            source_url=url,
            source_name="国家统计局",
            published_at="2026-12-15T02:00:00+00:00",
            source_tier="official",
            source_evidence=(),
            report_type="official_announcement",
            feed_url="",
            content_text="",
            category_id="macro",
        )
        data = {
            "news_items": [
                {
                    "category_id": "macro",
                    "title": "11月经济数据发布",
                    "source_url": url,
                    "summary": "国家统计局发布数据。",
                    "scores": {},
                    "key_facts": [
                        {
                            "text": "11月工业增加值同比增长4.6%",
                            "source_url": url,
                            "time_basis": "2026年11月",
                        }
                    ],
                }
            ]
        }

        items = fetch_and_summarize.normalize_news_items(data, [trusted])

        fact = items[0]["key_facts"][0]
        self.assertEqual(fact.get("source_name"), "国家统计局")
        self.assertEqual(fact.get("published_at_label"), "2026-12-15 10:00")
        self.assertEqual(fact.get("time_basis"), "2026年11月")
        self.assertEqual(fact.get("source_url"), url)

        prompt = ai_analysis.build_news_prompt(item_count=7)
        self.assertIn('"time_basis"', prompt)
        self.assertIn('"source_name"', prompt)

        html = generate_brief.render_html(
            {
                "date": "2026-12-15",
                "news_items": [],
                "top_events": [],
                "deep_reports": [],
            }
        )
        self.assertIn("关键数字与出处", html)


if __name__ == "__main__":
    unittest.main()
