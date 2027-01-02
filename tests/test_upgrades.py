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

    def test_history_index_compact_single_row_and_dropdown_selector(self):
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
        self.assertIn('class="history-pill is-current" aria-current="page" title="2026-12-20">12-20</span>', html_index)
        self.assertIn('<a href="./history/2026-12-19.html" title="2026-12-19">12-19</a>', html_index)
        self.assertIn('class="history-select"', html_index)
        self.assertIn(">2026-12-01</option>", html_index)
        # Only 7 recent pills rendered in the single-row strip
        self.assertNotIn('title="2026-12-13">12-13</a>', html_index)

        html_hist = generate_brief.render_history_index(
            data,
            history_prefix="./",
            home_href="../",
        )
        self.assertIn('<a href="./2026-12-19.html" title="2026-12-19">12-19</a>', html_hist)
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
            self.assertIn(".history-select", (dist / "style.css").read_text(encoding="utf-8"))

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

    def test_noise_filter_drops_routine_fluff_but_keeps_major_moves(self):
        self.assertTrue(news_sources.is_noise_news("12月28日央行开展560亿元隔夜逆回购操作"))
        self.assertTrue(news_sources.is_noise_news("12月28日人民币对美元中间价报6.7017 下调13个基点"))
        self.assertTrue(news_sources.is_noise_news("冰雪经济焕新升级：一图读懂“冷资源”释放“热动能”"))
        self.assertTrue(news_sources.is_noise_news("荣耀官宣首款7英寸阔屏手机，定档1月4日发布"))
        self.assertTrue(news_sources.is_noise_news("Z世代用AI聊天机器人解读塔罗牌"))
        self.assertFalse(news_sources.is_noise_news("央行宣布降息25个基点并开展逆回购操作"))
        self.assertFalse(news_sources.is_noise_news("人民币对美元中间价创历史新高"))

    def test_cross_source_dedup_merges_same_event_urls(self):
        items = [
            {
                "title": "特朗普称将让芯片出口管制法案不经签署自动成法",
                "event_key": "特朗普+自动成法+芯片出口管制法案",
                "source_url": "https://www.cnbc.com/chip-bill",
                "scores": {"news_importance": 9, "reliability": 8, "long_term_impact": 8, "business_value": 8, "follow_up_value": 8},
            },
            {
                "title": "特朗普称不会签署芯片出口管制法案，让其自动成法",
                "event_key": "特朗普+不签署+芯片出口管制法案",
                "source_url": "https://www.bbc.com/chip-bill",
                "scores": {"news_importance": 8, "reliability": 8, "long_term_impact": 8, "business_value": 7, "follow_up_value": 7},
            },
        ]
        deduped = ai_analysis.deduplicate_structured_news(items)
        self.assertEqual(len(deduped), 1)
        self.assertIn("https://www.bbc.com/chip-bill", deduped[0]["merged_source_urls"])

    def test_select_deep_news_penalizes_recent_repeat_and_thin_blurb(self):
        base = {
            "news_importance": 8,
            "reliability": 8,
            "long_term_impact": 8,
            "business_value": 8,
            "follow_up_value": 8,
        }
        with tempfile.TemporaryDirectory() as tmp:
            hist_dir = Path(tmp)
            (hist_dir / "2026-12-27.json").write_text(
                json.dumps(
                    {
                        "date": "2026-12-27",
                        "deep_reports": [
                            {"title": "特朗普拟签署芯片出口管制法案，引发全球供应链震荡"}
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            items = [
                {
                    "id": "repeat-1",
                    "category_id": "politics_policy",
                    "title": "特朗普称将让芯片出口管制法案不经签署自动成法",
                    "summary": "特朗普表示不会签署该法案。",
                    "event_key": "特朗普+芯片出口管制法案",
                    "source_excerpt": "短讯" * 40,
                    "key_facts": [],
                    "scores": dict(base),
                },
                {
                    "id": "thin-1",
                    "category_id": "world",
                    "title": "伊朗负责人宣称核活动比以往更强并无意允许核查",
                    "summary": "单方口头表态。",
                    "event_key": "伊朗+核活动表态",
                    "source_excerpt": "短讯" * 40,
                    "key_facts": [],
                    "scores": dict(base),
                },
                {
                    "id": "rich-1",
                    "category_id": "macro",
                    "title": "前十个月台湾对美出口超大陆，美对台贸易逆差破1980亿美元",
                    "summary": "半导体与AI服务器出口大增推动贸易结构转变。",
                    "event_key": "台湾对美出口+超过大陆",
                    "source_excerpt": "详实报道" * 200,
                    "key_facts": [{"text": "逆差1980亿美元"}, {"text": "前10个月数据"}],
                    "scores": dict(base),
                },
            ]
            chosen = ai_analysis.select_deep_news(
                items,
                limit=1,
                min_score=28.0,
                history_dir=hist_dir,
                today="2026-12-28",
            )
            self.assertEqual(chosen[0]["id"], "rich-1")

    def test_clean_reader_title_and_live_tech_feeds(self):
        self.assertEqual(
            ai_analysis.clean_reader_title("BBC中文报道：香港资料外泄激增"),
            "香港资料外泄激增",
        )
        feed_names = {entry[0] for entry in news_sources.FEED_DEFINITIONS}
        self.assertIn("量子位", feed_names)
        self.assertIn("TechCrunch", feed_names)
        self.assertIn("CNBC-Tech", feed_names)
        self.assertNotIn("36氪", feed_names)
        self.assertNotIn("机器之心", feed_names)

    def test_editorial_ui_elements_and_top5_deep_jump_link(self):
        data = {
            "date": "2027-01-02",
            "updated_at": "09:12",
            "news_items": [
                {
                    "id": "policy-01",
                    "category_id": "politics_policy",
                    "title": "中国AI法草案征求意见",
                    "source_name": "联合早报",
                    "source_url": "https://example.com/ai-law",
                    "summary": "草案提出高风险场景监管与处置要求。",
                }
            ],
            "sections": [],
            "top_events": [
                {
                    "event_title": "中国AI法草案征求意见",
                    "signal_tag": "实质落地",
                    "source_ids": [1],
                    "delta": "草案公开征求意见。",
                    "why_it_happened": "补齐高风险AI监管框架。",
                    "impact": "模型厂商需加强安全评估。",
                    "blindspot": "实施细则尚未发布。",
                    "watch_next": "征求意见截止后的修订稿。",
                }
            ],
            "deep_reports": [
                {
                    "status": "complete",
                    "news_id": "policy-01",
                    "title": "中国AI法草案征求意见",
                    "news_type_label": "政策新闻",
                    "source_name": "联合早报",
                    "source_url": "https://example.com/ai-law",
                    "independent_judgment": "高风险AI监管正式进入立法轨道。后续关注细则落地。",
                }
            ],
            "industry_chain": {
                "chain_name": "新能源储能产业链",
                "core_nodes": [
                    {"stage": "上游", "node_title": "锂电材料"},
                    {"stage": "中游", "node_title": "电芯与系统集成"},
                    {"stage": "下游", "node_title": "电网与户储"},
                ],
                "trigger_explanation": "借储能订单增长学习该链条。",
                "learning_focus": "利润集中在电芯与BMS环节。",
            },
        }
        html = generate_brief.render_html(data)
        self.assertIn('id="readProgressBar"', html)
        self.assertIn('id="fontBtn"', html)
        self.assertIn('id="tabBar"', html)
        self.assertIn('data-tab-btn="signals"', html)
        self.assertIn('data-tab-btn="deep"', html)
        self.assertIn('data-tab-btn="chain"', html)
        self.assertIn('data-tab-btn="all"', html)
        self.assertIn('class="signal-tag">实质落地</span>', html)
        self.assertIn('data-jump-deep="deep-report-1"', html)
        self.assertIn('id="deep-report-1"', html)
        self.assertIn('class="chain-flow-nodes"', html)
        self.assertIn('id="dateSwitcherMount"', html)

        _, msg = notify_wechat.format_wechat_message(data)
        self.assertIn("### 今日深度一句看", msg)
        self.assertIn("高风险AI监管正式进入立法轨道。", msg)

    def test_top5_deep_alignment_policy_dedup_and_7day_chain_avoid(self):
        import content_schema

        self.assertEqual(
            content_schema.determine_news_type("tech_ai", "习近平2027年新年贺词聚焦AI发展"),
            "policy",
        )
        self.assertEqual(
            content_schema.determine_news_type("tech_ai", "美国候任众议长呼吁暂停先进AI模型研发"),
            "policy",
        )
        self.assertEqual(
            content_schema.determine_news_type("tech_ai", "中国AI法草案征求意见"),
            "policy",
        )

        base = {
            "news_importance": 8,
            "reliability": 8,
            "long_term_impact": 8,
            "business_value": 8,
            "follow_up_value": 8,
        }
        items = [
            {
                "id": "r-1",
                "category_id": "tech_ai",
                "title": "美国候任众议长呼吁暂停先进AI模型研发",
                "summary": "口头呼吁。",
                "event_key": "众议长+呼吁暂停AI研发",
                "scores": dict(base),
            },
            {
                "id": "g-1",
                "category_id": "macro",
                "title": "手机、冰箱等品类2027年退出中国国补范围",
                "summary": "2027年国补目录调整。",
                "event_key": "手机冰箱+退出国补",
                "scores": dict(base),
            },
            {
                "id": "g-2",
                "category_id": "business_industry",
                "title": "中国2027年国补新增扫地机器人与新能源车补贴",
                "summary": "2027年国补新增品类。",
                "event_key": "扫地机器人+纳入国补",
                "scores": dict(base),
            },
            {
                "id": "top-1",
                "category_id": "finance",
                "title": "恒大地产破产且碧桂园暂停外债偿还",
                "summary": "两家头部房企债务出清加速。",
                "event_key": "恒大破产+碧桂园暂停外债",
                "scores": dict(base),
            },
        ]
        top_events = [{"signal_tag": "实质落地", "source_ids": [4]}]
        chosen = ai_analysis.select_deep_news(items, limit=2, min_score=20.0, top_events=top_events)
        chosen_ids = [item["id"] for item in chosen]
        self.assertEqual(chosen_ids[0], "top-1")
        # Cannot select both g-1 and g-2 (same policy topic: 国补)
        self.assertFalse("g-1" in chosen_ids and "g-2" in chosen_ids)

        chain_prompt = ai_analysis.build_industry_chain_prompt(
            items,
            recent_chains=["AI算力芯片与服务器产业链", "工业巡检机器人产业链"],
        )
        self.assertIn("7天防重复要求", chain_prompt)
        self.assertIn("AI算力芯片与服务器产业链", chain_prompt)

        news_prompt = ai_analysis.build_news_prompt(item_count=5)
        self.assertIn("反例（禁止）", news_prompt)
        self.assertIn("正例（要求）", news_prompt)

    def test_deep_report_structured_verdict_progressive_disclosure_and_filler_filter(self):
        import content_schema

        primary = "https://www.ithome.com/1/050/858.htm"
        raw_report = {
            "event_explanation": "据报道，美候任众议长呼吁暂停先进AI研发。",
            "background": "过去一年AI安全事件频发。",
            "core_logic": "安全议程抬头，但科技巨头巨额资本开支形成反向制约。",
            "expectation_gap": "市场误以为短期就能立法落地，实际尚无草案。",
            "business_value": "短期主要拉长合规审查周期。",
            "independent_judgment": (
                "表态是监管转向信号，但距落地尚远。"
                "理由：一是暂停范围与法律工具未明确；二是巨额AI投资形成反向约束；三是民主党接管国会只是议程起点。"
            ),
            "risks": ["监管推进拉长研发周期"],
            "watch_metrics": ["国会是否提出安全法案"],
            "trends": {
                "short_term": {"judgment": "短期停留在表态阶段", "evidence": "尚无法案", "uncertainty": "是否举行听证"},
                "medium_term": {"judgment": "中期合规审查趋严", "evidence": "安全事件增多", "uncertainty": "两党博弈结果"},
                "long_term": {"judgment": "安全约束常态化", "evidence": "行业体量扩大", "uncertainty": "国际竞争压力"},
            },
            "analysis_sections": [
                {"title": "技术原理：暂停边界不清", "content": "缺乏先进模型判定标准，难以一刀切。", "evidence_urls": [primary]},
                {"title": "宏观驱动：公开材料未给出利率与政策信息", "content": "公开材料未给出具体利率与政策变化。", "evidence_urls": [primary]},
                {"title": "商业化路径：资本与监管拉扯", "content": "巨头已投入巨额算力基础设施。", "evidence_urls": [primary]},
            ],
            "claim_evidence": [
                {"claim": "杰弗里斯呼吁暂停先进AI研发", "classification": "verified_fact", "evidence_urls": [primary], "explanation": "单一来源报道"}
            ],
            "counter_evidence": [
                {"claim": "可能仅是政治表态", "explanation": "尚无草案", "evidence_urls": [primary]}
            ],
            "enterprise_roles": [],
        }
        news_item = {"id": "tech-01", "source_url": primary, "source_evidence": [], "news_type": "policy"}
        normalized = ai_analysis.normalize_deep_report(raw_report, news_item)
        # Filler section dropped, 2 substantive sections kept and validated cleanly
        self.assertEqual(len(normalized["analysis_sections"]), 2)
        self.assertTrue(all("公开材料未给出利率" not in s["title"] for s in normalized["analysis_sections"]))
        self.assertEqual(content_schema.validate_deep_report(normalized, {primary}), [])

        html = generate_brief.render_static_deep_reports(
            {
                "deep_reports": [
                    {
                        **raw_report,
                        "status": "complete",
                        "title": "美国候任众议长呼吁暂停先进AI模型研发",
                        "source_name": "IT之家",
                        "source_url": primary,
                        "news_type_label": "政策新闻",
                    }
                ]
            }
        )
        self.assertIn('class="deep-verdict-lead">表态是监管转向信号，但距落地尚远。</p>', html)
        self.assertIn('class="deep-verdict-reasons"', html)
        self.assertIn("<li>暂停范围与法律工具未明确</li>", html)
        self.assertIn('class="deep-insights"', html)
        self.assertIn('class="deep-more"', html)
        self.assertIn('class="trend-judgment"', html)
        # Filler section automatically skipped on render even for historical raw JSON
        self.assertNotIn("公开材料未给出利率与政策信息", html)
        self.assertIn("技术原理：暂停边界不清", html)

    def test_first_principles_feynman_and_unified_industry_chain(self):
        import content_schema

        primary = "https://www.ifanr.com/1706080"
        other = "https://www.dw.com/zh/ai-law"
        deep_prompt = ai_analysis.build_deep_report_prompt(
            {
                "id": "tech-01",
                "title": "马斯克发布Grok 5 Beta",
                "source_name": "爱范儿",
                "source_url": primary,
                "summary": "使用22万张GPU训练11天。",
            }
        )
        self.assertIn("第一性原理", deep_prompt)
        self.assertIn("通俗解读", deep_prompt)
        self.assertIn("严禁强行套用", deep_prompt)
        self.assertIn('"first_principles"', deep_prompt)
        self.assertIn('"feynman_explanation"', deep_prompt)

        chain_prompt = ai_analysis.build_industry_chain_prompt(
            [{"id": "tech-01", "title": "马斯克发布Grok 5 Beta", "summary": "22万张GPU", "source_url": primary}]
        )
        self.assertIn("第一性原理", chain_prompt)
        self.assertIn("通俗解读", chain_prompt)
        self.assertIn("严禁强行套用", chain_prompt)
        self.assertIn('"first_principles"', chain_prompt)
        self.assertIn('"feynman_explanation"', chain_prompt)
        self.assertIn('"self_test_answer"', chain_prompt)

        # Deep report thinking pair normalization & rendering
        deep_norm = ai_analysis.normalize_deep_report(
            {
                "event_explanation": "事件说明",
                "background": "背景说明",
                "core_logic": "核心逻辑",
                "business_value": "商业影响",
                "expectation_gap": "预期差",
                "independent_judgment": "结论清晰。理由：一是成本下降；二是门槛抬高。",
                "first_principles": {
                    "core_essence": "本质是用架构效率替代单纯堆参数。",
                    "hard_constraint": "受限于高质量工程训练数据与算力供给。",
                },
                "feynman_explanation": "就像把普通发动机改造成涡轮增压，排量更小反而跑得更省油。所以真正要看的是实测油耗。",
                "risks": ["自评偏差风险"],
                "watch_metrics": ["第三方复现分数"],
                "trends": {
                    "short_term": {"judgment": "短期吸引试用", "evidence": "五折定价", "uncertainty": "口碑"},
                    "medium_term": {"judgment": "中期看大参数版", "evidence": "训练中", "uncertainty": "进度"},
                    "long_term": {"judgment": "长期看工程生态", "evidence": "数据壁垒", "uncertainty": "开源竞争"},
                },
                "analysis_sections": [
                    {"title": "技术原理", "content": "循环式架构。", "evidence_urls": [primary]},
                    {"title": "商业化路径", "content": "低价API获客。", "evidence_urls": [primary]},
                ],
                "claim_evidence": [
                    {"claim": "1.8万亿参数", "classification": "verified_fact", "evidence_urls": [primary], "explanation": "官方数据"}
                ],
                "counter_evidence": [{"claim": "综合分落后", "explanation": "60对65", "evidence_urls": [primary]}],
                "enterprise_roles": [],
            },
            {"id": "tech-01", "source_url": primary, "source_evidence": [], "news_type": "technology"},
        )
        self.assertEqual(content_schema.validate_deep_report(deep_norm, {primary}), [])
        deep_html = generate_brief.render_static_deep_reports(
            {"deep_reports": [{**deep_norm, "status": "complete", "title": "Grok 5发布", "source_url": primary, "source_name": "爱范儿"}]}
        )
        self.assertIn("底层逻辑", deep_html)
        self.assertIn("通俗解读", deep_html)
        self.assertNotIn("费曼白话讲透", deep_html)
        self.assertIn("本质是用架构效率替代单纯堆参数", deep_html)
        self.assertIn("涡轮增压", deep_html)

        # Industry chain trigger matching prioritizes core_nodes[].evidence_urls over keyword guess
        all_items = [
            {"id": "pol-01", "title": "人工智能法草案征求意见", "summary": "AI监管", "source_name": "德国之声", "url": other, "source_url": other},
            {"id": "tech-01", "title": "马斯克发布Grok 5 Beta", "summary": "22万张GPU训练", "source_name": "爱范儿", "url": primary, "source_url": primary},
        ]
        chain = {
            "chain_name": "人工智能大模型训练与算力基础设施产业链",
            "trigger_explanation": "Grok 5 动用22万张GPU训练11天。",
            "learning_focus": "算力供应商比模型公司更容易先赚到钱。",
            "first_principles": {
                "core_essence": "算力是训练大模型的不可替代物理原料。",
                "hard_constraint": "高端GPU制造产能受限。",
            },
            "feynman_explanation": "就像淘金先买铁锹，卖铲子的最先稳稳收钱。所以看这条链最关键是看GPU出货。",
            "self_test_question": "训练万亿参数模型最先付钱给哪一环？",
            "self_test_answer": "最先付钱给上游GPU芯片供应商，因为没有算力就无法开工训练。",
            "macro_overview": {
                "profit_pool": "利润集中在上游芯片。",
                "profit_pool_plain": "卖铲子最赚钱。",
                "key_kpi": "GPU出货量",
                "expectation_gap": "市场只看模型跑分，忽视算力成本。",
            },
            "core_nodes": [
                {
                    "stage": "上游",
                    "node_title": "GPU算力芯片",
                    "summary": "提供训练芯片",
                    "plain_explanation": "大模型训练的发动机。",
                    "business_model": "硬件销售",
                    "moat_and_power": "供应高度集中",
                    "representative_players": "NVIDIA（英伟达）",
                    "business_evidence": "使用22万张GPU",
                    "evidence_urls": [primary],
                    "news_catalyst": "【实质订单驱动】大规模采购GPU。",
                }
            ],
            "cognitive_takeaway": {"tag": "#卖水人逻辑", "insight": "卡位上游瓶颈更稳赚钱。"},
        }
        matched = generate_brief.find_chain_trigger_item(chain, all_items, all_items)
        self.assertIsNotNone(matched)
        self.assertEqual(matched["source_name"], "爱范儿")
        self.assertEqual(content_schema.validate_industry_chain(chain, {primary}), [])

        chain_with_src = {**chain, "source_name": "爱范儿", "source_url": primary}
        chain_html = generate_brief.render_unified_industry_chain(chain_with_src)
        self.assertIn('class="chain-hub"', chain_html)
        self.assertIn("底层逻辑", chain_html)
        self.assertIn("通俗解读", chain_html)
        self.assertIn("延伸思考", chain_html)
        self.assertNotIn("费曼白话讲透", chain_html)
        self.assertNotIn("费曼输出自测", chain_html)
        self.assertIn('class="chain-quiz-answer"', chain_html)
        self.assertIn("触发新闻：爱范儿 ↗", chain_html)
        # Single unified card: no nested outer advanced-section drawer
        self.assertNotIn("展开看完整上下游与利润分配", chain_html)
        # Chain name appears once, not duplicated across two stacked cards
        self.assertEqual(chain_html.count("人工智能大模型训练与算力基础设施产业链"), 1)

    def test_signal_cards_filter_bar_domain_source_direct_link_and_essence(self):
        news_items = [
            {
                "id": "fin-01",
                "category_id": "finance",
                "category_name": "财经与金融",
                "title": "恒大地产破产",
                "summary": "法院裁定破产。",
                "source_name": "联合早报",
                "source_url": "https://www.zaobao.com.sg/a",
            },
            {
                "id": "fin-02",
                "category_id": "finance",
                "category_name": "财经与金融",
                "title": "碧桂园暂停外债偿还",
                "summary": "外债暂停偿还。",
                "source_name": "BBC中文",
                "source_url": "https://www.bbc.com/b",
            },
            {
                "id": "tech-01",
                "category_id": "tech_ai",
                "category_name": "科技与人工智能",
                "title": "AI法草案征求意见",
                "summary": "公开征求意见。",
                "source_name": "德国之声",
                "source_url": "https://www.dw.com/c",
            },
        ]
        normalized = ai_analysis.normalize_signal_cards(
            {
                "top_events": [
                    {
                        "event_title": "恒大破产且碧桂园停偿外债",
                        "signal_tag": "实质落地",
                        "source_ids": [1, 2],
                        "delta": "两家头部房企同日进入破产与停偿新阶段。",
                        "essence": "房企风险处置从展期拖延正式进入出清核销阶段。",
                        "why_it_happened": "销售与融资持续萎缩导致现金流耗尽。",
                        "impact": "烂尾楼交付与银行涉房贷款质量同步承压。",
                        "blindspot": "公开材料未给出具体回收率与清偿方案。",
                        "watch_next": "观察破产管理人资产处置进度。",
                    },
                    {
                        "event_title": "中国AI法草案公开征求意见",
                        "signal_tag": "博弈升温",
                        "source_ids": [3],
                        "delta": "首次在草案中提出极端失控情形下的关闭销毁机制。",
                        "essence": "监管从鼓励试水转向为失控风险划法律底线。",
                        "why_it_happened": "智能体能力扩张引发安全担忧。",
                        "impact": "AI企业合规与安全评测成本将明显上升。",
                        "blindspot": "罚款标准与触发门槛尚未公布。",
                        "watch_next": "关注后续审议稿条款变化。",
                    },
                ]
            },
            news_items,
        )
        self.assertEqual(len(normalized["top_events"]), 2)
        self.assertEqual(
            normalized["top_events"][0]["essence"],
            "房企风险处置从展期拖延正式进入出清核销阶段。",
        )

        html = generate_brief.render_static_top_events(
            {
                "news_items": news_items,
                "top_events": normalized["top_events"],
                "deep_reports": [],
            }
        )
        self.assertIn('class="signal-filter-bar"', html)
        self.assertIn("全部 2", html)
        self.assertIn("实质落地 1", html)
        self.assertIn("博弈升温 1", html)
        self.assertIn('class="signal-card is-landed is-lead"', html)
        self.assertIn('class="signal-domain">财经金融</span>', html)
        self.assertIn('class="signal-domain">科技与AI</span>', html)
        self.assertIn("联合早报 等2源", html)
        self.assertIn("德国之声 · 单源", html)
        self.assertIn('class="signal-src-link" href="https://www.zaobao.com.sg/a"', html)
        self.assertIn("联合早报原文 ↗", html)
        self.assertIn("一句本质", html)
        self.assertIn("房企风险处置从展期拖延正式进入出清核销阶段。", html)

    def test_authoritative_json_feeds_cross_language_corroboration_and_period_digests(self):
        import period_digest

        # 1. Gov.cn official JSON parser
        gov_payload = json.dumps(
            [
                {
                    "TITLE": "国务院关于修改和废止部分行政法规的决定",
                    "SUB_TITLE": "优化营商环境配套法规调整",
                    "URL": "https://www.gov.cn/zhengce/content/202612/content_7090197.htm",
                    "DOCRELPUBTIME": "2026-12-31",
                }
            ],
            ensure_ascii=False,
        )
        gov_items = news_sources.parse_gov_cn_policies(
            gov_payload,
            "中国政府网-最新政策",
            "politics_policy",
        )
        self.assertEqual(len(gov_items), 1)
        self.assertEqual(gov_items[0].source_tier, "official")
        self.assertEqual(gov_items[0].report_type, "official_announcement")
        self.assertEqual(gov_items[0].source_score, 100)

        # 2. WallstreetCN JSON parser
        wscn_payload = json.dumps(
            {
                "data": {
                    "items": [
                        {
                            "resource": {
                                "title": "民主党接管国会，市场担心党争僵局，现实却可能是共同增支？",
                                "uri": "https://wallstreetcn.com/articles/3789428",
                                "display_time": 1798873662,
                                "content_short": "分裂政府未必带来财政收敛，财政赤字仍有扩大风险。",
                            }
                        }
                    ]
                }
            },
            ensure_ascii=False,
        )
        wscn_items = news_sources.parse_wallstreetcn_items(
            wscn_payload,
            "华尔街见闻-要闻",
            "macro",
        )
        self.assertEqual(len(wscn_items), 1)
        self.assertEqual(wscn_items[0].source_tier, "mainstream")
        self.assertIn("wallstreetcn.com", wscn_items[0].source_url)

        # 3. Cross-language Chinese <-> English event corroboration & multi-source rank boost
        en_item = news_sources.RawNews(
            title="Trump says US launches airstrikes against Iran, warns on energy assets",
            summary="President Trump said US military carried out airstrikes on Iran.",
            source_name="CNBC",
            source_url="https://www.cnbc.com/2027/01/01/us-launches-airstrikes-iran.html",
            category_id="world",
            published_at="2027-01-02T01:00:00+00:00",
            source_tier="mainstream",
            source_score=75,
        )
        zh_item = news_sources.RawNews(
            title="特朗普称美军已对伊朗发动空袭并警告能源资产风险",
            summary="美军空袭伊朗，特朗普警告若伊朗报复地区能源设施将遭打击。",
            source_name="华尔街见闻-要闻",
            source_url="https://wallstreetcn.com/articles/999001",
            category_id="world",
            published_at="2027-01-02T01:15:00+00:00",
            source_tier="mainstream",
            source_score=75,
        )
        self.assertTrue(news_sources.is_same_event(en_item, zh_item))
        deduped = news_sources.deduplicate_news([en_item, zh_item])
        self.assertEqual(len(deduped), 1)
        self.assertEqual(len(deduped[0].source_evidence), 2)
        self.assertGreater(
            news_sources._rank_score(deduped[0]),
            news_sources._rank_score(en_item),
        )

        # 4. Multi-horizon period_digest over real archived history
        digests = period_digest.build_period_digests(ROOT / "history", anchor_date="2027-01-02")
        keys = [p["key"] for p in digests["periods"]]
        self.assertEqual(keys, ["week", "month", "quarter", "year"])
        week = digests["periods"][0]
        self.assertGreaterEqual(week["days_count"], 5)
        self.assertTrue(week["recurring_threads"])
        self.assertTrue(week["milestones"])
        self.assertTrue(week["industry_chains"])
        # Strict hard caps ensure long horizons (quarter/year) never grow unbounded
        for p in digests["periods"]:
            self.assertLessEqual(len(p["domain_distribution"]), 4)
            self.assertLessEqual(len(p["recurring_threads"]), 3)
            self.assertLessEqual(len(p["milestones"]), 8)
            self.assertLessEqual(len(p["industry_chains"]), 8)

        # 5. HTML renders 5-tab bar with Macro Cycle tab and compact drawers
        sample = dict(generate_brief.SAMPLE_DATA)
        sample["period_digests"] = digests
        html = generate_brief.render_html(sample)
        self.assertIn('data-tab-btn="macro"', html)
        self.assertIn('data-tab-panel="macro"', html)
        self.assertIn('class="period-hub"', html)
        self.assertIn('class="period-drawer"', html)
        self.assertIn("周度复盘", html)
        self.assertIn("月度复盘", html)
        self.assertIn("季度复盘", html)
        self.assertIn("年度脉络", html)
        self.assertIn("is-smart-multi", html)
        self.assertIn("is-smart-policy", html)
        self.assertIn("news-policy-strip", html)
        self.assertIn("card-direct-links", html)

    def test_star_ratings_scale_by_importance_in_web_and_wechat(self):
        top_sig_stars = generate_brief.compute_signal_stars(
            {"signal_tag": "实质落地"},
            rank_index=1,
            corrob_count=2,
            is_official=True,
            has_deep=True,
        )
        mid_sig_stars = generate_brief.compute_signal_stars(
            {"signal_tag": "博弈升温"},
            rank_index=4,
            corrob_count=1,
            is_official=False,
            has_deep=False,
        )
        talk_sig_stars = generate_brief.compute_signal_stars(
            {"signal_tag": "情绪嘴炮"},
            rank_index=5,
            corrob_count=1,
        )
        self.assertEqual(top_sig_stars, 5)
        self.assertEqual(mid_sig_stars, 3)
        self.assertEqual(talk_sig_stars, 2)
        self.assertGreater(top_sig_stars, mid_sig_stars)
        self.assertGreater(mid_sig_stars, talk_sig_stars)

        high_news_stars = generate_brief.compute_news_stars(
            {
                "importance": "high",
                "source_tier": "official",
                "verification_status": "multi_source",
                "scores": {"news_importance": 9, "long_term_impact": 9, "business_value": 8},
            }
        )
        low_news_stars = generate_brief.compute_news_stars(
            {
                "importance": "normal",
                "source_tier": "vertical",
                "verification_status": "single_source",
                "scores": {"news_importance": 6, "long_term_impact": 5, "business_value": 5},
            }
        )
        self.assertEqual(high_news_stars, 5)
        self.assertLessEqual(low_news_stars, 3)

        title, body = notify_wechat.format_wechat_message(
            {
                "date": "2027-01-02",
                "top_events": [
                    {"event_title": "重磅政策正式落地", "signal_tag": "实质落地", "source_ids": [1, 2]},
                    {"event_title": "高层口头喊话", "signal_tag": "情绪嘴炮", "source_ids": [3]},
                ],
            }
        )
        self.assertIn("洞见 · 2027-01-02", title)
        self.assertIn("★★★★★ [实质落地] 重磅政策正式落地", body)
        self.assertIn("★★ [情绪嘴炮] 高层口头喊话", body)

    def test_plan_d_balanced_policy_quota_strict_dedup_and_ui_filter(self):
        base = {
            "news_importance": 8,
            "reliability": 8,
            "long_term_impact": 8,
            "business_value": 8,
            "follow_up_value": 8,
        }
        items = [
            # Domestic official policy
            {
                "id": "pol-dom-1",
                "category_id": "politics_policy",
                "news_type": "policy",
                "source_tier": "official",
                "source_name": "中国政府网-最新政策",
                "source_url": "https://www.gov.cn/zhengce/1.htm",
                "title": "国务院印发2027年人工智能安全与数据合规行政法规",
                "summary": "明确高风险模型备案与评估要求。",
                "policy_note": "国务院发布新行政法规，年内实施。",
                "event_key": "国务院+人工智能安全行政法规",
                "scores": dict(base),
            },
            # Duplicate angle of domestic AI policy (must be deduped across BOTH policy & general!)
            {
                "id": "pol-dom-dup",
                "category_id": "tech_ai",
                "news_type": "policy",
                "source_tier": "mainstream",
                "source_name": "联合早报",
                "source_url": "https://www.zaobao.com/ai-reg",
                "title": "中国人工智能安全法与数据合规草案细则引发大模型厂商关注",
                "summary": "企业评估合规成本。",
                "event_key": "人工智能安全法+厂商关注",
                "scores": dict(base),
            },
            # Global policy (US chip export bill)
            {
                "id": "pol-glo-1",
                "category_id": "world",
                "news_type": "policy",
                "source_tier": "mainstream",
                "source_name": "路透社",
                "source_url": "https://www.reuters.com/chip-bill",
                "title": "美国涉华芯片出口管制法案未签署生效",
                "summary": "要求追踪芯片防走私并推动盟友收紧设备出口。",
                "policy_note": "美方涉华芯片法案生效。",
                "event_key": "美国+芯片出口管制法案生效",
                "scores": dict(base),
            },
            # Reaction duplicate of the same US chip bill (must NOT enter general OR 2nd policy!)
            {
                "id": "pol-glo-dup",
                "category_id": "politics_policy",
                "news_type": "policy",
                "source_tier": "mainstream",
                "source_name": "华尔街见闻",
                "source_url": "https://wallstreetcn.com/chip-react",
                "title": "中国商务部回应美国芯片出口禁令并警告采取反制措施",
                "summary": "商务部回应涉华芯片法案。",
                "event_key": "商务部+回应芯片法案反制",
                "scores": dict(base),
            },
            # 3 distinct general deep candidates
            {
                "id": "gen-1",
                "category_id": "tech_ai",
                "news_type": "technology",
                "source_tier": "mainstream",
                "source_name": "量子位",
                "source_url": "https://example.com/gen-1",
                "title": "英伟达新一代推理集群实测成本下降四成",
                "summary": "新型互联架构降低单位推理能耗。",
                "event_key": "英伟达+推理集群降本",
                "scores": dict(base),
            },
            {
                "id": "gen-2",
                "category_id": "finance",
                "news_type": "finance",
                "source_tier": "mainstream",
                "source_name": "华尔街见闻",
                "source_url": "https://example.com/gen-2",
                "title": "HBM存储芯片现货报价季度涨幅扩大至五成",
                "summary": "AI服务器需求推动存储大厂满产。",
                "event_key": "HBM存储芯片+涨价五成",
                "scores": dict(base),
            },
            {
                "id": "gen-3",
                "category_id": "business_industry",
                "news_type": "business",
                "source_tier": "mainstream",
                "source_name": "BBC中文",
                "source_url": "https://example.com/gen-3",
                "title": "国产宽体客机C929进入机身大部件联合制造阶段",
                "summary": "多家航空复合材料供应商进入验证名单。",
                "event_key": "C929+大部件联合制造",
                "scores": dict(base),
            },
        ]

        selected = ai_analysis.select_deep_news(
            items,
            limit=3,
            policy_limit=2,
            min_score=20.0,
        )
        self.assertEqual(len(selected), 5)
        ids = [item["id"] for item in selected]
        # Zero duplicates: neither duplicate reaction/angle enters ANY of the 5 slots
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotIn("pol-dom-dup", ids)
        self.assertNotIn("pol-glo-dup", ids)

        general_picks = [item for item in selected if item["deep_track"] == "general"]
        policy_picks = [item for item in selected if item["deep_track"] == "policy"]
        self.assertEqual(len(general_picks), 3)
        self.assertEqual(len(policy_picks), 2)
        self.assertEqual(
            {p["policy_scope"] for p in policy_picks},
            {"domestic", "global"},
        )
        self.assertEqual({p["id"] for p in policy_picks}, {"pol-dom-1", "pol-glo-1"})

        # Policy prompt includes dedicated policy_breakdown schema
        pol_prompt = ai_analysis.build_deep_report_prompt(policy_picks[0])
        self.assertIn("policy_breakdown", pol_prompt)
        self.assertIn("政策专解专属字段", pol_prompt)

        # Schema validator allows 5 (3+2) deep reports without raising an error
        import content_schema

        payload_errors = content_schema.validate_brief(
            {
                "news_items": [],
                "industry_chain": {},
                "deep_reports": [{"status": "failed"} for _ in range(5)],
            }
        )
        self.assertFalse(
            any("deep_reports must contain at most" in err for err in payload_errors)
        )

        # Render UI filter bar + scope pills + policy_breakdown card
        rendered = generate_brief.render_static_deep_reports(
            {
                "deep_reports": [
                    {
                        "status": "complete",
                        "deep_track": "general",
                        "title": "英伟达新一代推理集群实测成本下降四成",
                        "news_type_label": "科技新闻",
                        "source_name": "量子位",
                        "source_url": "https://example.com/gen-1",
                        "independent_judgment": "推理效率继续抬升。",
                    },
                    {
                        "status": "complete",
                        "deep_track": "policy",
                        "policy_scope": "domestic",
                        "title": "国务院印发2027年人工智能安全与数据合规行政法规",
                        "news_type_label": "政策专解",
                        "source_name": "中国政府网-最新政策",
                        "source_url": "https://www.gov.cn/zhengce/1.htm",
                        "independent_judgment": "国内AI合规从软指引转向硬约束。",
                        "policy_breakdown": {
                            "policy_action": "国务院正式出台AI安全行政法规。",
                            "real_intent": "补齐高风险模型落地前的责任边界。",
                            "rule_change": "新增上线前安全评测与备案要求。",
                            "execution_timeline": "年内分阶段实施，配套标准待发布。",
                            "who_affected": "头部模型厂商合规成本上升，评测服务商受益。",
                        },
                    },
                ]
            }
        )
        self.assertIn('class="deep-filter-bar"', rendered)
        self.assertIn('data-deep-filter="policy"', rendered)
        self.assertIn("政策专解 1", rendered)
        self.assertIn("国内政策", rendered)
        self.assertIn('class="policy-breakdown"', rendered)
        self.assertIn("政策要点速拆", rendered)
        self.assertIn("真实意图", rendered)

        # WeChat summary tags domestic/global policy deep reports cleanly
        _, msg = notify_wechat.format_wechat_message(
            {
                "date": "2027-01-02",
                "deep_reports": [
                    {
                        "status": "complete",
                        "deep_track": "policy",
                        "policy_scope": "domestic",
                        "title": "国务院印发AI安全行政法规",
                        "independent_judgment": "国内AI合规进入硬约束阶段。",
                    },
                    {
                        "status": "complete",
                        "deep_track": "policy",
                        "policy_scope": "global",
                        "title": "美国涉华芯片出口法案生效",
                        "independent_judgment": "海外供应链约束进一步收紧。",
                    },
                ],
            }
        )
        self.assertIn("[国内政策]", msg)
        self.assertIn("[海外政策]", msg)

        # Conflict dedup catches "遭袭/战况" vs "空袭/伤亡" on the same US-Israel-Iran strike
        self.assertTrue(
            ai_analysis._share_policy_topic(
                "特朗普发布地图称伊朗27省159个地点遭袭，美以通报战况",
                "伊朗卫生部称美以空袭已致至少97人死亡、389人受伤",
            )
        )
        # Failed deep report cards are hidden when complete reports exist
        filtered_html = generate_brief.render_static_deep_reports(
            {
                "deep_reports": [
                    {"status": "failed", "title": "失败条目", "error": "timeout"},
                    {
                        "status": "complete",
                        "deep_track": "policy",
                        "policy_scope": "domestic",
                        "title": "国务院办公厅部署污染源普查",
                        "independent_judgment": "普查成败取决于数据质量。",
                    },
                ]
            }
        )
        self.assertNotIn("失败条目", filtered_html)
        self.assertIn("国务院办公厅部署污染源普查", filtered_html)


if __name__ == "__main__":
    unittest.main()
