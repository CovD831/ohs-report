"""全面单元测试：`ohs-engineering-humanizer` 去 AI 味引擎、5 模式切入、G-10 门禁、二阶段总工润色与零降级调度。"""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

from ehs_eval.authoring import (
    ENTRY_MODES,
    DraftedSection,
    ReportAuditGate,
    SegmentedReportAuthor,
    apply_deterministic_humanizer,
    assign_section_entry_mode,
    detect_ai_writing_tells,
    score_structural_ai_tells,
    verify_fact_and_certainty_lock,
)
from ehs_eval.config import WORKSPACE_DIR
from ehs_eval.domain import CanonicalProjectGraph
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.llm.client import MockLLMClient
from ehs_eval.plugins.ohs_pre_eval import OHSPreEvalPlugin
from ehs_eval.plugins.protocol import SectionDefinition


def _load_generate_report_module():
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "generate_report.py"
    spec = importlib.util.spec_from_file_location("generate_report_script", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestOHSEngineeringHumanizer(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kb = StandardsRepository()
        cls.plugin = OHSPreEvalPlugin()
        cls.graphs: dict[str, CanonicalProjectGraph] = {}
        cls.bundles = {}
        for pid in ("changxing_resin", "xintai_fluoride", "dingpei_automation", "bostik_adhesive"):
            gpath = WORKSPACE_DIR / "projects" / f"{pid}.graph.json"
            g = CanonicalProjectGraph.model_validate_json(gpath.read_text(encoding="utf-8"))
            cls.graphs[pid] = g
            cls.bundles[pid] = cls.plugin.evaluate(g, cls.kb)
        cls.cx_graph = cls.graphs["changxing_resin"]
        cls.cx_bundle = cls.bundles["changxing_resin"]
        cls.cx_gate = ReportAuditGate(cls.cx_bundle, cls.kb)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.kb.close()

    def test_24_anti_patterns_detection_and_surgical_purification(self) -> None:
        """测试高频 AI 标志词、黑话、讲义预告、尾巴病句、机械路标、二分对立及排版伪影的精准检出与无损清洗。"""
        slop_sample = (
            "好的，以下是为您改写后的分析内容："
            "众所周知，下面将从三个核心维度展开详细分析。"
            "值得注意的是，锂电涂布车间以智能化赋能为抓手，多措并举、齐抓共管，采取全方位的密闭排风控制；"
            "需要指出的是，NMP回收系统至关重要且不可或缺（设计风量 25,000 Nm3/h，罩口风速 0.65 m/s，其他粉尘a浓度控制在 4 mg/m3 以下，详见表6.1-1）。"
            "首先，双面涂布机烘箱维持微负压 -15 Pa；其次，挥发尾气经二级冷凝+沸石转轮捕集；最后，高沸点废液密闭泵送至储罐区(容积 50 m3）。"
            "该『双级冷凝』装置不仅能够将作业带 NMP 浓度压降至 PC-TWA 50 mg/m³ 以内，而且还能够减少无组织逸散风险，"
            "筑牢职业健康安全防线，为企业高质量发展保驾护航，标志着本质安全迈上新台阶，"
            "从而有效保障了劳动者的身心健康，实现了经济效益与社会效益的统一。\n"
            "综上所述，涂布工段拟采取的防毒工程措施总体满足 GBZ 1—2010 的规定。"
        )
        tells = detect_ai_writing_tells("6.1.1", slop_sample)
        pattern_ids = {t.pattern_id for t in tells}

        expected_patterns = {
            "P01_SIGNIFICANCE_INFLATION",
            "P02_TAIL_CLAUSE_FLUFF",
            "P04_EMPTY_LAUDATORY",
            "P05_BOILERPLATE_PREAMBLE",
            "P07_AI_MARKER_WORD",
            "P08_CORPORATE_BUZZWORD",
            "P09_NON_CH12_ZONGSHU",
            "P10_MECHANICAL_ENUMERATORS",
            "P14_BINARY_PARALLELISM",
            "P16_META_ROADMAP",
            "P21_VERTICAL_CORNER_QUOTE",
            "P22_UNFORMATTED_UNIT_OR_FOOTNOTE",
            "P23_ASYMMETRIC_BRACKETS",
            "P24_CHATBOT_LEFTOVER",
        }
        self.assertTrue(
            expected_patterns.issubset(pattern_ids),
            f"漏检反模式: {expected_patterns - pattern_ids}",
        )

        cleaned = apply_deterministic_humanizer("6.1.1", slop_sample)

        # 所有硬性 AI 黑话/套话/预告/尾巴/非第12章综上所述必须清零
        remaining_hard = [t for t in detect_ai_writing_tells("6.1.1", cleaned) if t.severity == "hard"]
        self.assertEqual(remaining_hard, [], f"清洗后仍残留硬性 AI 痕迹: {remaining_hard}\n文本:\n{cleaned}")

        for banned in (
            "值得注意的是",
            "需要指出的是",
            "众所周知",
            "下面将从",
            "赋能",
            "抓手",
            "多措并举",
            "齐抓共管",
            "全方位",
            "至关重要",
            "不可或缺",
            "保驾护航",
            "迈上新台阶",
            "筑牢",
            "从而有效保障了劳动者的身心健康",
            "综上所述",
            "首先，",
            "其次，",
            "最后，",
            "不仅能够",
            "『",
            "其他粉尘a",
            "Nm3/h",
            "mg/m3",
            "好的，以下是",
        ):
            self.assertNotIn(banned, cleaned)

        # 全部数值、单位、标准号与挂载表号必须 100% 无损保留
        self.assertIn("25,000 Nm³/h", cleaned)
        self.assertIn("0.65 m/s", cleaned)
        self.assertIn("4 mg/m³", cleaned)
        self.assertIn("其他粉尘", cleaned)
        self.assertIn("表6.1-1", cleaned)
        self.assertIn("-15 Pa", cleaned)
        self.assertIn("50 m³", cleaned)
        self.assertIn("50 mg/m³", cleaned)
        self.assertIn("GBZ 1—2010", cleaned)
        self.assertEqual(verify_fact_and_certainty_lock(slop_sample, cleaned), [])

        # 第 12 章综合结论节允许合法使用“综上所述，”
        ch12_text = "综上所述，本项目在落实各项职业病防护设施的前提下，在职业病防治方面是可行的。"
        self.assertEqual(
            [t for t in detect_ai_writing_tells("12.1", ch12_text) if t.severity == "hard"],
            [],
        )
        self.assertTrue(apply_deterministic_humanizer("12.1", ch12_text).startswith("综上所述，"))

    def test_overlong_paragraph_cadence_split_preserves_numbers_and_tables(self) -> None:
        """单段超过 290 字且末句包含合规结论时，必须自动拆出干脆短结论段（评价：……），且不伤编号条文。"""
        long_block = (
            "新建机加工与焊接联合厂房跨度 48 m、柱距 8 m，车间西侧布设 12 台数控车床与 4 台激光切割机，"
            "东侧独立焊接跨设置 8 个二氧化碳气体保护焊工位，每个焊机工位配套可移动式万向吸气臂与滤筒式焊烟净化器"
            "（单台设计处理风量 3,500 m³/h，罩口控制风速核定为 0.75 m/s，过滤效率≥99.2%，设备参数详见表6.1-1与表6.1-2）；"
            "冲压与空压机房集中布置于厂房北端独立辅跨，机泵底座加装橡胶减振垫并配置双层隔声观察窗（预计隔声量≥25 dB(A)），"
            "车间屋顶同步设置 10 台轴流排风机维持全面通风换气次数不低于 6 次/h。"
            "因此，本项目焊接与机加工车间拟采取的防尘防毒及降噪通风工程措施符合《工业企业设计卫生标准》（GBZ 1—2010）的规定。"
        )
        self.assertGreater(len(long_block), 290)

        split_out = apply_deterministic_humanizer("6.1.1", long_block)
        paras = [p for p in split_out.splitlines() if p.strip()]
        self.assertEqual(len(paras), 2, f"期望拆分为分析段+短结论段: {paras}")
        self.assertTrue(paras[1].startswith("评价："), f"第二段应为短结论判定段: {paras[1]}")
        self.assertLess(len(paras[1]), 95)
        self.assertEqual(verify_fact_and_certainty_lock(long_block, split_out), [])

        # 带（1）序号的分条结论段即使 >290 字也不应被拆散破坏编号结构
        numbered_long = "（1）" + long_block
        numbered_out = apply_deterministic_humanizer("12.1", numbered_long)
        self.assertEqual(len([p for p in numbered_out.splitlines() if p.strip()]), 1)

    def test_five_entry_modes_coverage_and_zero_adjacent_duplicates(self) -> None:
        """验证全部 4 套标杆项目、多产线动态章节及任意跨行业小节：5 种模式全覆盖且同章相邻小节 0 重复。"""
        self.assertEqual(set(ENTRY_MODES.keys()), {1, 2, 3, 4, 5})
        for spec in ENTRY_MODES.values():
            self.assertIn("GBZ/T 196—2025", spec.anti_example)

        seen_modes_global: set[int] = set()
        for pid, bundle in self.bundles.items():
            # 1) 校验同一章内连续的 llm_guided 小节绝不分配相同起笔模式
            llm_by_ch: dict[str, list[SectionDefinition]] = {}
            non_cont_by_ch: dict[str, list[SectionDefinition]] = {}
            for sec in bundle.sections:
                ch = sec.section_code.split(".")[0]
                if sec.authoring_mode == "llm_guided":
                    llm_by_ch.setdefault(ch, []).append(sec)
                if sec.authoring_mode != "container_only":
                    non_cont_by_ch.setdefault(ch, []).append(sec)

            for ch, secs in llm_by_ch.items():
                modes = [assign_section_entry_mode(s.section_code, s.title) for s in secs]
                seen_modes_global.update(m.mode_index for m in modes)
                for prev_s, prev_m, cur_s, cur_m in zip(secs, modes, secs[1:], modes[1:]):
                    self.assertNotEqual(
                        prev_m.mode_id,
                        cur_m.mode_id,
                        f"[{pid}] 第{ch}章相邻 LLM 节起笔模式碰撞: {prev_s.section_code}({prev_m.mode_id}) vs {cur_s.section_code}({cur_m.mode_id})",
                    )

            for ch, secs in non_cont_by_ch.items():
                modes = [assign_section_entry_mode(s.section_code, s.title) for s in secs]
                for prev_s, prev_m, cur_s, cur_m in zip(secs, modes, secs[1:], modes[1:]):
                    self.assertNotEqual(
                        prev_m.mode_id,
                        cur_m.mode_id,
                        f"[{pid}] 第{ch}章相邻实体节起笔模式碰撞: {prev_s.section_code}({prev_m.mode_id}) vs {cur_s.section_code}({cur_m.mode_id})",
                    )

        self.assertEqual(seen_modes_global, {1, 2, 3, 4, 5})

        # 2) 验证多达 5 条产线动态子节 3.5.1..3.5.5 + 3.5.6(先进性评价) 零碰撞
        dyn_secs = [
            ("3.4", "产品及原辅材料分析"),
            ("3.5.1", "发酵种子制备工艺流程分析"),
            ("3.5.2", "无菌提取精制工艺流程分析"),
            ("3.5.3", "冻干粉针分装工艺流程分析"),
            ("3.5.4", "有机溶剂精馏回收工艺流程分析"),
            ("3.5.5", "纯化水与洁净空调公辅流程分析"),
            ("3.5.6", "生产工艺先进性（密闭化、自动化）与符合性评价"),
            ("3.6", "生产设备及布局分析与评价"),
        ]
        dyn_modes = [assign_section_entry_mode(c, t).mode_id for c, t in dyn_secs]
        for idx in range(len(dyn_modes) - 1):
            self.assertNotEqual(dyn_modes[idx], dyn_modes[idx + 1], f"动态产线相邻碰撞: {dyn_secs[idx]} vs {dyn_secs[idx + 1]}")

        # 3) 验证任意自定义行业连续小节编号（通用兜底公式）零相邻碰撞
        custom_secs = [(f"7.{i}", f"跨行业自定义工程专题评价子节{i}") for i in range(1, 8)]
        custom_modes = [assign_section_entry_mode(c, t).mode_id for c, t in custom_secs]
        for idx in range(len(custom_modes) - 1):
            self.assertNotEqual(custom_modes[idx], custom_modes[idx + 1])

        # 4) 验证离线确定性卡片兜底 _render_card_fallback_prose 消除千篇一律“依据…”或“相关核查与统计明细见…”起笔
        det_author = SegmentedReportAuthor(kb=self.kb, llm_client=None)
        draft = det_author.draft_report(self.cx_graph, self.cx_bundle, use_llm=False)
        self.assertTrue(draft.audit_passed, f"离线兜底成文存在门禁违规: {draft.remaining_violations}")
        fallback_openers = [
            s.paragraphs[0][:10]
            for s in draft.sections
            if s.model_used == "deterministic_card_fallback" and s.paragraphs
        ]
        self.assertFalse(
            any(op.startswith("相关核查与统计明细见") for op in fallback_openers),
            f"卡片兜底仍残留机械的“相关核查与统计明细见”首句: {fallback_openers}",
        )

    def test_g10_audit_gate_and_auto_heal_zero_collateral_damage(self) -> None:
        """验证 G-10 门禁精准拦截 AI 黑话/预告/非第12章综上所述，且 auto_heal_prose 与 G-01~G-09 无损协同自愈。"""
        card_611 = self.cx_gate.cards_by_sec["6.1.1"]
        locked_prot_num = card_611.locked_numbers["登记防护设施条数"].split()[0]
        mounted_refs_611 = "、".join(tb.table_number for tb in self.cx_gate.tables_by_sec["6.1.1"])

        ai_contaminated = (
            "下面将从两个维度展开详细分析。"
            f"值得注意的是，本项目防尘防毒系统以源头治理为抓手，全方位覆盖投料与反应工段，共登记防护设施{locked_prot_num}项（详见{mounted_refs_611}），"
            "从而有效保障了劳动者的身心健康。\n"
            "综上所述，拟采取的防尘防毒工程控制措施合理可行。"
        )
        vios = self.cx_gate.audit_section_prose("6.1.1", ai_contaminated)
        rule_ids = {v.rule_id for v in vios}
        self.assertEqual(rule_ids, {"G-10_AI_SLOP_TELL"})

        healed_paras, notes = self.cx_gate.auto_heal_prose(
            "6.1.1", ai_contaminated.splitlines(), vios
        )
        self.assertTrue(any("去AI味" in n for n in notes))
        after_vios = self.cx_gate.audit_section_prose(
            "6.1.1", "\n".join(healed_paras), enforce_strict_anchors=True
        )
        self.assertEqual(after_vios, [], f"G-10 自愈后不应有任何门禁违规或误伤 G-07/G-08: {after_vios}")

    def test_two_pass_critic_polishes_structural_ai_and_rolls_back_on_drift(self) -> None:
        """验证二阶段总工润色（Two-Pass Critic）正常触发改写，以及丢表号/改数字/篡改确定度时 100% 零风险回退。"""
        card_611 = self.cx_gate.cards_by_sec["6.1.1"]
        locked_prot_num = card_611.locked_numbers["登记防护设施条数"].split()[0]
        mounted_refs_611 = "、".join(tb.table_number for tb in self.cx_gate.tables_by_sec["6.1.1"])
        first_mounted_ref = self.cx_gate.tables_by_sec["6.1.1"][0].table_number

        # 初稿合法但含显著结构性 AI 味（依据GBZ/T 196起笔 + 一方面…另一方面… + 不仅能够…而且更…）
        pass1_structural_ai = (
            f"依据《建设项目职业病危害预评价技术标准》（GBZ/T 196—2025）的有关规定，"
            f"一方面，车间共登记防护设施{locked_prot_num}项（详见{mounted_refs_611}），拟设置局部排风罩（控制风速 0.6 m/s，须在设计专篇阶段核定）；"
            "另一方面，密闭管道输送系统不仅能够减少液体物料挥发逸散，而且更能够改善巡检作业环境，符合 GBZ 1—2010 要求。"
        )
        score, reasons = score_structural_ai_tells(
            "6.1.1",
            pass1_structural_ai,
            entry_spec=assign_section_entry_mode("6.1.1", "防尘与防毒通风净化工程措施分析"),
        )
        self.assertGreaterEqual(score, 2, f"期望结构性 AI 评分达到触发阈值: score={score}, reasons={reasons}")

        # Case 1: 二阶段总工润色高质量输出，严格保留所有数字、表号、标准号与“拟设置/设计专篇核定”语气 -> 采纳润色版
        critic_clean = (
            f"主体合成车间液体物料采用密闭管道泵送，共登记防护设施{locked_prot_num}项，并在投料口拟设置局部负压集气罩"
            f"（控制风速 0.6 m/s，须在职业病防护设施设计专篇阶段核定，明细详见{mounted_refs_611}）。\n"
            "评价：上述防尘防毒通风净化技术路线符合 GBZ 1—2010 与 GBZ/T 196—2025 的要求。"
        )
        mock_ok = MockLLMClient([pass1_structural_ai, critic_clean])
        author_ok = SegmentedReportAuthor(kb=self.kb, llm_client=mock_ok, max_gate_retries=1)
        draft_ok = author_ok.draft_report(self.cx_graph, self.cx_bundle, use_llm=True, only_sections={"6.1.1"})
        self.assertTrue(draft_ok.audit_passed)
        self.assertEqual(len(mock_ok.calls), 2, "应执行 1 次初稿 + 1 次二阶段总工润色")
        sec_ok = draft_ok.sections[0]
        self.assertTrue(sec_ok.paragraphs[0].startswith("主体合成车间"))
        self.assertEqual(sec_ok.auto_healed_notes, [])

        # Case 2: 二阶段润色意外遗漏表号或篡改数值 (0.6 -> 0.8) -> 立即丢弃改写版，无损保留一阶段合规净化版！
        critic_bad_num_and_missing_tbl = (
            f"主体合成车间共登记防护设施{locked_prot_num}项，投料口拟设置局部负压集气罩（控制风速 0.8 m/s，须在设计专篇阶段核定），"
            "符合 GBZ 1—2010 与 GBZ/T 196—2025 的要求。"
        )
        mock_drop = MockLLMClient([pass1_structural_ai, critic_bad_num_and_missing_tbl])
        author_drop = SegmentedReportAuthor(kb=self.kb, llm_client=mock_drop, max_gate_retries=1)
        draft_drop = author_drop.draft_report(self.cx_graph, self.cx_bundle, use_llm=True, only_sections={"6.1.1"})
        self.assertTrue(draft_drop.audit_passed)
        sec_drop = draft_drop.sections[0]
        joined_drop = "\n".join(sec_drop.paragraphs)
        self.assertIn(first_mounted_ref, joined_drop)
        self.assertIn("0.6 m/s", joined_drop)
        self.assertNotIn("0.8 m/s", joined_drop)
        self.assertTrue(any("回退保护" in n for n in sec_drop.auto_healed_notes))

        # Case 3: 二阶段润色违反保确定度红线（将“拟设置/须在设计专篇阶段核定”篡改为“已实测达标”） -> 立即拦截回退！
        critic_certainty_inflation = (
            f"主体合成车间共登记防护设施{locked_prot_num}项（详见{mounted_refs_611}），投料口局部排风罩控制风速 0.6 m/s 经现场实测均达标，"
            "符合 GBZ 1—2010 与 GBZ/T 196—2025 的要求。"
        )
        mock_cert = MockLLMClient([pass1_structural_ai, critic_certainty_inflation])
        author_cert = SegmentedReportAuthor(kb=self.kb, llm_client=mock_cert, max_gate_retries=1)
        draft_cert = author_cert.draft_report(self.cx_graph, self.cx_bundle, use_llm=True, only_sections={"6.1.1"})
        self.assertTrue(draft_cert.audit_passed)
        sec_cert = draft_cert.sections[0]
        joined_cert = "\n".join(sec_cert.paragraphs)
        self.assertNotIn("实测均达标", joined_cert)
        self.assertIn("设计专篇阶段核定", joined_cert)
        self.assertTrue(any("保事实回退保护" in n for n in sec_cert.auto_healed_notes))

    def test_generate_report_fallback_chain_and_second_round_zero_fallback_recovery(self) -> None:
        """验证 generate_report.py 候选模型链配置及二次低并发补写清零（workers=2, timeout=90s, bypass_cache=True）。"""
        gen_mod = _load_generate_report_module()

        chain_glm = gen_mod.build_fallback_model_chain("glm-5.4")
        self.assertEqual(
            chain_glm,
            ["glm-5.4", "deepseek-v4.1-flash", "deepseek-v4.1-flash-1017", "kimi-k3.1-pro"],
        )
        chain_dedup = gen_mod.build_fallback_model_chain("kimi-k3.1-pro")
        self.assertEqual(
            chain_dedup,
            ["kimi-k3.1-pro", "deepseek-v4.1-flash", "deepseek-v4.1-flash-1017"],
        )

        sample_secs = [
            SectionDefinition(section_code="3.1.1", title="基本情况", level=3, authoring_mode="llm_guided"),
            SectionDefinition(section_code="6.1.1", title="通风净化", level=3, authoring_mode="llm_guided"),
            SectionDefinition(section_code="7.1", title="应急救援", level=2, authoring_mode="llm_guided"),
        ]
        call_log: list[tuple[str, float, bool]] = []

        def _fake_draft_sec(sec_code: str, *, timeout_seconds: float = 65.0, bypass_cache: bool = False) -> DraftedSection:
            call_log.append((sec_code, timeout_seconds, bypass_cache))
            # 模拟第一轮中 6.1.1 因瞬时拥塞落入 deterministic_card_fallback，第二轮（bypass_cache=True, timeout=90s）成功恢复
            if sec_code == "6.1.1" and not bypass_cache:
                return DraftedSection(
                    section_code=sec_code,
                    title="通风净化",
                    level=3,
                    authoring_mode="llm_guided",
                    paragraphs=["临时兜底正文。"],
                    model_used="deterministic_card_fallback",
                )
            return DraftedSection(
                section_code=sec_code,
                title="正常强模型正文",
                level=3,
                authoring_mode="llm_guided",
                paragraphs=["车间设置局部负压集气罩（控制风速 0.6 m/s）。"],
                model_used="glm-5.4",
            )

        results = gen_mod.orchestrate_parallel_llm_sections(
            project_id="changxing_resin",
            llm_secs=sample_secs,
            draft_sec_fn=_fake_draft_sec,
            workers=4,
        )
        fallback_secs = sum(
            1 for dsec in results.values() if dsec.model_used == "deterministic_card_fallback"
        )
        self.assertEqual(fallback_secs, 0, "第二轮定向补写后 fallback_secs 必须清零")

        round1_calls = [c for c in call_log if not c[2]]
        round2_calls = [c for c in call_log if c[2]]
        self.assertEqual(len(round1_calls), 3)
        self.assertTrue(all(t == 65.0 for _, t, _ in round1_calls))
        self.assertEqual(round2_calls, [("6.1.1", 90.0, True)])


if __name__ == "__main__":
    unittest.main()
