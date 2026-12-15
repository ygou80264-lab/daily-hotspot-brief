import unittest

import ai_analysis


class ContentPolishTests(unittest.TestCase):
    def test_deep_report_is_limited_to_a_plain_lead_three_risks_and_three_metrics(self):
        report = {
            "event_explanation": "本报告判断：这是一段解释。",
            "background": "",
            "core_logic": "",
            "business_value": "",
            "expectation_gap": "素材未提供关键成本数据，目前只能观察后续变化。",
            "risks": (
                "第一，关税若恢复，商品价格会上升。"
                "第二，供应链调整会增加企业成本。"
                "第三，谈判延后会让企业推迟订单。"
                "第四，不应继续展示的第四项风险。"
            ),
            "watch_metrics": ["指标一", "指标二", "指标三", "指标四"],
            "independent_judgment": (
                "本报告判断：短期稳住比签订长期协议更重要。"
                "第一，双方都承受不起关税恢复。"
                "第二，科技管制仍未解决。"
                "第三，企业需要更长的投资窗口。"
                "第四，这一段不应继续展示。"
            ),
            "claim_evidence": [],
            "counter_evidence": [],
            "enterprise_roles": [],
            "analysis_sections": [
                {"title": "事件", "content": "内容", "evidence_urls": []},
                {"title": "影响", "content": "内容", "evidence_urls": []},
                {"title": "风险", "content": "内容", "evidence_urls": []},
            ],
        }
        news_item = {
            "source_url": "https://example.com/news",
            "source_evidence": [],
            "news_type": "world",
        }

        result = ai_analysis.normalize_deep_report(report, news_item)

        judgment = result["independent_judgment"]
        self.assertTrue(judgment.startswith("短期稳住比签订长期协议更重要。"))
        self.assertNotIn("本报告判断", judgment)
        self.assertNotIn("这一段不应继续展示", judgment)
        self.assertLessEqual(len(judgment), 220)
        self.assertLessEqual(judgment.count("。"), 4)

        self.assertIsInstance(result["risks"], list)
        self.assertEqual(len(result["risks"]), 3)
        self.assertTrue(all(not item.startswith("第") for item in result["risks"]))
        self.assertEqual(result["watch_metrics"], ["指标一", "指标二", "指标三"])
        self.assertNotIn("素材未提供", result["expectation_gap"])
        self.assertIn("公开材料未给出", result["expectation_gap"])

    def test_signal_card_replaces_system_placeholder_with_reader_language(self):
        news_items = [
            {
                "id": "macro-01",
                "title": "宏观新闻",
                "summary": "摘要",
                "source_name": "来源",
                "source_url": "https://example.com/news",
            }
        ]
        result = {
            "top_events": [
                {
                    "event_title": "宏观事件",
                    "signal_tag": "实质落地",
                    "source_ids": [1],
                    "delta": "今天公布了新数据。",
                    "why_it_happened": "前期需求持续走弱。",
                    "impact": "会影响相关行业就业。",
                    "blindspot": "素材未提供融资和库存数据。",
                    "watch_next": "关注下月数据。",
                }
            ],
            "folded_ids": [],
        }

        normalized = ai_analysis.normalize_signal_cards(result, news_items)

        self.assertEqual(len(normalized["top_events"]), 1)
        blindspot = normalized["top_events"][0]["blindspot"]
        self.assertNotIn("素材未提供", blindspot)
        self.assertIn("公开材料未给出", blindspot)

    def test_single_source_language_does_not_expose_internal_material_wording(self):
        actual = ai_analysis.normalize_simplified_text(
            "素材仅引德媒报道，尚无官方确认。"
        )

        self.assertEqual(actual, "目前仅见德媒报道，尚无官方确认。")
        self.assertNotIn("素材", actual)

    def test_long_first_judgment_sentence_is_cut_to_a_plain_short_lead(self):
        report = {
            "independent_judgment": (
                "房地产开发投资降幅扩大至22.1%且大于销售降幅，"
                "说明行业收缩已经传导到投资端，短期很难恢复。"
                "后续要看销售是否回暖。"
            ),
            "risks": [],
            "watch_metrics": [],
            "claim_evidence": [],
            "counter_evidence": [],
            "enterprise_roles": [],
            "analysis_sections": [],
        }
        news_item = {
            "source_url": "https://example.com/news",
            "source_evidence": [],
            "news_type": "macro",
        }

        result = ai_analysis.normalize_deep_report(report, news_item)

        first_sentence = result["independent_judgment"].split("。", 1)[0]
        self.assertLessEqual(len(first_sentence), 35)
        self.assertEqual(
            first_sentence,
            "房地产开发投资降幅扩大至22.1%且大于销售降幅",
        )

    def test_prompts_require_claim_attribution_and_short_reader_output(self):
        news_prompt = ai_analysis.build_news_prompt(item_count=7)
        deep_prompt = ai_analysis.build_deep_report_prompt(
            {
                "title": "某机构指控某公司",
                "source_name": "单一来源",
                "source_url": "https://example.com/news",
                "summary": "目前只有一方说法。",
                "source_type": "original_report",
                "verification_status": "single_source",
                "source_evidence": [],
                "key_facts": [],
                "source_excerpt": "",
            }
        )

        self.assertIn("谁提出指控", news_prompt)
        self.assertIn("不得写成既定事实", news_prompt)
        self.assertIn("第一句不超过 35 字", deep_prompt)
        self.assertIn("risks 最多 3 条", deep_prompt)
        self.assertIn("watch_metrics 最多 3 条", deep_prompt)


if __name__ == "__main__":
    unittest.main()
